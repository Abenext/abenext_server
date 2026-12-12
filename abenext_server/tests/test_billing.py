# Copyright (c) 2026, Abenext. All rights reserved.
"""Billing keeps Valid Till in step with real payments (F4).

Uses real ERPNext documents: Sales Invoice, Payment Entry and credit notes (returns).
Needs a company on the test site (the setup wizard done).
"""

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from abenext_server import billing

SITE = "billing.example.com"
SUBSCRIPTION = "ABX-TEST-SUB-1"


def company():
	name = (
		frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.get_all("Company", pluck="name")[0]
	)
	return name


def customer():
	if not frappe.db.exists("Customer", "Abenext Billing Test"):
		frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "Abenext Billing Test",
				"customer_group": frappe.get_all("Customer Group", filters={"is_group": 0}, pluck="name")[0],
				"territory": frappe.get_all("Territory", filters={"is_group": 0}, pluck="name")[0],
			}
		).insert(ignore_permissions=True)
	return "Abenext Billing Test"


def item():
	if not frappe.db.exists("Item", "ABX-PLAN-TEST"):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "ABX-PLAN-TEST",
				"item_name": "Abenext plan (test)",
				"item_group": frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")[0],
				"stock_uom": "Nos",
				"is_stock_item": 0,
			}
		).insert(ignore_permissions=True)
	return "ABX-PLAN-TEST"


def invoice(days, submit=True, subscription=SUBSCRIPTION, amount=1000):
	si = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": company(),
			"customer": customer(),
			"posting_date": nowdate(),
			"set_posting_time": 1,
			"due_date": nowdate(),
			"subscription": subscription,
			"from_date": nowdate(),
			"to_date": add_days(nowdate(), days),
			"items": [{"item_code": item(), "qty": 1, "rate": amount}],
		}
	)
	si.flags.ignore_links = True
	si.insert(ignore_permissions=True)
	if submit:
		si.submit()
	return si


def pay(si):
	pe = get_payment_entry("Sales Invoice", si.name)
	pe.reference_no, pe.reference_date = "TEST-" + si.name, nowdate()
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


def credit_note(si, amount=None, against_original=True):
	"""A return. against_original=True makes it reduce the original invoice's outstanding amount,
	the case that used to look like a payment."""
	cn = make_return_doc("Sales Invoice", si.name)
	if cn.meta.has_field("update_outstanding_for_self"):
		cn.update_outstanding_for_self = 0 if against_original else 1
	if amount is not None:
		cn.items[0].rate = amount
	cn.flags.ignore_links = True
	cn.insert(ignore_permissions=True)
	cn.submit()
	return cn


def valid_till(lic):
	value = frappe.db.get_value("AI License", lic.name, "valid_till")
	return getdate(value) if value else None


class TestBillingFollowsPayments(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AI License", {"site_url": SITE})
		lic = frappe.get_doc(
			{
				"doctype": "AI License",
				"site_url": SITE,
				"status": "Active",
				"subscription": SUBSCRIPTION,
				"plan": "Starter",
			}
		)
		lic.flags.ignore_links = True
		self.lic = lic.insert(ignore_permissions=True)
		for name in frappe.get_all(
			"Sales Invoice", filters={"subscription": SUBSCRIPTION, "docstatus": 1}, pluck="name"
		):
			frappe.db.set_value("Sales Invoice", name, "subscription", None)

	def test_payment_extends_and_cancelling_it_takes_it_back(self):
		si = invoice(30)
		self.assertIsNone(valid_till(self.lic), "an unpaid invoice gives nothing")
		pe = pay(si)
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 30)))
		self.assertEqual(frappe.db.get_value("AI License", self.lic.name, "status"), "Active")
		pe.cancel()
		self.assertIsNone(valid_till(self.lic), "the cancelled payment no longer counts")
		self.assertEqual(frappe.db.get_value("AI License", self.lic.name, "status"), "Suspended")

	def test_full_credit_note_is_not_a_payment(self):
		si = invoice(30)
		credit_note(si, against_original=True)
		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"), 0)
		self.assertIsNone(valid_till(self.lic), "outstanding is zero, but nothing was paid")

	def test_credit_note_with_its_own_outstanding(self):
		si = invoice(30)
		credit_note(si, against_original=False)
		self.assertIsNone(valid_till(self.lic))

	def test_refund_after_payment_takes_the_period_back(self):
		older = invoice(30)
		pay(older)
		newer = invoice(60)
		pay(newer)
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 60)))
		credit_note(newer)
		self.assertEqual(
			valid_till(self.lic), getdate(add_days(nowdate(), 30)), "back to the older paid period"
		)

	def test_partial_credit_note_with_the_rest_paid_still_counts(self):
		si = invoice(30)
		credit_note(si, amount=200)
		pay(frappe.get_doc("Sales Invoice", si.name))
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 30)))

	def test_cancelled_invoice_drops_out(self):
		si = invoice(30)
		pe = pay(si)
		pe.cancel()
		si.reload()
		si.cancel()
		self.assertIsNone(valid_till(self.lic))

	def test_extended_until_is_kept(self):
		frappe.db.set_value("AI License", self.lic.name, "extended_until", add_days(nowdate(), 14))
		billing.refresh_license(self.lic.name)
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 14)))
		si = invoice(30)
		pay(si)
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 30)))

	def test_admin_pause_untouched_by_payments(self):
		frappe.db.set_value("AI License", self.lic.name, "on_hold", 1)
		pay(invoice(30))
		self.assertEqual(frappe.db.get_value("AI License", self.lic.name, "on_hold"), 1)

	def test_licence_without_subscription_keeps_its_manual_date(self):
		frappe.db.delete("AI License", {"site_url": "manual.example.com"})
		manual = frappe.get_doc(
			{
				"doctype": "AI License",
				"site_url": "manual.example.com",
				"status": "Active",
				"valid_till": add_days(nowdate(), 5),
			}
		).insert(ignore_permissions=True)
		billing.refresh_license(manual.name)
		self.assertEqual(valid_till(manual), getdate(add_days(nowdate(), 5)))

	def test_product_licence_failure_never_blocks_the_payment(self):
		from unittest.mock import patch

		si = invoice(30)
		with patch(
			"abenext_server.product_licensing.licensing.refresh_for_subscriptions",
			side_effect=RuntimeError("simulated licensing failure"),
		):
			pe = pay(si)
		self.assertEqual(frappe.db.get_value("Payment Entry", pe.name, "docstatus"), 1)
		self.assertEqual(valid_till(self.lic), getdate(add_days(nowdate(), 30)))
