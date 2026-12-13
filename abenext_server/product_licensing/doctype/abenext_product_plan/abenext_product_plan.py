# Copyright (c) 2026, Abenext. All rights reserved.

import frappe
from frappe import _
from frappe.model.document import Document

INTERVAL = {"month": "Month", "year": "Year"}


class AbenextProductPlan(Document):
	def validate(self):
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

	def on_update(self):
		self.sync_subscription_plans()
		before = self.get_doc_before_save()
		if before and self.product == "abenext_connect":

			def rights(doc):
				return (
					doc.enabled,
					doc.product,
					doc.get("connect_feature_ids"),
					sorted((r.meter, r.included or 0, r.unlimited or 0) for r in doc.usage),
				)

			if rights(before) != rights(self):
				from abenext_server.product_licensing import licensing

				for name in frappe.get_all(
					"Abenext Product Licence", filters={"plan": self.name}, pluck="name"
				):
					licensing.bump_epoch(name)

	def sync_subscription_plans(self):
		"""One ERPNext Subscription Plan per portal price, named <plan>-<period>-<currency>.

		A changed price applies to invoices created from now on, including renewals of existing subscriptions.
		"""
		for row in self.prices:
			name = f"{self.name}-{row.billing_period}-{row.currency}"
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
