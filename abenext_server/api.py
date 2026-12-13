# Copyright (c) 2026, Abenext. All rights reserved.
"""Single entry point for client sites.

Checks, in order: signed request, fresh timestamp, unused nonce, license,
site URL, admin hold, status, validity date, module, rate limit and monthly limit.
Only then is the task run. Usage is reserved atomically before the task and settled
after it; a failed task gives its units back. Prompts and AI calls live only on this server.
"""

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import time

import frappe
from frappe.utils import getdate, nowdate

from abenext_server import ai_provider, bank_suggest, collections_draft, watchdog_explain, watchdog_summary
from abenext_server.licenses.doctype.ai_license.ai_license import grace_days, normalize_site

MAX_AGE_SECONDS = 300
REQUESTS_PER_MINUTE = 60

# task -> module that must be enabled on the license (None = always allowed)
TASKS = {
	"ping": None,
	"engage.grant": "engage",
	"ai.ping": None,
	"bank.suggest": "bank_rec",
	"watchdog.summary": "watchdog",
	"collections.draft": "collections",
	"watchdog.explain": "watchdog",
}


class Refused(Exception):
	def __init__(self, message, status=403, license_doc=None):
		super().__init__(message)
		self.status = status
		self.license_doc = license_doc


@frappe.whitelist(allow_guest=True, methods=["POST"])
def process():
	license_doc = None
	task = None
	reservation = None
	try:
		raw = frappe.request.get_data() or b""
		license_doc, body = _verify(raw)
		task = body.get("task")
		payload = body.get("payload") or {}
		reservation = _reserve(license_doc, _estimate_units(task, payload))
		result, units, usage = _run(task, payload, license_doc)
		_settle(reservation, units)
		reservation = None
		_log(license_doc, task, "Success", units, usage)
		return {"ok": True, "result": result, "license": _license_info(license_doc)}
	except Refused as exc:
		_release(reservation)
		license_doc = license_doc or exc.license_doc
		frappe.local.response.http_status_code = exc.status
		_log(license_doc, task, "Refused", note=str(exc))
		reply = {"ok": False, "error": str(exc)}
		if license_doc and exc.status in (402, 403):
			reply["license"] = _license_info(license_doc)
		return reply
	except ai_provider.ProviderError as exc:
		_release(reservation)
		frappe.local.response.http_status_code = 502
		_log(license_doc, task, "Failed", note=str(exc))
		return {"ok": False, "error": str(exc)}
	except Exception:
		_release(reservation)
		frappe.log_error(title="Abenext server: request failed")
		frappe.local.response.http_status_code = 500
		_log(license_doc, task, "Failed", note="Unexpected error")
		return {"ok": False, "error": "The server could not process this request."}


