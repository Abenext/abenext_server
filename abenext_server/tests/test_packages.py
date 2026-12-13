# Copyright (c) 2026, Abenext. All rights reserved.

import frappe
from frappe.tests.utils import FrappeTestCase

from abenext_server.product_licensing import catalogue_setup, packages


class TestPackages(FrappeTestCase):
	def setUp(self):
		catalogue_setup.prepare_products()

	def tearDown(self):
		frappe.db.rollback()

	def prices(self, plan):
		return {(r.currency, r.billing_period): r.price for r in frappe.get_doc("Abenext Product Plan", plan).prices}

	def test_price_rule(self):
		single, bundle = packages.prices_for(1), packages.prices_for(3)
		self.assertEqual([r["price"] for r in single], [5000, 54000, 19, 205])
		self.assertEqual([r["price"] for r in bundle], [13500, 145800, 52, 555])

	def test_ai_packages(self):
		packages.setup(commit=False)
		for plan_id, name, item, tools in packages.PACKAGES:
			plan = frappe.get_doc("Abenext Product Plan", plan_id)
			self.assertEqual(plan.ai_plan, name)
			self.assertEqual(plan.item, item)
			self.assertTrue(plan.show_in_catalogue and plan.enabled)
			self.assertEqual({t for t in packages.TOOLS if plan.get(t)}, set(tools))
			self.assertEqual(frappe.db.get_value("AI Plan", name, "monthly_line_limit"), 5000 * len(tools))
			for row in plan.prices:
				self.assertTrue(frappe.db.exists("Subscription Plan", row.subscription_plan))
				self.assertEqual(frappe.db.get_value("Subscription Plan", row.subscription_plan, "cost"), row.price)
		self.assertEqual(self.prices("ai-all-tools")[("PKR", "year")], 145800)
		for old in ("ai-starter", "ai-business", "ai-pro"):
			if frappe.db.exists("Abenext Product Plan", old):
				self.assertFalse(frappe.db.get_value("Abenext Product Plan", old, "show_in_catalogue"))

	def test_prices_changed_in_desk_are_kept(self):
		packages.setup(commit=False)
		plan = frappe.get_doc("Abenext Product Plan", "ai-audit-watchdog")
		plan.prices[0].price = 4500
		plan.save()
		packages.setup(commit=False)
		self.assertEqual(self.prices("ai-audit-watchdog")[("PKR", "month")], 4500)

	def test_engage_gets_connect_prices(self):
		connect = frappe.get_doc("Abenext Product Plan", "connect-standard")
		if not connect.item:
			connect.item = "ABX-CONNECT"
		connect.set("prices", [])
		connect.append("prices", {"currency": "PKR", "billing_period": "month", "price": 7000})
		connect.append("prices", {"currency": "USD", "billing_period": "year", "price": 300})
		connect.save()
		packages.setup(commit=False)
		self.assertEqual(self.prices("engage-standard"), {("PKR", "month"): 7000, ("USD", "year"): 300})
		self.assertEqual(packages.copy_connect_prices(), ["engage-standard: unchanged"])
