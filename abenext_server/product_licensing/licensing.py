# Copyright (c) 2026, Abenext. All rights reserved.
"""Licensing v2 for Abenext applications (Connect, Engage, CRM, Studio).

One complete application, one licence, one customer site. The contract is
abenext-platform docs/contracts/licensing-api-v2.md; this module holds the server rules:
licence state, signed envelopes, signing keys, activation codes and paid-through dates.
"""

import base64
import hashlib
import json
import secrets
import time

import frappe
from frappe.utils import add_days, cint, get_datetime, getdate, now_datetime, nowdate

PRODUCTS = {
	"abenext_connect": ("Abenext Connect", "CONN"),
	"abenext_engage": ("Abenext Engage", "ENGA"),
	"abenext_crm": ("Abenext CRM", "CRMX"),
	"abenext_studio": ("Abenext Studio", "STUD"),
}
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
KEY_CONFIG = "abenext_v2_private_keys"


def canonical(obj) -> bytes:
	"""The exact bytes that are signed: sorted keys, no spaces, ASCII only, UTF-8."""
	return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def ensure_products():
	"""Create the four product records if they're missing (install and migrate)."""
	for product_id, (name, prefix) in PRODUCTS.items():
		if not frappe.db.exists("Abenext Product", product_id):
			frappe.get_doc(
				{
					"doctype": "Abenext Product",
					"product_id": product_id,
					"product_name": name,
					"code_prefix": prefix,
					"enabled": 1,
					"grant_seconds": 240 if product_id == "abenext_engage" else 120,
				}
			).insert(ignore_permissions=True)


# ------------------------------------------------------------------------------------ state
def product_settings(product):
	p = frappe.get_cached_doc("Abenext Product", product)
	return {
		"grace_days": cint(p.grace_days) if p.grace_days is not None else 10,
		"offline_days": cint(p.offline_days) or 7,
		"grant_seconds": cint(p.grant_seconds) or 120,
	}


def grace_days_for(lic):
	if lic.get("grace_days") not in (None, "", 0):
		return max(0, cint(lic.grace_days))
	return product_settings(lic.product)["grace_days"]


def valid_through(lic):
	"""Last paid or manually extended day, or None."""
	dates = [getdate(d) for d in (lic.get("paid_through"), lic.get("extended_until")) if d]
	return max(dates) if dates else None


def _follow_parent(lic):
	"""A website licence made by a software house's licence follows it: dates, pause and suspension."""
	parent_name = lic.get("parent_licence")
	if not parent_name or not frappe.db.exists("Abenext Product Licence", parent_name):
		return lic
	parent = frappe.db.get_value(
		"Abenext Product Licence",
		parent_name,
		["status", "on_hold", "paid_through", "extended_until", "grace_days"],
		as_dict=True,
	)
	merged = frappe._dict(lic.as_dict() if hasattr(lic, "as_dict") else dict(lic))
	merged.update(
		{
			"paid_through": parent.paid_through,
			"extended_until": parent.extended_until,
			"grace_days": parent.grace_days,
			"on_hold": cint(lic.get("on_hold")) or cint(parent.on_hold),
			# the website's own Revoked or Suspended wins; otherwise the software house's status
			"status": lic.status if lic.status in ("Revoked", "Suspended") else parent.status,
		}
	)
	return merged


def compute_state(lic, today=None):
	"""(state, read_only_reason, paid_through, grace_until) for a licence, on the server's dates."""
	lic = _follow_parent(lic)
	today = getdate(today or nowdate())
	through = valid_through(lic)
	grace_until = add_days(through, grace_days_for(lic)) if through else None
	if lic.get("on_hold"):
		return "read_only", "paused", through, grace_until
	if lic.status == "Revoked":
		return "read_only", "revoked", through, grace_until
	if lic.status == "Suspended":
		return "read_only", "suspended", through, grace_until
	if not through:
		return "read_only", "expired", None, None
	if today <= through:
		return "active", None, through, grace_until
	if today <= getdate(grace_until):
		return "grace", None, through, grace_until
	return "read_only", "expired", through, grace_until


def bump_epoch(name):
	"""Revocation: every older grant stops being acceptable to the client."""
	frappe.db.sql(
		"update `tabAbenext Product Licence` set revocation_epoch = revocation_epoch + 1 where name = %s",
		name,
	)


def refresh_state(name):
	"""Store the computed state; raise the revocation epoch when the licence turns read-only."""
	lic = frappe.get_doc("Abenext Product Licence", name)
	state, reason, _through, _grace = compute_state(lic)
	label = state if not reason else f"{state}:{reason}"
	if label != (lic.last_state or ""):
		if state == "read_only":
			bump_epoch(name)
		frappe.db.set_value("Abenext Product Licence", name, "last_state", label, update_modified=False)
	return state, reason


def daily():
	for name in frappe.get_all("Abenext Product Licence", pluck="name"):
		try:
			refresh_paid_through(name)
			refresh_state(name)
		except Exception:
			frappe.log_error(title=f"Abenext licensing: daily refresh failed for {name}")
	expire_unsettled_grants()


