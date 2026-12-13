# Copyright (c) 2026, Abenext. All rights reserved.
"""Abenext AI through the customer portal: v1 AI Licenses created by the shared catalogue and checkout,
configured Subscription Plans reused, secrets shown only to their own customer, policy acceptance recorded."""

import frappe
from frappe.utils import getdate, nowdate

from abenext_server.customer_portal import ai_adapter, portal
from abenext_server.product_licensing import catalogue_setup
from abenext_server.tests.test_customer_portal import PortalCase

AI_ITEM = "ABX-AI-TEST-SUB"
AI_PLAN = "Portal Test Business"


def remove_ai_licences(customer):
	if customer:
		frappe.db.delete("AI License", {"customer": customer})


class AIPortalCase(PortalCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Item", AI_ITEM):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": AI_ITEM,
					"item_name": "Abenext AI test subscription",
					"item_group": frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")[0],
					"stock_uom": "Nos",
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)
		if frappe.db.exists("AI Plan", AI_PLAN):
			frappe.db.set_value("AI Plan", AI_PLAN, "enabled", 1)
		else:
			frappe.get_doc(
				{"doctype": "AI Plan", "plan_name": AI_PLAN, "monthly_line_limit": 5000, "enabled": 1, "item": AI_ITEM}
			).insert(ignore_permissions=True)
		# A Subscription Plan staff set up before the portal existed: its price must be the one used.
		if not frappe.db.exists("Subscription Plan", "AI-TEST-LEGACY-MONTHLY"):
			frappe.get_doc(
				{
					"doctype": "Subscription Plan",
					"plan_name": "AI-TEST-LEGACY-MONTHLY",
					"item": AI_ITEM,
					"currency": "PKR",
					"price_determination": "Fixed Rate",
					"cost": 12000,
					"billing_interval": "Month",
					"billing_interval_count": 1,
				}
			).insert(ignore_permissions=True)
		for name in frappe.get_all("Abenext Product Plan", filters={"ai_plan": AI_PLAN}, pluck="name"):
			frappe.delete_doc("Abenext Product Plan", name, force=True, ignore_permissions=True)
		frappe.db.delete("AI License", {"site_url": ["like", "%.ai-test.example"]})
		cls.report = catalogue_setup.prepare_ai(make_available=True)
		cls.plan = frappe.db.get_value("Abenext Product Plan", {"ai_plan": AI_PLAN})
		p = frappe.get_doc("Abenext Product Plan", cls.plan)
		p.tool_bank_rec = p.tool_watchdog = 1
		p.save(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		# Keep the catalogue clean: the test plan must not show on the pricing page afterwards.
		for name in frappe.get_all("Abenext Product Plan", filters={"ai_plan": AI_PLAN}, pluck="name"):
			frappe.delete_doc("Abenext Product Plan", name, force=True, ignore_permissions=True)
		frappe.db.set_value("AI Plan", AI_PLAN, "enabled", 0)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		# AI licences go first: cancelling old payments in the shared clean-up would otherwise email them.
		frappe.set_user("Administrator")
		for u in ("portal-a@example.com", "portal-b@example.com"):
			remove_ai_licences(portal.customer_for_user(u))
		frappe.db.delete("AI License", {"site_url": ["like", "%.ai-test.example"]})
		super().setUp()
		# Licence status emails need an outgoing email account; record them instead of sending.
		from unittest.mock import patch

		self.sent = []
		patcher = patch("abenext_server.billing._send", lambda lic, subject, message: self.sent.append(subject))
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.db.delete("Abenext Policy Acceptance", {"user": ["in", [self.a, self.b]]})


class TestAICatalogue(AIPortalCase):
	def test_ai_product_and_plans_come_from_the_existing_ai_setup(self):
		product = frappe.get_doc("Abenext Product", "abenext_ai")
		self.assertEqual(product.licensing_system, "Abenext AI v1")
		self.assertTrue(product.open_source_url.startswith("https://github.com/Abenext/abenext_ai"))
		plan = frappe.get_doc("Abenext Product Plan", self.plan)
		self.assertEqual(plan.item, AI_ITEM, "the AI Plan's own Item")
		self.assertEqual(
			[(r.billing_period, r.currency, r.price, r.subscription_plan) for r in plan.prices],
			[("month", "PKR", 12000, "AI-TEST-LEGACY-MONTHLY")],
			"the configured Subscription Plan and its price are reused, not duplicated",
		)
		self.assertFalse(frappe.db.exists("Subscription Plan", f"{self.plan}-month-PKR"))
		self.assertFalse(frappe.db.exists("Abenext Product Plan", {"ai_plan": "Trial"}), "the portal trial replaces Trial")
		self.assertEqual(catalogue_setup.prepare_ai(), ["unchanged"], "safe to run again")

	def test_catalogue_shows_ai_with_its_free_option_and_plan_facts(self):
		row = next(p for p in portal.catalogue_for("PKR") if p["product"] == "abenext_ai")
		self.assertTrue(row["ai"])
		self.assertEqual(row["open_source_url"], "https://github.com/Abenext/abenext_ai")
		plan = next(p for p in row["plans"] if p["plan"] == self.plan)
		self.assertEqual((plan["ai_lines"], plan["prices"]["month"]), (5000, 12000))
		self.assertEqual(plan["ai_tools"], ["Bank Reconciliation", "Audit Watchdog"])

	def test_ai_plans_need_an_ai_plan_and_others_cant_have_one(self):
		bad = frappe.get_doc("Abenext Product Plan", self.plan)
		bad.ai_plan = None
		with self.assertRaises(frappe.ValidationError):
			bad.save(ignore_permissions=True)
		other = frappe.get_doc("Abenext Product Plan", "studio-portal-test")
		other.ai_plan = AI_PLAN
		with self.assertRaises(frappe.ValidationError):
			other.save(ignore_permissions=True)


class TestAIPortalFlows(AIPortalCase):
	def test_trial_creates_an_active_ai_license_for_the_trial_period(self):
		self.account(self.a)
		out = self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="trial.ai-test.example")
		lic = frappe.get_doc("AI License", out["licence"])
		self.assertEqual((lic.status, lic.plan, lic.site_url), ("Active", AI_PLAN, "trial.ai-test.example"))
		self.assertEqual(getdate(lic.valid_till), getdate(frappe.utils.add_days(nowdate(), 14)))
		self.assertEqual((lic.tool_bank_rec, lic.tool_watchdog, lic.tool_collections), (1, 1, 0))
		self.assertEqual(lic.monthly_line_limit, 5000)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="again.ai-test.example")
		rows = self.as_user(self.a, portal.portal_context)["ai_licences"]
		self.assertEqual([r["state_label"] for r in rows], ["Trial"])
		self.assertNotIn("signing_secret", str(rows), "the portal list never carries the secret")

	def test_subscription_gives_no_ai_until_paid_then_follows_payments(self):
		self.account(self.a)
		out = self.as_user(
			self.a, portal.subscribe, plan=self.plan, billing_period="month", site_domain="paid.ai-test.example"
		)
		self.assertTrue(out["ai"])
		inv = frappe.get_doc("Sales Invoice", out["invoice"])
		self.assertEqual((inv.grand_total, inv.items[0].item_code), (12000, AI_ITEM))
		lic = frappe.get_doc("AI License", out["licence"])
		self.assertEqual((lic.status, lic.valid_till), ("Suspended", None), "no AI before the first payment")
		self.assertEqual(lic.subscription, out["subscription"])
		self.assertEqual(
			self.as_user(self.a, portal.portal_context)["ai_licences"][0]["state_label"], "Waiting for payment"
		)
		_notice, pe = self.pay(inv.name, self.a)
		lic.reload()
		self.assertEqual(lic.status, "Active")
		self.assertEqual(getdate(lic.valid_till), getdate(inv.to_date))
		self.assertIn("Abenext AI: subscription active again", self.sent, "the existing billing email is used")
		pe.cancel()
		lic.reload()
		self.assertEqual(lic.status, "Suspended", "a cancelled payment takes the period back (existing billing rule)")

	def test_trial_then_subscription_keeps_the_same_licence(self):
		self.account(self.a)
		trial = self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="keep.ai-test.example")
		out = self.as_user(self.a, portal.subscribe, plan=self.plan, billing_period="month")
		self.assertEqual(out["licence"], trial["licence"])
		lic = frappe.get_doc("AI License", out["licence"])
		self.assertEqual((lic.status, lic.subscription), ("Active", out["subscription"]), "trial days still count")

	def test_secret_only_for_its_own_customer_and_every_reveal_is_recorded(self):
		self.account(self.a)
		self.account(self.b)
		lic = self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="secret.ai-test.example")["licence"]
		shown = self.as_user(self.a, ai_adapter.reveal_secret, licence=lic)
		self.assertEqual(shown["signing_secret"], frappe.get_doc("AI License", lic).get_password("signing_secret"))
		with self.assertRaises(portal.PortalError):
			self.as_user(self.b, ai_adapter.reveal_secret, licence=lic)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.b, ai_adapter.rotate_secret, licence=lic)
		new = self.as_user(self.a, ai_adapter.rotate_secret, licence=lic)["signing_secret"]
		self.assertNotEqual(new, shown["signing_secret"])
		notes = frappe.get_all(
			"Comment", filters={"reference_doctype": "AI License", "reference_name": lic, "comment_type": "Info"}, pluck="content"
		)
		self.assertTrue(any("shown in the customer portal" in n for n in notes))
		self.assertTrue(any("replaced in the customer portal" in n for n in notes))
		frappe.db.set_value("AI License", lic, "on_hold", 1)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, ai_adapter.reveal_secret, licence=lic)

	def test_site_already_licensed_is_refused(self):
		self.account(self.a)
		self.account(self.b)
		self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="taken.ai-test.example")
		with self.assertRaises(portal.PortalError):
			self.as_user(self.b, portal.start_trial, plan=self.plan, site_domain="taken.ai-test.example")


