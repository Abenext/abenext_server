# Copyright (c) 2026, Abenext. All rights reserved.
"""One-time catalogue set-up: product descriptions and highlights, invoice Items and one standard plan per product.

    bench --site abenext.com execute abenext_server.product_licensing.catalogue_setup.prepare_products \
        --kwargs "{'available': 'abenext_connect,abenext_engage'}"

Abenext AI is prepared too (product id `abenext_ai`, licensing system "Abenext AI v1"): one portal plan per enabled
AI Plan (except Trial, which the portal's trial replaces), each linked to Subscription Plans already set up for
that AI Plan's Item, so their configured prices are used. Include `abenext_ai` in `available` to show it.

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


AI_PRODUCT = "abenext_ai"
AI_SPEC = {
	"product_name": "Abenext AI",
	"summary": "AI tools inside ERPNext: bank reconciliation, daily audit checks, payment reminders, a WhatsApp assistant and a customer and supplier portal. Your team approves every action.",
	"highlights": "Bank Reconciliation with suggested entries\nAudit Watchdog daily checks and morning report\nCollections Agent payment reminders\nWhatsApp Assistant and Customer & Supplier Portal\nOpen-source ERPNext app (MIT)",
	"open_source_url": "https://github.com/Abenext/abenext_ai",
}
AI_TOOLS = ("tool_bank_rec", "tool_watchdog", "tool_collections", "tool_whatsapp", "tool_portal")
INTERVAL = {"Month": "month", "Year": "year"}


def prepare_ai(make_available=False):
	"""Abenext AI's catalogue entry and one portal plan per AI Plan, from the AI set-up that already exists."""
	done = []
	if not frappe.db.exists("Abenext Product", AI_PRODUCT):
		frappe.get_doc(
			{
				"doctype": "Abenext Product",
				"product_id": AI_PRODUCT,
				"product_name": AI_SPEC["product_name"],
				"code_prefix": "AI",  # unused: Abenext AI never issues activation codes
				"enabled": 1,
				"licensing_system": "Abenext AI v1",
				"release_status": "Coming soon",
			}
		).insert(ignore_permissions=True)
		done.append("product")
	doc = frappe.get_doc("Abenext Product", AI_PRODUCT)
	if doc.licensing_system != "Abenext AI v1":
		doc.licensing_system = "Abenext AI v1"
		done.append("licensing system")
	for field in ("summary", "highlights", "open_source_url"):
		if not (doc.get(field) or "").strip():
			doc.set(field, AI_SPEC[field])
			done.append(field)
	if make_available and doc.release_status != "Available":
		doc.release_status = "Available"
		done.append("available")
	if done:
		doc.save(ignore_permissions=True)

	for ai in frappe.get_all(
		"AI Plan", filters={"enabled": 1, "name": ["!=", "Trial"]}, fields=["name", "item", "monthly_line_limit"],
		order_by="monthly_line_limit asc",
	):
		plan_id = "ai-" + frappe.scrub(ai.name).replace("_", "-")
		if frappe.db.exists("Abenext Product Plan", {"ai_plan": ai.name}):
			continue
		used = frappe.get_all("AI License", filters={"plan": ai.name}, fields=list(AI_TOOLS))
		tools = {f: int(any(row.get(f) for row in used)) for f in AI_TOOLS}
		prices, seen = [], set()
		if ai.item:
			for sp in frappe.get_all(
				"Subscription Plan",
				filters={"item": ai.item, "price_determination": "Fixed Rate", "billing_interval_count": 1,
					"billing_interval": ["in", list(INTERVAL)]},
				fields=["name", "currency", "cost", "billing_interval"], order_by="creation asc",
			):  # fmt: skip
				key = (INTERVAL[sp.billing_interval], sp.currency)
				if sp.cost and sp.cost > 0 and key not in seen:
					seen.add(key)
					prices.append({"billing_period": key[0], "currency": sp.currency, "price": sp.cost, "subscription_plan": sp.name})
		frappe.get_doc(
			{
				"doctype": "Abenext Product Plan",
				"plan_id": plan_id,
				"plan_name": f"AI {ai.name}",
				"product": AI_PRODUCT,
				"enabled": 1,
				"show_in_catalogue": 1,
				"allow_trial": 1,
				"ai_plan": ai.name,
				"item": ai.item,
				"price": 0,
				"billing_period": "month",
				"prices": prices if ai.item else [],
				**tools,
			}
		).insert(ignore_permissions=True)
		note = f"plan {plan_id}: {len(prices)} existing price(s) linked" if prices else f"plan {plan_id} (add prices)"
		if not ai.item:
			note += ", no Item on the AI Plan"
		if not any(tools.values()):
			note += ", choose its tools"
		done.append(note)
	return done or ["unchanged"]


def _item_group():
	for name in ("Services", "Service"):
		if frappe.db.exists("Item Group", {"name": name, "is_group": 0}):
			return name
	return frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name", order_by="lft", limit=1)[0]


def prepare_products(available=None):
	licensing.ensure_products()
	make_available = {p.strip() for p in (available or "").split(",") if p.strip()}
	unknown = make_available - set(PRODUCTS) - {AI_PRODUCT}
	if unknown:
		frappe.throw(f"Unknown product: {', '.join(sorted(unknown))}")
	report = {AI_PRODUCT: prepare_ai(AI_PRODUCT in make_available)}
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