# ------------------------------------------------------------------------------ billing (F4 rules)
def refresh_paid_through(name):
	"""Paid Through = end of the latest subscription invoice that is really paid (same rule as F4)."""
	from abenext_server.billing import _paid_until

	cur = frappe.db.get_value("Abenext Product Licence", name, ["subscription", "paid_through"], as_dict=True)
	if not cur or not cur.subscription:
		return
	paid = _paid_until(cur.subscription)
	if paid != (getdate(cur.paid_through) if cur.paid_through else None):
		frappe.db.set_value("Abenext Product Licence", name, "paid_through", paid)
	refresh_state(name)


def refresh_for_subscriptions(subscriptions):
	for name in frappe.get_all(
		"Abenext Product Licence", filters={"subscription": ["in", list(subscriptions)]}, pluck="name"
	):
		refresh_paid_through(name)


# ------------------------------------------------------------------------------- signing keys
def _private_keys():
	return frappe.conf.get(KEY_CONFIG) or {}


def active_key():
	"""(kid, Ed25519PrivateKey) used for new signatures."""
	from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

	rows = frappe.get_all(
		"Abenext Signing Key",
		filters={"status": "Active"},
		fields=["kid"],
		order_by="not_before desc",
		limit=1,
	)
	if not rows:
		return None, None
	raw = _private_keys().get(rows[0].kid)
	if not raw:
		return None, None
	return rows[0].kid, Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw))


def envelope(payload):
	kid, key = active_key()
	if not key:
		raise frappe.ValidationError("No active signing key is configured.")
	return {
		"alg": "Ed25519",
		"kid": kid,
		"payload": payload,
		"signature": base64.b64encode(key.sign(canonical(payload))).decode(),
	}


