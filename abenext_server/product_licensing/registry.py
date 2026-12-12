# Copyright (c) 2026, Abenext. All rights reserved.
"""Load approved feature and meter IDs into the products, and issue integration-test licences.

registry.json here is a copy of abenext-platform contracts/licensing-api-v2/registry.json (the source of
truth). Only entries with status "approved" are loaded; the server refuses every other feature.

    bench --site abenext.com execute abenext_server.product_licensing.registry.sync
    bench --site abenext.com execute abenext_server.product_licensing.registry.create_integration_licence \
        --kwargs "{'product': 'abenext_engage', 'site_domain': 'engage-test.example.com'}"
"""

import json
import os

import frappe
from frappe.utils import add_days, nowdate

from abenext_server.product_licensing import licensing

BUNDLED = os.path.join(os.path.dirname(__file__), "registry.json")
INTEGRATION_USAGE = {"messages.count": 1000, "ai.units": 1000, "telephony.seconds": 36000}


def load(path=None):
	with open(path or BUNDLED) as f:
		return json.load(f)


def approved_features(registry):
	meters = {k for k, v in registry.get("meters", {}).items() if v.get("status") == "approved"}
	out = {}
	for feature_id, f in sorted(registry.get("features", {}).items()):
		if f.get("status") != "approved":
			continue
		if f.get("meter") and f["meter"] not in meters:
			frappe.throw(f"{feature_id} uses meter {f['meter']}, which isn't approved.")
		out.setdefault(f["product"], []).append(
			{
				"feature_id": feature_id,
				"actions": ",".join(f["actions"]),
				"meter": f.get("meter") or None,
				"description": (f.get("description") or "")[:500],
			}
		)
	return out


def sync(path=None):
	"""Make each product's feature list match the approved registry exactly. Safe to run again."""
	licensing.ensure_products()
	wanted = approved_features(load(path))
	report = {}
	for product in licensing.PRODUCTS:
		doc = frappe.get_doc("Abenext Product", product)
		before = {r.feature_id: (r.actions, r.meter or None) for r in doc.features}
		rows = wanted.get(product, [])
		after = {r["feature_id"]: (r["actions"], r["meter"]) for r in rows}
		if before != after:
			doc.set("features", rows)
			doc.save(ignore_permissions=True)
		report[product] = {
			"features": len(rows),
			"added": sorted(set(after) - set(before)),
			"removed": sorted(set(before) - set(after)),
			"changed": sorted(k for k in set(before) & set(after) if before[k] != after[k]),
		}
	frappe.db.commit()
	frappe.clear_cache(doctype="Abenext Product")
	return report


def create_integration_licence(product, site_domain, days=30):
	"""A test licence for an application team: no customer, valid `days`, generous usage, plus a code
	bound to the team's test site. The code is valid 24 hours; run again with the same site for a new one."""
	if product not in licensing.PRODUCTS:
		frappe.throw(f"Unknown product {product}.")
	site = (site_domain or "").strip().lower()
	plan_id = f"{product}-integration"
	meters = sorted({r.meter for r in frappe.get_doc("Abenext Product", product).features if r.meter})
	if not frappe.db.exists("Abenext Product Plan", plan_id):
		frappe.get_doc(
			{
				"doctype": "Abenext Product Plan",
				"plan_id": plan_id,
				"plan_name": f"{licensing.PRODUCTS[product][0]} integration test",
				"product": product,
				"enabled": 1,
				"show_in_catalogue": 0,
				"allow_trial": 0,
				"price": 0,
				"usage": [{"meter": m, "included": INTEGRATION_USAGE.get(m, 1000)} for m in meters],
			}
		).insert(ignore_permissions=True)
	name = frappe.db.get_value(
		"Abenext Product Licence", {"product": product, "site_domain": site, "status": ["!=", "Revoked"]}
	)
	if name and frappe.db.get_value("Abenext Product Licence", name, "plan") != plan_id:
		frappe.throw(f"{site} already has a real licence ({name}) for {product}. Use another test site.")
	if not name:
		name = (
			frappe.get_doc(
				{
					"doctype": "Abenext Product Licence",
					"product": product,
					"plan": plan_id,
					"status": "Active",
					"site_domain": site,
					"extended_until": add_days(nowdate(), int(days)),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
	code = licensing.issue_activation_code(name, bound_site=site)
	frappe.db.commit()
	return {"licence": name, "site_domain": site, "activation_code": code, "code_valid_hours": 24}
