# Copyright (c) 2026, Abenext. All rights reserved.
"""Abenext AI packages and Engage prices, as decided by the owner on 14 Dec 2026.

Abenext AI is sold per tool. One tool costs PKR 5,000 a month. The all-tools package is 5,000 per tool
less 10%. A year is twelve months less 10%. USD prices are the PKR price at the interbank rate plus 5%,
rounded up (whole dollars a month, the next $5 a year). Each package includes 5,000 AI lines a month per tool.

Engage has the same prices as Connect: every price on each Connect plan is copied to the Engage plan
with the same name (connect-standard → engage-standard).

    bench --site abenext.com execute abenext_server.product_licensing.packages.setup

Safe to run again. A package's prices are set only while it has none, so prices changed later in Desk are
kept. The older Abenext AI plans (AI Starter, Business, Pro) are hidden from the catalogue, not deleted:
existing licences keep their AI Plan. No product's release status is changed.
"""

import math

import frappe

from abenext_server.product_licensing.catalogue_setup import AI_PRODUCT, _item_group

USD_RATE = 276.65  # PKR per USD, interbank, 13 Dec 2026
USD_MARKUP = 1.05
PER_TOOL = 5000  # PKR a month
LINES_PER_TOOL = 5000
BUNDLE_DISCOUNT = 0.10
YEAR_DISCOUNT = 0.10

TOOLS = {
	"tool_bank_rec": "Bank Reconciliation",
	"tool_watchdog": "Audit Watchdog",
	"tool_collections": "Collections Agent",
}
PACKAGES = [
	# plan id, name, item, tools
	("ai-bank-reconciliation", "Bank Reconciliation", "ABX-AI-BANKREC", ["tool_bank_rec"]),
	("ai-audit-watchdog", "Audit Watchdog", "ABX-AI-WATCHDOG", ["tool_watchdog"]),
	("ai-collections-agent", "Collections Agent", "ABX-AI-COLLECTIONS", ["tool_collections"]),
	("ai-all-tools", "All Tools", "ABX-AI-ALL", list(TOOLS)),
]


def prices_for(tool_count):
	month = PER_TOOL * tool_count * (1 - BUNDLE_DISCOUNT if tool_count > 1 else 1)
	year = month * 12 * (1 - YEAR_DISCOUNT)
	usd_month = math.ceil(month / USD_RATE * USD_MARKUP)
	usd_year = math.ceil(year / USD_RATE * USD_MARKUP / 5) * 5
	return [
		{"currency": "PKR", "billing_period": "month", "price": round(month)},
		{"currency": "PKR", "billing_period": "year", "price": round(year)},
		{"currency": "USD", "billing_period": "month", "price": usd_month},
		{"currency": "USD", "billing_period": "year", "price": usd_year},
	]


def setup(commit=True):
	report = {"abenext_ai": setup_ai_packages(), "abenext_engage": copy_connect_prices()}
	if commit:
		frappe.db.commit()
	return report


def setup_ai_packages():
	if not frappe.db.exists("Abenext Product", AI_PRODUCT):
		frappe.throw("Run catalogue_setup.prepare_products first: the Abenext AI product doesn't exist yet.")
	for currency in ("PKR", "USD"):
		if not frappe.db.get_value("Currency", currency, "enabled"):
			frappe.db.set_value("Currency", currency, "enabled", 1)
	done = []
	for plan_id, name, item, tools in PACKAGES:
		what = []
		if not frappe.db.exists("Item", item):
			names = ", ".join(TOOLS[t] for t in tools)
			frappe.get_doc({
				"doctype": "Item", "item_code": item, "item_name": f"Abenext AI: {name}",
				"description": f"Abenext AI subscription for one ERPNext site: {names}. {LINES_PER_TOOL * len(tools):,} AI lines a month.",
				"item_group": _item_group(), "stock_uom": "Nos", "is_stock_item": 0, "is_sales_item": 1, "is_purchase_item": 0,
			}).insert(ignore_permissions=True)
			what.append("item")
		lines = LINES_PER_TOOL * len(tools)
		if not frappe.db.exists("AI Plan", name):
			frappe.get_doc({
				"doctype": "AI Plan", "plan_name": name, "monthly_line_limit": lines, "enabled": 1, "item": item,
				"description": f"{', '.join(TOOLS[t] for t in tools)}. {lines:,} AI lines a month.",
			}).insert(ignore_permissions=True)
			what.append("AI Plan")
		if frappe.db.exists("Abenext Product Plan", plan_id):
			plan = frappe.get_doc("Abenext Product Plan", plan_id)
		else:
			plan = frappe.get_doc({
				"doctype": "Abenext Product Plan", "plan_id": plan_id, "plan_name": name, "product": AI_PRODUCT,
				"enabled": 1, "show_in_catalogue": 1, "allow_trial": 1, "ai_plan": name, "item": item,
				"currency": "PKR", "billing_period": "month", "price": 0,
			})
			what.append("plan")
		for field in TOOLS:
			plan.set(field, 1 if field in tools else 0)
		if not plan.prices:
			for row in prices_for(len(tools)):
				plan.append("prices", row)
			plan.price = plan.prices[0].price
			what.append("prices " + ", ".join(f"{r.currency} {r.price:,.0f}/{r.billing_period}" for r in plan.prices))
		plan.save(ignore_permissions=True)
		done.append(f"{plan_id}: " + (", ".join(what) or "unchanged"))
	wanted = {p[0] for p in PACKAGES}
	for name in frappe.get_all("Abenext Product Plan", filters={"product": AI_PRODUCT, "show_in_catalogue": 1}, pluck="name"):
		if name not in wanted:
			frappe.db.set_value("Abenext Product Plan", name, "show_in_catalogue", 0)
			done.append(f"{name}: hidden from the catalogue")
	return done


def copy_connect_prices():
	done = []
	for name in frappe.get_all("Abenext Product Plan", filters={"product": "abenext_connect"}, pluck="name"):
		if name.endswith("-integration"):
			continue  # test licences for the application teams, not sold
		source = frappe.get_doc("Abenext Product Plan", name)
		target_id = name.replace("connect", "engage", 1)
		if not source.prices:
			done.append(f"{name} has no prices yet; nothing copied")
			continue
		if not frappe.db.exists("Abenext Product Plan", target_id):
			done.append(f"{target_id} doesn't exist; nothing copied")
			continue
		target = frappe.get_doc("Abenext Product Plan", target_id)
		want = sorted((r.currency, r.billing_period, float(r.price)) for r in source.prices)
		have = sorted((r.currency, r.billing_period, float(r.price)) for r in target.prices)
		if want == have:
			done.append(f"{target_id}: unchanged")
			continue
		existing = {(r.currency, r.billing_period): r for r in target.prices}
		target.set("prices", [])
		for r in source.prices:
			old = existing.get((r.currency, r.billing_period))
			target.append("prices", {"currency": r.currency, "billing_period": r.billing_period, "price": r.price,
				"subscription_plan": old.subscription_plan if old else None})
		target.price, target.currency, target.billing_period = source.price, source.currency, source.billing_period
		target.save(ignore_permissions=True)
		done.append(f"{target_id}: " + ", ".join(f"{r.currency} {r.price:,.2f}/{r.billing_period}" for r in target.prices))
	return done