@frappe.whitelist(methods=["POST"])
def generate_signing_key():
	"""Create a new Ed25519 key: private part in site_config, public part in Abenext Signing Key.

	The previous active key becomes Retiring, so clients that already trust it keep working. Retire it
	after the offline period has passed. Back up site_config.json off the server afterwards.
	"""
	frappe.only_for("System Manager")
	from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
	from cryptography.hazmat.primitives.serialization import (
		Encoding,
		NoEncryption,
		PrivateFormat,
		PublicFormat,
	)
	from frappe.installer import update_site_config

	key = Ed25519PrivateKey.generate()
	kid = "prod-" + now_datetime().strftime("%Y%m%d-%H%M%S")
	private = base64.b64encode(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode()
	keys = dict(_private_keys())
	keys[kid] = private
	update_site_config(KEY_CONFIG, keys)
	frappe.local.conf[KEY_CONFIG] = keys
	for old in frappe.get_all("Abenext Signing Key", filters={"status": "Active"}, pluck="name"):
		frappe.db.set_value("Abenext Signing Key", old, "status", "Retiring")
	frappe.get_doc(
		{
			"doctype": "Abenext Signing Key",
			"kid": kid,
			"status": "Active",
			"public_key": base64.b64encode(
				key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
			).decode(),
			"not_before": now_datetime(),
		}
	).insert(ignore_permissions=True)
	return kid


def public_keys():
	return [
		{
			"kid": k.kid,
			"alg": "Ed25519",
			"public_key": k.public_key,
			"status": k.status.lower(),
			"not_before": int(get_datetime(k.not_before).timestamp()),
			"not_after": int(get_datetime(k.not_after).timestamp()) if k.not_after else None,
		}
		for k in frappe.get_all(
			"Abenext Signing Key",
			filters={"status": ["in", ["Active", "Retiring"]]},
			fields=["kid", "public_key", "status", "not_before", "not_after"],
			order_by="not_before desc",
		)
	]


# ----------------------------------------------------------------------------- activation codes
def hash_code(code):
	return hashlib.sha256(code.strip().upper().encode()).hexdigest()


@frappe.whitelist(methods=["POST"])
def create_activation_code(licence, bound_site=None):
	"""Create a single-use code for this licence's product, valid 24 hours. Shown once; only a hash is kept."""
	frappe.only_for("System Manager")
	return issue_activation_code(licence, bound_site)


def issue_activation_code(licence, bound_site=None):
	"""Create the code. Callers check who may ask: Desk (System Manager) or the customer portal (owner)."""
	lic = frappe.get_doc("Abenext Product Licence", licence)
	prefix = frappe.db.get_value("Abenext Product", lic.product, "code_prefix")
	groups = ["".join(secrets.choice(CROCKFORD) for _ in range(4)) for _ in range(3)]
	code = f"ABX-{prefix}-" + "-".join(groups)
	frappe.get_doc(
		{
			"doctype": "Abenext Activation Code",
			"licence": lic.name,
			"product": lic.product,
			"code_hash": hash_code(code),
			"code_hint": groups[-1],
			"bound_site": (bound_site or "").strip().lower() or None,
			"expires_at": frappe.utils.add_to_date(now_datetime(), hours=24),
		}
	).insert(ignore_permissions=True)
	return code


# ------------------------------------------------------------------- websites of one licence (Studio)
STUDIO = "abenext_studio"


def site_limit(lic) -> int:
	"""How many websites the licence covers; 0 means unlimited."""
	if cint(lic.get("site_limit_override")):
		return cint(lic.site_limit_override)
	return cint(frappe.db.get_value("Abenext Product Plan", lic.plan, "site_limit"))


def storage_mb(lic) -> int:
	return cint(frappe.db.get_value("Abenext Product Plan", lic.plan, "storage_mb"))


def websites(lic) -> list:
	"""Website licences made from this licence that still count (not withdrawn)."""
	return frappe.get_all(
		"Abenext Product Licence",
		filters={"parent_licence": lic.name, "status": ["!=", "Revoked"]},
		fields=["name", "site_domain", "installation_id", "activated_on", "status"],
		order_by="creation",
	)


def issue_site_code(lic, site_domain):
	"""An activation code for one more website of a software house's licence. Counts against its limit.

	Asking again for the same website, before or after it was activated, gives a new code for the same place:
	a lost code never uses up a second one."""
	site_domain = site_domain.strip().lower()
	frappe.db.sql("select name from `tabAbenext Product Licence` where name = %s for update", lic.name)
	mine = frappe.db.get_value(
		"Abenext Product Licence",
		{"parent_licence": lic.name, "site_domain": site_domain, "status": ["!=", "Revoked"]},
	) or frappe.db.get_value(
		"Abenext Product Licence",
		{"parent_licence": lic.name, "pending_site": site_domain, "status": ["!=", "Revoked"]},
	)
	if not mine:
		limit = site_limit(lic)
		if limit and len(websites(lic)) >= limit:
			return None
		child = frappe.get_doc(
			{
				"doctype": "Abenext Product Licence",
				"product": lic.product,
				"plan": lic.plan,
				"customer": lic.customer,
				"parent_licence": lic.name,
				"pending_site": site_domain,
				"status": "Active",
			}
		)
		child.flags.ignore_permissions = True
		child.insert()
		mine = child.name
	frappe.db.sql(  # earlier unused codes for this place stop working
		"""update `tabAbenext Activation Code` set expires_at = %s where licence = %s and used_at is null""",
		(now_datetime(), mine),
	)
	return issue_activation_code(mine, bound_site=site_domain)


def release_site(lic, site_domain):
	"""Free a website's place: its licence is withdrawn and the website becomes view-only."""
	name = frappe.db.get_value(
		"Abenext Product Licence",
		{"parent_licence": lic.name, "status": ["!=", "Revoked"], "site_domain": site_domain},
	) or frappe.db.get_value(
		"Abenext Product Licence",
		{"parent_licence": lic.name, "status": ["!=", "Revoked"], "pending_site": site_domain},
	)
	if not name:
		return False
	frappe.db.set_value("Abenext Product Licence", name, "status", "Revoked")
	bump_epoch(name)
	return True


def new_id(prefix):
	return prefix + "".join(secrets.choice("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(20))


# ------------------------------------------------------------------------------- grants upkeep
def expire_unsettled_grants():
	"""Grants never settled within 24 hours become Held (unknown outcome) for reconciliation."""
	cutoff = frappe.utils.add_to_date(now_datetime(), hours=-24)
	frappe.db.sql(
		"""update `tabAbenext Usage Reservation` set status = 'Held', outcome = 'unknown'
		where status = 'Reserved' and expires_at < %s""",
		cutoff,
	)


def entitlement_payload(lic, now=None):
	now = int(now or time.time())
	settings = product_settings(lic.product)
	state, reason, through, grace_until = compute_state(lic)
	plan = frappe.get_cached_doc("Abenext Product Plan", lic.plan)
	product = frappe.get_cached_doc("Abenext Product", lic.product)
	period = nowdate()[:7]
	meters = {}
	for row in plan.usage:
		used = cint(
			frappe.db.get_value(
				"Abenext Usage Meter", {"meter_key": f"{lic.name}|{row.meter}|{period}"}, "used"
			)
		)
		if row.unlimited:
			continue
		meters[row.meter] = {
			"period": period,
			"included": cint(row.included),
			"used": used,
			"remaining": max(0, cint(row.included) - used),
		}
	return {
		"type": "entitlement",
		"version": 2,
		"iss": "abenext.com",
		"aud": lic.installation_id,
		"entitlement_id": new_id("EN-"),
		"product": lic.product,
		"licence_id": lic.name,
		"customer_id": lic.customer or "",
		"installation_id": lic.installation_id,
		"site_domain": lic.site_domain,
		"plan": lic.plan,
		"state": state,
		"read_only_reason": reason,
		"paid_through": str(through or "1970-01-01"),
		"grace_until": str(grace_until or "1970-01-01"),
		"issued_at": now,
		"refresh_after": now + 6 * 3600,
		"offline_valid_until": now + settings["offline_days"] * 86400,
		"revocation_epoch": cint(lic.revocation_epoch),
		"features": sorted({f.feature_id for f in product.features}),
		"meters": meters,
	}