class TestPolicyAcceptance(AIPortalCase):
	def setUp(self):
		super().setUp()
		s = frappe.get_doc("Abenext Portal Settings")
		self._saved = [p.as_dict() for p in s.policies]
		s.set("policies", [
			{"policy": "terms", "title": "Terms and Conditions", "url": "/legal/terms", "version": "2026-12-draft", "accept_at": "Registration and checkout"},
			{"policy": "licensing", "title": "Software Licensing Terms", "url": "/legal/licensing", "version": "1", "accept_at": "Checkout"},
			{"policy": "cookies", "title": "Cookie Policy", "url": "/legal/cookies", "version": "1", "accept_at": "Not required"},
		])  # fmt: skip
		s.save(ignore_permissions=True)

	def tearDown(self):
		s = frappe.get_doc("Abenext Portal Settings")
		s.set("policies", [{k: p[k] for k in ("policy", "title", "url", "version", "accept_at")} for p in self._saved])
		s.save(ignore_permissions=True)
		super().tearDown()

	def test_registration_and_checkout_record_the_accepted_versions(self):
		with self.assertRaises(portal.PortalError):
			self.account(self.a)
		self.as_user(self.a, portal.register_account, company_name="Policy Co", country="Pakistan", accept_terms=1)
		rows = frappe.get_all("Abenext Policy Acceptance", filters={"user": self.a}, fields=["policy", "version", "context"])
		self.assertEqual(rows, [{"policy": "terms", "version": "2026-12-draft", "context": "Registration"}])
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="pol.ai-test.example")
		lic = self.as_user(self.a, portal.start_trial, plan=self.plan, site_domain="pol.ai-test.example", accept_terms=1)
		rows = frappe.get_all(
			"Abenext Policy Acceptance",
			filters={"user": self.a, "context": "Trial"},
			fields=["policy", "reference_doctype", "reference_name"],
			order_by="policy asc",
		)
		self.assertEqual([r.policy for r in rows], ["licensing", "terms"])
		self.assertTrue(all((r.reference_doctype, r.reference_name) == ("AI License", lic["licence"]) for r in rows))
		self.assertEqual([p["policy"] for p in portal.terms_links()["checkout"]], ["terms", "licensing"])