def _verify(raw):
	license_id = (frappe.get_request_header("X-Abenext-License") or "").strip()
	signature = (frappe.get_request_header("X-Abenext-Signature") or "").strip()
	if not license_id or len(license_id) > 140 or not re.fullmatch(r"[0-9a-fA-F]{64}", signature) or not raw:
		raise Refused("Unsigned request.", 401)
	if len(raw) > 1048576:
		raise Refused("Request too large.", 413)
	if not frappe.db.exists("AI License", license_id):
		raise Refused("Unknown license.", 401)

	license_doc = frappe.get_doc("AI License", license_id)
	secret = license_doc.get_password("signing_secret", raise_exception=False) or ""
	if not secret:
		raise Refused("License signing secret unavailable.", 401)
	expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
	if not hmac.compare_digest(expected, signature):
		raise Refused("Invalid signature.", 401)

	try:
		body = json.loads(raw)
	except ValueError:
		raise Refused("Invalid request body.", 400)
	if (
		not isinstance(body, dict)
		or not isinstance(body.get("site_url"), str)
		or not isinstance(body.get("task"), str)
	):
		raise Refused("Invalid request body.", 400)
	try:
		stamp = int(body.get("timestamp") or 0)
		if abs(time.time() - stamp) > MAX_AGE_SECONDS:
			raise ValueError()
	except (ValueError, TypeError, OverflowError):
		raise Refused("Request expired. Check the client server's clock.", 401)
	nonce = body.get("nonce")
	if not isinstance(nonce, str) or not 1 <= len(nonce) <= 128:
		raise Refused("Invalid request nonce.", 400)
	# Atomic Redis SET NX/EX, scoped to the site and license. A concurrent
	# replay of the same signed request cannot pass this reservation.
	cache = frappe.cache()
	cache_key = cache.make_key(
		"abenext_nonce:" + hashlib.sha256((license_id + "\\0" + nonce).encode()).hexdigest()
	)
	if not cache.set(cache_key, b"1", nx=True, ex=MAX_AGE_SECONDS * 2):
		raise Refused("Repeated request.", 401)

	if normalize_site(body.get("site_url")) != license_doc.site_url:
		raise Refused(
			"This license is not issued for %s." % normalize_site(body.get("site_url")), 403, license_doc
		)
	if license_doc.get("on_hold"):
		raise Refused("This license is paused by Abenext. Please contact Abenext support.", 402, license_doc)
	if license_doc.status == "Suspended":
		raise Refused("AI features are paused: the subscription needs attention.", 402, license_doc)
	if (
		license_doc.valid_till
		and getdate(license_doc.valid_till) < getdate(nowdate())
		and license_doc.status != "Grace"
	):
		raise Refused("The license has expired.", 402, license_doc)

	task = body.get("task")
	if task not in TASKS:
		raise Refused("Unknown task.", 400)
	module = TASKS[task]
	if module and module not in _modules(license_doc):
		raise Refused("The %s module is not included in this license." % module, 403, license_doc)

	minute_key = "abenext_rate:%s:%s" % (license_id, int(time.time() // 60))
	count = frappe.cache().incrby(minute_key, 1)
	frappe.cache().expire(minute_key, 120)
	if count > REQUESTS_PER_MINUTE:
		raise Refused("Too many requests. Try again in a minute.", 429, license_doc)
	return license_doc, body


def _run(task, payload, license_doc):
	"""Return (result, units, provider_usage). Units are reserved beforehand by process()."""
	if task == "ping":
		return {"pong": True}, 0, {}
	if task == "engage.grant":
		return _engage_grant(payload, license_doc), 0, {}
	if task == "ai.ping":
		return _ai_ping(license_doc)
	if task == "bank.suggest":
		return bank_suggest.suggest(payload)
	if task == "watchdog.explain":
		return watchdog_explain.explain(payload)
	if task == "collections.draft":
		return collections_draft.draft(payload)
	if task == "watchdog.summary":
		return watchdog_summary.summarize(payload)
	raise Refused("Unknown task.", 400)


AI_PING_CACHE_SECONDS = 600


def _ai_ping(license_doc):
	"""Connection test. The provider is asked at most once per licence every ten minutes (F3)."""
	key = "abenext_ai_ping:" + license_doc.name
	ai = frappe.cache().get_value(key, expires=True)
	usage = {}
	if not ai:
		answer, usage = ai_provider.generate_json(
			'Reply with exactly this JSON: {"status": "ok"}', max_output_tokens=1024
		)
		ok = isinstance(answer, dict) and answer.get("status") == "ok"
		ai = "working (%s)" % usage.get("model") if ok else "unexpected answer"
		frappe.cache().set_value(key, ai, expires_in_sec=AI_PING_CACHE_SECONDS)
	return (
		{
			"license_id": license_doc.name,
			"status": license_doc.status,
			"valid_till": str(license_doc.valid_till or ""),
			"ai": ai,
		},
		0,
		usage,
	)


def _estimate_units(task, payload):
	"""Most units a task can use, reserved before it runs. Tasks never report more than this."""
	if not isinstance(payload, dict):
		return 0
	if task == "bank.suggest":
		lines = payload.get("lines") or []
		return len(lines[: bank_suggest.MAX_LINES]) if isinstance(lines, list) else 0
	if task == "watchdog.summary":
		findings = payload.get("findings") or []
		return len(findings[: watchdog_summary.MAX_FINDINGS]) if isinstance(findings, list) else 0
	if task in ("watchdog.explain", "collections.draft"):
		return 1
	return 0


def _reserve(license_doc, units):
	"""Atomically add units to this month's usage, or refuse if that passes the limit (F1).

	One conditional UPDATE, committed at once, so parallel requests can't both pass the check
	and no count is lost. Returns a reservation to settle or release, or None for zero units.
	"""
	if not units:
		return None
	month = nowdate()[:7]
	limit = int(license_doc.monthly_line_limit or 0)
	frappe.db.sql(
		"""update `tabAI License`
		set usage_this_month = if(usage_month = %(month)s, usage_this_month, 0) + %(units)s,
			usage_month = %(month)s
		where name = %(name)s
			and (%(limit)s = 0 or if(usage_month = %(month)s, usage_this_month, 0) + %(units)s <= %(limit)s)""",
		{"month": month, "units": units, "name": license_doc.name, "limit": limit},
	)
	reserved = frappe.db._cursor.rowcount
	frappe.db.commit()
	if not reserved:
		raise Refused(
			"Monthly limit of %s lines reached. Upgrade the plan to continue." % limit, 402, license_doc
		)
	return {"license": license_doc.name, "month": month, "units": units}


def _settle(reservation, used):
	"""Keep the units the task used; give back the rest."""
	if reservation:
		_give_back(reservation, reservation["units"] - min(int(used or 0), reservation["units"]))


def _release(reservation):
	"""The task failed or was refused: give back everything that was reserved (S2)."""
	if reservation:
		_give_back(reservation, reservation["units"])


def _give_back(reservation, units):
	if units <= 0:
		return
	frappe.db.sql(
		"""update `tabAI License` set usage_this_month = greatest(usage_this_month - %(units)s, 0)
		where name = %(name)s and usage_month = %(month)s""",
		{"units": units, "name": reservation["license"], "month": reservation["month"]},
	)
	frappe.db.commit()


def _modules(license_doc):
	return [m.strip() for m in (license_doc.modules or "").split(",") if m.strip()]


def _license_info(license_doc):
	info = {
		"status": license_doc.status,
		"valid_till": str(license_doc.valid_till or "") or None,
		"modules": _modules(license_doc),
	}
	if license_doc.get("on_hold"):
		info["paused"] = True
	return info


def _log(license_doc, task, result, units=0, usage=None, note=None):
	if not license_doc:
		# Unsigned or unknown-licence requests aren't stored, so nobody can grow the table (S1).
		# A per-minute counter is kept for monitoring instead.
		key = "abenext_refused_unknown:%s" % int(time.time() // 60)
		frappe.cache().incrby(key, 1)
		frappe.cache().expire(key, 3600)
		return
	try:
		frappe.get_doc(
			{
				"doctype": "AI Usage Log",
				"license": license_doc.name if license_doc else None,
				"task": (task or "")[:140],
				"result": result,
				"units": units,
				"input_tokens": (usage or {}).get("input_tokens", 0),
				"output_tokens": (usage or {}).get("output_tokens", 0),
				"note": (note or "")[:500],
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		frappe.log_error(title="Abenext server: usage log failed")


def _engage_grant(payload, license_doc):
	"""Issue only the existing short-lived, route-bound Engage grant contract."""
	if not license_doc.get("tool_engage") or "engage" not in _modules(license_doc):
		raise Refused("Engage entitlement is disabled.", 403, license_doc)
	if (
		not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", license_doc.site_url or "")
		or "." not in license_doc.site_url
		or ".." in license_doc.site_url
		or len(license_doc.site_url) > 253
	):
		raise Refused("Engage requires a valid exact site domain.", 403, license_doc)
	if not isinstance(payload, dict) or set(payload) != {"route_digest"}:
		raise Refused("Exact Engage route required.", 400)
	digest = payload["route_digest"]
	if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
		raise Refused("Invalid Engage route digest.", 400)
	if license_doc.status not in ("Active", "Grace") or not license_doc.valid_till:
		raise Refused("An active dated Engage license is required.", 402, license_doc)
	end_date = getdate(license_doc.valid_till)
	today = getdate(nowdate())
	if license_doc.status == "Grace":
		end_date += dt.timedelta(days=grace_days(license_doc))
	if today > end_date:
		raise Refused("Engage entitlement expired.", 402, license_doc)
	if not license_doc.plan or not frappe.db.get_value("AI Plan", license_doc.plan, "enabled"):
		raise Refused("Active Engage plan required.", 403, license_doc)
	directions = [
		direction for direction in ("incoming", "outgoing") if license_doc.get("engage_" + direction)
	]
	daily = int(license_doc.get("engage_daily_calls") or 0)
	seconds = int(license_doc.get("engage_max_seconds") or 0)
	if not directions or not 1 <= daily <= 20 or not 30 <= seconds <= 90:
		raise Refused("Engage entitlement limits are not configured.", 403, license_doc)
	try:
		from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

		key = base64.b64decode(frappe.conf.get("abenext_engage_grant_private_key") or "", validate=True)
		signer = Ed25519PrivateKey.from_private_bytes(key)
	except Exception:
		raise Refused("Engage signing service unavailable.", 503) from None
	now = dt.datetime.now(dt.timezone.utc)
	grant = {
		"product": "abenext_engage",
		"site": license_doc.site_url,
		"route_digest": digest,
		"not_before": now.isoformat(),
		"expires": (now + dt.timedelta(minutes=4)).isoformat(),
		"directions": directions,
		"max_daily_calls": daily,
		"max_seconds": seconds,
		"artifacts": bool(license_doc.get("engage_artifacts")),
	}
	canonical = json.dumps(grant, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
	return {"grant": grant, "signature": base64.b64encode(signer.sign(canonical)).decode("ascii")}
