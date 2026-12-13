# Copyright (c) 2026, Abenext. All rights reserved.

import frappe
from frappe import _
from frappe.model.document import Document

INTERVAL = {"month": "Month", "year": "Year"}
AI_TOOLS = ("tool_bank_rec", "tool_watchdog", "tool_collections", "tool_whatsapp", "tool_portal")


class AbenextProductPlan(Document):
	def validate(self):
		self.validate_ai_plan()
		seen = set()
		for row in self.prices:
			key = (row.billing_period, row.currency)
			if key in seen:
				frappe.throw(_("Row {0}: there is already a {1} price in {2}.").format(row.idx, *key))
			seen.add(key)
			if (row.price or 0) <= 0:
				frappe.throw(_("Row {0}: the price must be more than zero.").format(row.idx))
		if self.prices and not self.item:
			frappe.throw(_("Set the Item used on subscription invoices before adding portal prices."))

	def validate_ai_plan(self):
		"""Abenext AI plans give an AI Plan (v1); other products' plans never do."""
		ai = frappe.db.get_value("Abenext Product", self.product, "licensing_system") == "Abenext AI v1"
		if ai and not self.ai_plan:
			frappe.throw(_("Choose the AI Plan this Abenext AI plan gives."))
		if not ai and self.ai_plan:
			frappe.throw(_("Only Abenext AI plans have an AI Plan."))
		if ai and not self.item:
			self.item = frappe.db.get_value("AI Plan", self.ai_plan, "item")
		if not ai:
			for field in AI_TOOLS:
				self.set(field, 0)

	def on_update(self):
		self.sync_subscription_plans()

	def sync_subscription_plans(self):
		"""One ERPNext Subscription Plan per portal price, named <plan>-<period>-<currency>.

		A changed price applies to invoices created from now on, including renewals of existing subscriptions.
		"""
		for row in self.prices:
			name = f"{self.name}-{row.billing_period}-{row.currency}"
			if row.subscription_plan and frappe.db.exists("Subscription Plan", row.subscription_plan):
				name = row.subscription_plan  # a Subscription Plan set up before the portal keeps its name
			values = {
				"currency": row.currency,
				"item": self.item,
				"price_determination": "Fixed Rate",
				"cost": row.price,
				"billing_interval": INTERVAL[row.billing_period],
				"billing_interval_count": 1,
			}
			if frappe.db.exists("Subscription Plan", name):
				plan = frappe.get_doc("Subscription Plan", name)
				plan.update(values)
				plan.save(ignore_permissions=True)
			else:
				frappe.get_doc({"doctype": "Subscription Plan", "plan_name": name, **values}).insert(
					ignore_permissions=True
				)
			if row.subscription_plan != name:
				row.db_set("subscription_plan", name, update_modified=False)
