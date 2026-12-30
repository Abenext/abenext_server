# Copyright (c) 2026, Abenext. All rights reserved.
"""Licensing API v2 endpoints: activate, entitlement, grant, settle, keys, catalogue.

Contract: abenext-platform docs/contracts/licensing-api-v2.md. Every reply is checked against that
contract's schemas and fixtures. Abenext AI keeps using api.process (v1); nothing here touches v1.
"""

import hashlib
import hmac
import json
import re
import time

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from abenext_server.product_licensing import licensing as lic_mod

MAX_BODY = 64 * 1024
CLOCK_SKEW = 300
NONCE_TTL = 600
RATE_PER_MINUTE = 120

DOMAIN = r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]"
UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
NONCE = r"[A-Za-z0-9_-]{16,64}"
DIGEST = r"[0-9a-f]{64}"
FEATURE = r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+"
OPERATION = r"[A-Za-z0-9_.:-]{8,128}"
CODE = r"ABX-(CONN|ENGA|CRMX|STUD)-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}"
ACTIONS = {"read", "write", "receive", "send", "schedule", "ai_draft", "call", "sync"}
PRODUCTS = set(lic_mod.PRODUCTS)


class V2Error(Exception):
	def __init__(self, status, code, message, retryable=False, licence=None):
		super().__init__(message)
		self.status, self.code, self.message, self.retryable, self.licence = (
			status,
			code,
			message,
			retryable,
			licence,
		)


# -------------------------------------------------------------------------------- validation
def _str(pattern, maxlen=None):
	rx = re.compile(f"^{pattern}$")
	return lambda v: isinstance(v, str) and (maxlen is None or len(v) <= maxlen) and bool(rx.match(v))


def _int(lo, hi):
	return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _enum(values):
	return lambda v: v in values


TS = _int(1700000000, 4102444800)
COMMON = {
	"product": (_enum(PRODUCTS), True),
	"site_domain": (_str(DOMAIN), True),
	"installation_id": (_str(UUID4), True),
	"timestamp": (TS, True),
	"nonce": (_str(NONCE), True),
}
SCHEMAS = {
	"activate": {
		**COMMON,
		"activation_code": (_str(CODE), True),
		"app_version": (_str(r".{1,40}"), True),
		"frappe_version": (_str(r".{1,40}"), True),
	},
	"entitlement": {**COMMON, "app_version": (_str(r".{1,40}"), True)},
	"grant": {
		**COMMON,
		"feature": (_str(FEATURE), True),
		"action": (_enum(ACTIONS), True),
		"operation_id": (_str(OPERATION), True),
		"scope_digest": (_str(DIGEST), True),
		"payload_digest": (_str(DIGEST), True),
		"meter": (_str(FEATURE), False),
		"units": (_int(0, 100000), False),
	},
	# A software house's Studio licence makes, lists and frees the licences of its websites.
	"site_code": {**COMMON, "website_domain": (_str(DOMAIN), True)},
	"release_site": {**COMMON, "website_domain": (_str(DOMAIN), True)},
	"websites": {**COMMON},
	"settle": {
		**COMMON,
		"grant_id": (_str(r"GR-[0-9A-Z]{20}"), True),
		"operation_id": (_str(OPERATION), True),
		"outcome": (_enum({"used", "unused", "unknown"}), True),
		"units_used": (_int(0, 100000), False),
	},
}


def _validate(body, schema_name):
	schema = SCHEMAS[schema_name]
	if not isinstance(body, dict):
		raise V2Error(400, "INVALID_REQUEST", "The request body must be a JSON object.")
	extra = set(body) - set(schema)
	if extra:
		raise V2Error(400, "INVALID_REQUEST", "Unexpected field: %s." % sorted(extra)[0])
	for field, (check, required) in schema.items():
		if field not in body:
			if required:
				raise V2Error(400, "INVALID_REQUEST", "Missing field: %s." % field)
			continue
		if not check(body[field]):
			raise V2Error(400, "INVALID_REQUEST", "Invalid value for %s." % field)


