# Copyright (c) 2026, Abenext. All rights reserved.
"""Single entry point for client sites.

Checks, in order: signed request, fresh timestamp, unused nonce, license,
site URL, status, validity date, module, rate limit and monthly limit. Only then
is the task run. Prompts and AI calls live only on this server.
"""

import hashlib
import hmac
import json
import time

import frappe
from frappe.utils import getdate, nowdate

from abenext_server import ai_provider, bank_suggest, collections_draft, watchdog_explain, watchdog_summary
from abenext_server.licenses.doctype.ai_license.ai_license import normalize_site

MAX_AGE_SECONDS = 300
REQUESTS_PER_MINUTE = 60

# task -> module that must be enabled on the license (None = always allowed)
TASKS = {
	"ping": None,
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
	try:
		raw = frappe.request.get_data() or b""
		license_doc, body = _verify(raw)
		task = body.get("task")
		result, units, usage = _run(task, body.get("payload") or {}, license_doc)
		_count_usage(license_doc, units)
		_log(license_doc, task, "Success", units, usage)
		return {"ok": True, "result": result, "license": _license_info(license_doc)}
	except Refused as exc:
		license_doc = license_doc or exc.license_doc
		frappe.local.response.http_status_code = exc.status
		_log(license_doc, task, "Refused", note=str(exc))
		reply = {"ok": False, "error": str(exc)}
		if license_doc and exc.status in (402, 403):
			reply["license"] = _license_info(license_doc)
		return reply
	except ai_provider.ProviderError as exc:
		frappe.local.response.http_status_code = 502
		_log(license_doc, task, "Failed", note=str(exc))
		return {"ok": False, "error": str(exc)}
	except Exception:
		frappe.log_error(title="Abenext server: request failed")
		frappe.local.response.http_status_code = 500
		_log(license_doc, task, "Failed", note="Unexpected error")
		return {"ok": False, "error": "The server could not process this request."}


def _verify(raw):
	license_id = (frappe.get_request_header("X-Abenext-License") or "").strip()
	signature = (frappe.get_request_header("X-Abenext-Signature") or "").strip()
	if not license_id or not signature or not raw:
		raise Refused("Unsigned request.", 401)
	if not frappe.db.exists("AI License", license_id):
		raise Refused("Unknown license.", 401)

	license_doc = frappe.get_doc("AI License", license_id)
	secret = license_doc.get_password("signing_secret", raise_exception=False) or ""
	expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
	if not hmac.compare_digest(expected, signature):
		raise Refused("Invalid signature.", 401)

	try:
		body = json.loads(raw)
	except ValueError:
		raise Refused("Invalid request body.", 400)
	if abs(time.time() - int(body.get("timestamp") or 0)) > MAX_AGE_SECONDS:
		raise Refused("Request expired. Check the client server's clock.", 401)
	nonce = str(body.get("nonce") or "")
	cache_key = "abenext_nonce:" + nonce
	if not nonce or frappe.cache().get_value(cache_key):
		raise Refused("Repeated request.", 401)
	frappe.cache().set_value(cache_key, 1, expires_in_sec=MAX_AGE_SECONDS * 2)

	if normalize_site(body.get("site_url")) != license_doc.site_url:
		raise Refused("This license is not issued for %s." % normalize_site(body.get("site_url")), 403, license_doc)
	if license_doc.status == "Suspended":
		raise Refused("AI features are paused: the subscription needs attention.", 402, license_doc)
	if license_doc.valid_till and getdate(license_doc.valid_till) < getdate(nowdate()) and license_doc.status != "Grace":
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
	"""Return (result, units, provider_usage)."""
	if task == "ping":
		return {"pong": True}, 0, {}
	if task == "ai.ping":
		answer, usage = ai_provider.generate_json('Reply with exactly this JSON: {"status": "ok"}', max_output_tokens=1024)
		ok = isinstance(answer, dict) and answer.get("status") == "ok"
		return {
			"license_id": license_doc.name, "status": license_doc.status,
			"valid_till": str(license_doc.valid_till or ""), "ai": "working (%s)" % usage.get("model") if ok else "unexpected answer",
		}, 0, usage
	if task == "bank.suggest":
		_check_quota(license_doc, len((payload.get("lines") or [])[:bank_suggest.MAX_LINES]))
		return bank_suggest.suggest(payload)
	if task == "watchdog.explain":
		_check_quota(license_doc, 1)
		return watchdog_explain.explain(payload)
	if task == "collections.draft":
		_check_quota(license_doc, 1)
		return collections_draft.draft(payload)
	if task == "watchdog.summary":
		_check_quota(license_doc, len((payload.get("findings") or [])[:watchdog_summary.MAX_FINDINGS]))
		return watchdog_summary.summarize(payload)
	raise Refused("Unknown task.", 400)


def _check_quota(license_doc, units):
	month = nowdate()[:7]
	used = license_doc.usage_this_month if license_doc.usage_month == month else 0
	limit = license_doc.monthly_line_limit or 0
	if limit and used + units > limit:
		raise Refused("Monthly limit of %s lines reached. Upgrade the plan to continue." % limit, 402)


def _modules(license_doc):
	return [m.strip() for m in (license_doc.modules or "").split(",") if m.strip()]


def _license_info(license_doc):
	return {"status": license_doc.status, "valid_till": str(license_doc.valid_till or "") or None, "modules": _modules(license_doc)}


def _count_usage(license_doc, units):
	if not units:
		return
	month = nowdate()[:7]
	used = license_doc.usage_this_month if license_doc.usage_month == month else 0
	frappe.db.set_value("AI License", license_doc.name, {"usage_month": month, "usage_this_month": used + units}, update_modified=False)


def _log(license_doc, task, result, units=0, usage=None, note=None):
	try:
		frappe.get_doc({
			"doctype": "AI Usage Log",
			"license": license_doc.name if license_doc else None,
			"task": (task or "")[:140],
			"result": result,
			"units": units,
			"input_tokens": (usage or {}).get("input_tokens", 0),
			"output_tokens": (usage or {}).get("output_tokens", 0),
			"note": (note or "")[:500],
		}).insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		frappe.log_error(title="Abenext server: usage log failed")
