# Copyright (c) 2026, Abenext. All rights reserved.
"""One-time catalogue set-up: product descriptions and highlights, invoice Items and one standard plan per product.

    bench --site abenext.com execute abenext_server.product_licensing.catalogue_setup.prepare_products \
        --kwargs "{'available': 'abenext_connect,abenext_engage'}"

Safe to run again: it never overwrites a description, Item or plan that exists. Plans are created without
prices; a plan shows on /pricing only after its portal prices are added in Desk. `available` sets those
products' Release Status to Available (leave it out to change no status).
"""

import frappe

from abenext_server.product_licensing import licensing

PRODUCTS = {
	"abenext_connect": {
		"highlights": "QuickBooks Desktop and Online sync\nDocument intake with OCR review\nShareFile, email and WhatsApp channels\nCustomer portal for document requests",
		"summary": "Connect QuickBooks Desktop and Online, accounting documents with OCR review, ShareFile, email, WhatsApp and a customer portal to ERPNext.",
		"item": "ABX-CONNECT",
		"plan": ("connect-standard", "Connect Standard"),
		"meters": ["messages.count"],
	},
	"abenext_engage": {
		"highlights": "Incoming and outgoing AI calls\nCall reviews, commitments and follow-ups\nAgent knowledge and Voice Studio",
		"summary": "AI voice agents for incoming and outgoing calls, with call reviews, customer commitments, follow-ups and agent knowledge, recorded in ERPNext.",
		"item": "ABX-ENGAGE",
		"plan": ("engage-standard", "Engage Standard"),
		"meters": ["telephony.seconds", "ai.units", "messages.count"],
	},
	"abenext_crm": {
		"highlights": "Organizations, contacts and leads\nOpportunities and sales pipeline\nPlanned: quotations and Social Media Studio",
		"summary": "Organizations, contacts, leads, opportunities and a sales pipeline for your team, built on Frappe.",
		"item": "ABX-CRM",
		"plan": ("crm-standard", "CRM Standard"),
		"meters": [],
	},
	"abenext_studio": {
		"highlights": "Templates, pages and components\nPublishing with rollback\nPlanned: visual editor",
		"summary": "Build your company website from templates and components, then publish and roll back from inside ERPNext.",
		"item": "ABX-STUDIO",
		"plan": ("studio-standard", "Studio Standard"),
		"meters": [],
	},
}


def _item_group():
	for name in ("Services", "Service"):
		if frappe.db.exists("Item Group", {"name": name, "is_group": 0}):
			return name
	return frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name", order_by="lft", limit=1)[0]


def prepare_products(available=None):
	licensing.ensure_products()
	make_available = {p.strip() for p in (available or "").split(",") if p.strip()}
	unknown = make_available - set(PRODUCTS)
	if unknown:
		frappe.throw(f"Unknown product: {', '.join(sorted(unknown))}")
	report = {}
	for product, spec in PRODUCTS.items():
		done = []
		doc = frappe.get_doc("Abenext Product", product)
		if not (doc.summary or "").strip():
			doc.summary = spec["summary"]
			done.append("description")
		if not (doc.highlights or "").strip():
			doc.highlights = spec["highlights"]
			done.append("highlights")
		if product in make_available and doc.release_status != "Available":
			doc.release_status = "Available"
			done.append("available")
		if done:
			doc.save(ignore_permissions=True)

		if not frappe.db.exists("Item", spec["item"]):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": spec["item"],
					"item_name": f"{doc.product_name} subscription",
					"description": f"{doc.product_name}: one licence for one ERPNext site. {spec['summary']}",
					"item_group": _item_group(),
					"stock_uom": "Nos",
					"is_stock_item": 0,
					"is_sales_item": 1,
					"is_purchase_item": 0,
				}
			).insert(ignore_permissions=True)
			done.append(f"item {spec['item']}")

		plan_id, plan_name = spec["plan"]
		if not frappe.db.exists("Abenext Product Plan", plan_id):
			frappe.get_doc(
				{
					"doctype": "Abenext Product Plan",
					"plan_id": plan_id,
					"plan_name": plan_name,
					"product": product,
					"enabled": 1,
					"show_in_catalogue": 1,
					"allow_trial": 1,
					"item": spec["item"],
					"price": 0,
					"billing_period": "month",
					"usage": [{"meter": m, "included": 0} for m in spec["meters"]],
				}
			).insert(ignore_permissions=True)
			done.append(f"plan {plan_id} (add prices)")
		report[product] = done or ["unchanged"]
	frappe.db.commit()
	return report