def _read_json(schema_name):
	raw = frappe.request.get_data() or b""
	if len(raw) > MAX_BODY:
		raise V2Error(400, "INVALID_REQUEST", "Request too large.")
	try:
		body = json.loads(raw)
	except ValueError:
		raise V2Error(400, "INVALID_REQUEST", "The request body is not valid JSON.") from None
	return raw, body


def _fresh(body, nonce_key):
	if abs(time.time() - body["timestamp"]) > CLOCK_SKEW:
		raise V2Error(401, "STALE_TIMESTAMP", "The request time is too far from the server time.", True)
	key = frappe.cache().make_key(nonce_key)
	if not frappe.cache().set(key, b"1", nx=True, ex=NONCE_TTL):
		raise V2Error(401, "REPLAYED_NONCE", "Repeated request.")


def _rate(bucket):
	key = frappe.cache().make_key("abx_v2_rate:%s:%s" % (bucket, int(time.time() // 60)))
	count = frappe.cache().incr(key)
	if count == 1:
		frappe.cache().expire(key, 120)
	if count > RATE_PER_MINUTE:
		raise V2Error(429, "RATE_LIMITED", "Too many requests. Try again in a minute.", True)


def _signed(schema_name):
	"""Authenticate an HMAC-signed request and return (licence doc, body)."""
	raw, body = _read_json(schema_name)
	licence_id = frappe.get_request_header("X-Abenext-Licence") or ""
	signature = frappe.get_request_header("X-Abenext-Signature") or ""
	product = frappe.get_request_header("X-Abenext-Product") or ""
	if not licence_id or not signature:
		raise V2Error(401, "UNSIGNED", "Signed request required.")
	if not re.fullmatch(r"[0-9a-f]{64}", signature):
		raise V2Error(401, "BAD_SIGNATURE", "Invalid signature.")
	if not re.fullmatch(r"ABX-LIC-[0-9]{10}", licence_id) or not frappe.db.exists(
		"Abenext Product Licence", licence_id
	):
		raise V2Error(401, "UNKNOWN_LICENCE", "Unknown licence.")
	lic = frappe.get_doc("Abenext Product Licence", licence_id)
	secret = lic.get_password("signing_secret", raise_exception=False)
	if not secret:
		raise V2Error(401, "UNKNOWN_LICENCE", "This licence hasn't been activated.")
	expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
	if not hmac.compare_digest(expected, signature):
		raise V2Error(401, "BAD_SIGNATURE", "Invalid signature.")
	_validate(body, schema_name)
	_fresh(body, "abx_v2_nonce:%s:%s" % (lic.name, body["nonce"]))
	_rate(lic.name)
	if body["product"] != lic.product or product != lic.product:
		raise V2Error(403, "PRODUCT_MISMATCH", "This licence is for another product.")
	if body["site_domain"] != lic.site_domain:
		raise V2Error(403, "SITE_MISMATCH", "This licence is bound to another site.")
	if body["installation_id"] != lic.installation_id:
		raise V2Error(403, "INSTALLATION_MISMATCH", "This licence is bound to another installation.")
	return lic, body


def _reply(fn):
	"""Run an endpoint; turn V2Error into the contract's error reply."""
	try:
		return fn()
	except V2Error as exc:
		frappe.db.rollback()
		frappe.local.response.http_status_code = exc.status
		reply = {"ok": False, "error": {"code": exc.code, "message": exc.message, "retryable": exc.retryable}}
		if exc.licence is not None and exc.licence.installation_id:
			try:
				reply["entitlement"] = lic_mod.envelope(lic_mod.entitlement_payload(exc.licence))
			except Exception:
				pass
		if exc.status == 429 and getattr(frappe.local, "response_headers", None) is not None:
			frappe.local.response_headers.set("Retry-After", "60")
		return reply
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Abenext licensing v2: request failed")
		frappe.local.response.http_status_code = 500
		return {
			"ok": False,
			"error": {
				"code": "INTERNAL",
				"message": "The server could not process this request.",
				"retryable": True,
			},
		}


# ---------------------------------------------------------------------------------- activate
@frappe.whitelist(allow_guest=True, methods=["POST"])
def activate():
	return _reply(_activate)


def _activate():
	_raw, body = _read_json("activate")
	_rate("ip:%s" % (frappe.local.request_ip or "unknown"))
	_validate(body, "activate")
	_fresh(body, "abx_v2_activate_nonce:%s" % body["nonce"])
	invalid = V2Error(
		404,
		"ACTIVATION_CODE_INVALID",
		"The activation code is unknown, used, expired or for another product.",
	)
	code = frappe.db.get_value(
		"Abenext Activation Code",
		{"code_hash": lic_mod.hash_code(body["activation_code"])},
		["name", "licence", "product", "bound_site", "expires_at", "used_at"],
		as_dict=True,
	)
	if (
		not code
		or code.used_at
		or get_datetime(code.expires_at) < now_datetime()
		or code.product != body["product"]
	):
		raise invalid
	if code.bound_site and code.bound_site != body["site_domain"]:
		raise invalid
	other = frappe.db.get_value(
		"Abenext Product Licence",
		{
			"product": body["product"],
			"site_domain": body["site_domain"],
			"name": ["!=", code.licence],
			"status": ["!=", "Revoked"],
		},
	)
	if other:
		raise V2Error(403, "SITE_MISMATCH", "This site already has a licence for this product.")

	frappe.db.sql(
		"""update `tabAbenext Activation Code` set used_at = %s, used_by_installation = %s
		where name = %s and used_at is null""",
		(now_datetime(), body["installation_id"], code.name),
	)
	if not frappe.db._cursor.rowcount:
		raise invalid
	lic = frappe.get_doc("Abenext Product Licence", code.licence)
	secret = frappe.generate_hash(length=48) + frappe.generate_hash(length=16)
	lic.update(
		{
			"site_domain": body["site_domain"],
			"installation_id": body["installation_id"],
			"activated_on": now_datetime(),
			"app_version": body["app_version"],
			"last_seen": now_datetime(),
			"signing_secret": secret,
		}
	)
	lic.flags.ignore_permissions = True
	lic.save()
	lic_mod.bump_epoch(lic.name)  # grants for any earlier installation stop being acceptable
	lic.reload()
	entitlement = lic_mod.envelope(lic_mod.entitlement_payload(lic))
	frappe.db.commit()
	return {
		"ok": True,
		"licence_id": lic.name,
		"signing_secret": secret,
		"entitlement": entitlement,
		"keys": lic_mod.public_keys(),
	}


# ------------------------------------------------------------------------------- entitlement
@frappe.whitelist(allow_guest=True, methods=["POST"])
def entitlement():
	return _reply(_entitlement)


def _entitlement():
	lic, body = _signed("entitlement")
	lic_mod.refresh_paid_through(lic.name)
	lic_mod.refresh_state(lic.name)
	frappe.db.set_value(
		"Abenext Product Licence",
		lic.name,
		{"app_version": body["app_version"], "last_seen": now_datetime()},
		update_modified=False,
	)
	lic.reload()
	env = lic_mod.envelope(lic_mod.entitlement_payload(lic))
	frappe.db.commit()
	return {"ok": True, "entitlement": env}


# ------------------------------------------------------------------------------------- grant
@frappe.whitelist(allow_guest=True, methods=["POST"])
def grant():
	return _reply(_grant)


def _feature(lic, feature_id):
	product = frappe.get_cached_doc("Abenext Product", lic.product)
	for row in product.features:
		if row.feature_id == feature_id:
			return row
	raise V2Error(400, "UNKNOWN_FEATURE", "This feature isn't registered for the product.")


def _grant():
	lic, body = _signed("grant")
	row = _feature(lic, body["feature"])
	if body["action"] not in {a.strip() for a in (row.actions or "").split(",")}:
		raise V2Error(400, "INVALID_ACTION", "This action isn't allowed for the feature.")
	meter = row.meter or None
	if body.get("meter") not in (None, meter):
		raise V2Error(400, "UNKNOWN_METER", "This meter isn't the feature's meter.")
	units = cint(body.get("units")) if meter else 0
	op_key = "%s|%s" % (lic.name, body["operation_id"])
	# One grant at a time per licence: the idempotency check, the reservation and the usage counter
	# then can't interleave or deadlock. Different licences still run in parallel.
	frappe.db.sql("select name from `tabAbenext Product Licence` where name = %s for update", lic.name)

	existing = _existing_grant(lic, body, op_key, meter, units)
	if existing:
		return existing

	state, _reason, _t, _g = lic_mod.compute_state(lic)
	if state == "read_only":
		raise V2Error(
			402, "LICENCE_READ_ONLY", "The licence is read-only. Renew to restore full use.", licence=lic
		)

	now = int(time.time())
	payload = {
		"type": "grant",
		"version": 2,
		"iss": "abenext.com",
		"aud": lic.installation_id,
		"grant_id": lic_mod.new_id("GR-"),
		"reservation_id": lic_mod.new_id("RS-"),
		"product": lic.product,
		"licence_id": lic.name,
		"customer_id": lic.customer or "",
		"installation_id": lic.installation_id,
		"site_domain": lic.site_domain,
		"feature": body["feature"],
		"action": body["action"],
		"operation_id": body["operation_id"],
		"scope_digest": body["scope_digest"],
		"payload_digest": body["payload_digest"],
		"meter": meter,
		"units": units,
		"revocation_epoch": cint(lic.revocation_epoch),
		"issued_at": now,
		"expires_at": now + lic_mod.product_settings(lic.product)["grant_seconds"],
	}
	period = frappe.utils.nowdate()[:7]
	try:
		frappe.get_doc(
			{
				"doctype": "Abenext Usage Reservation",
				"reservation_id": payload["reservation_id"],
				"grant_id": payload["grant_id"],
				"op_key": op_key,
				"licence": lic.name,
				"operation_id": body["operation_id"],
				"feature": body["feature"],
				"action": body["action"],
				"status": "Reserved",
				"meter": meter,
				"period": period,
				"units": units,
				"units_charged": 0,
				"expires_at": frappe.utils.add_to_date(now_datetime(), seconds=payload["expires_at"] - now),
				"scope_digest": body["scope_digest"],
				"payload_digest": body["payload_digest"],
				"grant_payload": json.dumps(payload, sort_keys=True),
			}
		).insert(ignore_permissions=True)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback()  # a parallel request with the same operation won the race
		existing = _existing_grant(lic, body, op_key, meter, units)
		if existing:
			return existing
		raise
	if meter and units:
		_reserve_units(lic, meter, period, units)
	env = lic_mod.envelope(payload)
	frappe.db.commit()
	return {"ok": True, "grant": env}


def _existing_grant(lic, body, op_key, meter, units):
	"""Same operation again: the same grant. Changed scope or payload: a conflict."""
	res = frappe.db.get_value(
		"Abenext Usage Reservation",
		{"op_key": op_key},
		[
			"name",
			"feature",
			"action",
			"scope_digest",
			"payload_digest",
			"meter",
			"units",
			"status",
			"grant_payload",
		],
		as_dict=True,
	)
	if not res:
		return None
	same = (
		res.feature,
		res.action,
		res.scope_digest,
		res.payload_digest,
		res.meter or None,
		cint(res.units),
	) == (body["feature"], body["action"], body["scope_digest"], body["payload_digest"], meter, units)
	if not same:
		raise V2Error(
			409, "OPERATION_CONFLICT", "This operation ID was already used with a different scope or payload."
		)
	payload = json.loads(res.grant_payload)
	if res.status == "Reserved" and payload["expires_at"] < time.time():
		state, _r, _t, _g = lic_mod.compute_state(lic)
		if state == "read_only":
			raise V2Error(
				402, "LICENCE_READ_ONLY", "The licence is read-only. Renew to restore full use.", licence=lic
			)
		now = int(time.time())
		payload.update(
			{
				"issued_at": now,
				"expires_at": now + lic_mod.product_settings(lic.product)["grant_seconds"],
				"revocation_epoch": cint(lic.revocation_epoch),
			}
		)
		frappe.db.set_value(
			"Abenext Usage Reservation",
			res.name,
			{
				"grant_payload": json.dumps(payload, sort_keys=True),
				"expires_at": frappe.utils.add_to_date(now_datetime(), seconds=payload["expires_at"] - now),
			},
		)
	env = lic_mod.envelope(payload)
	frappe.db.commit()
	return {"ok": True, "grant": env}


def _reserve_units(lic, meter, period, units):
	plan = frappe.get_cached_doc("Abenext Product Plan", lic.plan)
	row = next((u for u in plan.usage if u.meter == meter), None)
	if not row:
		frappe.db.rollback()
		raise V2Error(402, "QUOTA_EXHAUSTED", "The plan includes no usage for this meter.")
	key = "%s|%s|%s" % (lic.name, meter, period)
	# Create the period's counter if needed. INSERT IGNORE waits for a parallel insert and then skips,
	# so the first grants of a month can't collide (tested with parallel requests).
	frappe.db.sql(
		"""insert ignore into `tabAbenext Usage Meter`
		(name, meter_key, licence, meter, period, used, creation, modified, owner, modified_by, docstatus, idx)
		values (%(name)s, %(k)s, %(lic)s, %(meter)s, %(period)s, 0, %(now)s, %(now)s, 'Administrator', 'Administrator', 0, 0)""",
		{
			"name": frappe.generate_hash(length=10),
			"k": key,
			"lic": lic.name,
			"meter": meter,
			"period": period,
			"now": now_datetime(),
		},
	)
	limit = -1 if row.unlimited else cint(row.included)
	frappe.db.sql(
		"""update `tabAbenext Usage Meter` set used = used + %(u)s
		where meter_key = %(k)s and (%(limit)s < 0 or used + %(u)s <= %(limit)s)""",
		{"u": units, "k": key, "limit": limit},
	)
	if not frappe.db._cursor.rowcount:
		frappe.db.rollback()
		raise V2Error(402, "QUOTA_EXHAUSTED", "This month's included usage for %s is used up." % meter)


def _give_back(licence, meter, period, units):
	if meter and units > 0:
		frappe.db.sql(
			"update `tabAbenext Usage Meter` set used = greatest(used - %s, 0) where meter_key = %s",
			(units, "%s|%s|%s" % (licence, meter, period)),
		)


# ------------------------------------------------------------------------------------ settle
@frappe.whitelist(allow_guest=True, methods=["POST"])
def settle():
	return _reply(_settle)


def _settle():
	lic, body = _signed("settle")
	name = frappe.db.get_value(
		"Abenext Usage Reservation", {"grant_id": body["grant_id"], "licence": lic.name}
	)
	if not name:
		raise V2Error(400, "INVALID_REQUEST", "Unknown grant.")
	frappe.db.sql("select name from `tabAbenext Usage Reservation` where name = %s for update", name)
	res = frappe.get_doc("Abenext Usage Reservation", name)
	if res.operation_id != body["operation_id"]:
		raise V2Error(400, "INVALID_REQUEST", "The operation ID doesn't match the grant.")
	outcome = body["outcome"]
	done = {"Settled": "settled", "Released": "released"}
	if res.status in done:
		if res.outcome == outcome:
			return {
				"ok": True,
				"grant_id": res.grant_id,
				"reservation": done[res.status],
				"units_charged": cint(res.units_charged),
			}
		raise V2Error(409, "GRANT_ALREADY_SETTLED", "This grant was already settled with another outcome.")

	units = cint(res.units)
	if outcome == "used":
		charged = min(cint(body.get("units_used", units)), units)
		_give_back(lic.name, res.meter, res.period, units - charged)
		res.update({"status": "Settled", "units_charged": charged})
		reply = "settled"
	elif outcome == "unused":
		_give_back(lic.name, res.meter, res.period, units)
		res.update({"status": "Released", "units_charged": 0})
		charged, reply = 0, "released"
	else:
		res.update({"status": "Held"})
		charged, reply = 0, "held_for_reconciliation"
	res.update({"outcome": outcome, "settled_on": now_datetime()})
	res.flags.ignore_permissions = True
	res.save()
	frappe.db.commit()
	return {"ok": True, "grant_id": res.grant_id, "reservation": reply, "units_charged": charged}


# ------------------------------------------------------------------- websites of one licence (Studio)
def _parent(schema_name):
	lic, body = _signed(schema_name)
	if lic.product != lic_mod.STUDIO or lic.parent_licence:
		raise V2Error(403, "NOT_ALLOWED", "Only a Studio licence of a software house can manage websites.")
	return lic, body


def _counts(lic):
	limit = lic_mod.site_limit(lic)
	return {"site_limit": limit or None, "sites_used": len(lic_mod.websites(lic)), "storage_mb": lic_mod.storage_mb(lic) or None}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def site_code():
	return _reply(_site_code)


def _site_code():
	lic, body = _parent("site_code")
	if body["website_domain"] == lic.site_domain:
		raise V2Error(400, "INVALID_REQUEST", "A website needs an address of its own.")
	state, _reason, _t, _g = lic_mod.compute_state(lic)
	if state == "read_only":
		raise V2Error(402, "LICENCE_READ_ONLY", "The licence is read-only. Renew to add websites.", licence=lic)
	other = frappe.db.get_value(
		"Abenext Product Licence",
		{"product": lic.product, "site_domain": body["website_domain"], "status": ["!=", "Revoked"], "parent_licence": ["!=", lic.name]},
	)
	if other:
		raise V2Error(403, "SITE_MISMATCH", "This address already has a Studio licence.")
	code = lic_mod.issue_site_code(lic, body["website_domain"])
	if not code:
		frappe.db.rollback()
		raise V2Error(402, "SITE_LIMIT_REACHED", "The plan's number of websites is reached.")
	frappe.db.commit()
	return {"ok": True, "activation_code": code, "website_domain": body["website_domain"], **_counts(lic)}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def release_site():
	return _reply(_release_site)


def _release_site():
	lic, body = _parent("release_site")
	released = lic_mod.release_site(lic, body["website_domain"])
	frappe.db.commit()
	return {"ok": True, "released": released, **_counts(lic)}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def websites():
	return _reply(_websites)


def _websites():
	lic, _body = _parent("websites")
	rows = [
		{"website_domain": w.site_domain or w.pending_site, "activated": bool(w.installation_id), "licence_id": w.name}
		for w in frappe.get_all(
			"Abenext Product Licence",
			filters={"parent_licence": lic.name, "status": ["!=", "Revoked"]},
			fields=["name", "site_domain", "pending_site", "installation_id"],
			order_by="creation",
		)
	]
	return {"ok": True, "websites": rows, **_counts(lic)}


# ------------------------------------------------------------------------------- public reads
@frappe.whitelist(allow_guest=True, methods=["GET"])
def keys():
	return {"keys": lic_mod.public_keys()}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def catalogue():
	"""Public products, plans, prices and included usage. Only plans marked for the catalogue; no customer data."""
	products = []
	# Licensing v2 products only: Abenext AI keeps its own v1 licensing and isn't part of this contract.
	for p in frappe.get_all(
		"Abenext Product",
		filters={"enabled": 1, "licensing_system": ["!=", "Abenext AI v1"]},
		fields=["name", "product_name", "summary"],
		order_by="name",
	):
		plans = []
		for plan_name in frappe.get_all(
			"Abenext Product Plan",
			filters={"product": p.name, "enabled": 1, "show_in_catalogue": 1},
			pluck="name",
			order_by="price",
		):
			plan = frappe.get_cached_doc("Abenext Product Plan", plan_name)
			plans.append(
				{
					"plan": plan.name,
					"name": plan.plan_name,
					"price": float(plan.price or 0),
					"billing_period": plan.billing_period or "month",
					"included_usage": {u.meter: cint(u.included) for u in plan.usage if not u.unlimited},
				}
			)
		if plans:
			products.append(
				{"product": p.name, "name": p.product_name, "summary": p.summary or "", "plans": plans}
			)
	currency = frappe.db.get_default("currency") or "PKR"
	return {"currency": currency, "updated_at": int(time.time()), "products": products}
