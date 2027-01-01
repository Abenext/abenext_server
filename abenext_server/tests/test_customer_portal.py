# Copyright (c) 2026, Abenext. All rights reserved.
"""Customer portal: accounts, trials, subscriptions, bank-transfer payments, activation codes and renewals.

Real ERPNext Subscriptions, Sales Invoices and Payment Entries; portal calls run as website users.
"""

import re

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from abenext_server.customer_portal import portal
from abenext_server.product_licensing import licensing

PLAN = "studio-portal-test"
PRODUCT = "abenext_studio"


def website_user(email):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Portal",
				"last_name": "Tester",
				"user_type": "Website User",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
	return email


def remove_customer_of(email):
	customer = portal.customer_for_user(email)
	if not customer:
		return
	for lic in frappe.get_all("Abenext Product Licence", filters={"customer": customer}, pluck="name"):
		frappe.db.delete("Abenext Activation Code", {"licence": lic})
		frappe.db.delete("Abenext Product Licence", lic)
	frappe.db.delete("Abenext Payment Notice", {"customer": customer})
	for pe in frappe.get_all("Payment Entry", filters={"party": customer, "docstatus": 1}, pluck="name"):
		frappe.get_doc("Payment Entry", pe).cancel()
	for si in frappe.get_all("Sales Invoice", filters={"customer": customer, "docstatus": 1}, pluck="name"):
		frappe.get_doc("Sales Invoice", si).cancel()
	for sub in frappe.get_all("Subscription", filters={"party": customer}, pluck="name"):
		frappe.db.set_value("Subscription", sub, "party", None)
	for c in frappe.get_all(
		"Dynamic Link",
		filters={"link_doctype": "Customer", "link_name": customer, "parenttype": "Contact"},
		pluck="parent",
	):
		frappe.db.set_value("Contact", c, "user", None)


class PortalCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		licensing.ensure_products()
		company = frappe.get_all("Company", pluck="name", limit=1)[0]
		if not frappe.db.exists("Item", "ABX-STUDIO-SUB"):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": "ABX-STUDIO-SUB",
					"item_name": "Abenext Studio subscription",
					"item_group": frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")[0],
					"stock_uom": "Nos",
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists(
			"Currency Exchange", {"from_currency": "USD", "to_currency": "PKR", "date": nowdate()}
		):
			frappe.get_doc(
				{
					"doctype": "Currency Exchange",
					"from_currency": "USD",
					"to_currency": "PKR",
					"exchange_rate": 280,
					"date": nowdate(),
					"for_buying": 1,
					"for_selling": 1,
				}
			).insert(ignore_permissions=True)
		plan = (
			frappe.get_doc("Abenext Product Plan", PLAN)
			if frappe.db.exists("Abenext Product Plan", PLAN)
			else frappe.new_doc("Abenext Product Plan")
		)
		plan.update(
			{
				"plan_id": PLAN,
				"plan_name": "Studio Business",
				"product": PRODUCT,
				"enabled": 1,
				"show_in_catalogue": 1,
				"allow_trial": 1,
				"item": "ABX-STUDIO-SUB",
				"price": 9000,
				"currency": "PKR",
				"billing_period": "month",
			}
		)
		plan.set("prices", [])
		for period, currency, price in (("month", "PKR", 9000), ("year", "PKR", 90000), ("month", "USD", 35)):
			plan.append("prices", {"billing_period": period, "currency": currency, "price": price})
		plan.save(ignore_permissions=True)
		usd = frappe.db.get_value(
			"Account", {"company": company, "account_type": "Receivable", "account_currency": "USD"}
		)
		if not usd:
			parent = frappe.db.get_value(
				"Account", {"company": company, "account_type": "Receivable"}, "parent_account"
			)
			usd = (
				frappe.get_doc(
					{
						"doctype": "Account",
						"account_name": "Debtors USD",
						"company": company,
						"parent_account": parent,
						"account_type": "Receivable",
						"account_currency": "USD",
					}
				)
				.insert(ignore_permissions=True)
				.name
			)
		for prod in ("abenext_studio", "abenext_engage"):
			frappe.db.set_value("Abenext Product", prod, "release_status", "Available")
		frappe.db.set_value("Abenext Product", "abenext_crm", "release_status", "Coming soon")
		s = frappe.get_doc("Abenext Portal Settings")
		s.update(
			{
				"receivable_account_usd": usd,
				"company": company,
				"trial_days": 14,
				"days_until_due": 7,
				"max_codes_per_day": 3,
				"staff_email": "billing@example.com",
				"terms_url": "",
			}
		)
		s.save(ignore_permissions=True)
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.a = website_user("portal-a@example.com")
		self.b = website_user("portal-b@example.com")
		for u in (self.a, self.b):
			remove_customer_of(u)
		frappe.db.delete("Abenext Product Licence", {"site_domain": ["like", "%.portal-test.example"]})

	def tearDown(self):
		frappe.set_user("Administrator")

	def as_user(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def account(self, user, country="Pakistan"):
		return self.as_user(
			user,
			portal.register_account,
			company_name=f"Test Co {user.split('@')[0]}",
			country=country,
			phone="+92 300 0000000",
		)

	def pay(self, invoice, user):
		notice = self.as_user(
			user,
			portal.submit_payment_notice,
			invoice=invoice,
			reference_no="TRX-" + invoice,
			paid_on=nowdate(),
			amount=frappe.db.get_value("Sales Invoice", invoice, "outstanding_amount"),
		)["notice"]
		pe = frappe.get_doc("Payment Entry", portal.create_payment_entry(notice))
		pe.submit()
		return notice, pe


class TestAccounts(PortalCase):
	def test_register_creates_customer_and_contact_with_currency(self):
		pk = self.account(self.a)
		self.assertEqual(pk["currency"], "PKR")
		self.assertEqual(portal.customer_for_user(self.a), pk["customer"])
		intl = self.account(self.b, country="United Arab Emirates")
		self.assertEqual(intl["currency"], "USD")
		with self.assertRaises(portal.PortalError):
			self.account(self.a)

	def test_guest_gets_nothing(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			portal.register_account("X Co", "Pakistan")
		self.assertEqual(portal.portal_context(), {"customer": None})

	def test_portal_shows_only_own_records(self):
		self.account(self.a)
		self.account(self.b)
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="a.portal-test.example")[
			"licence"
		]
		ctx_b = self.as_user(self.b, portal.portal_context)
		self.assertEqual(ctx_b["licences"], [])
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.b, portal.get_activation_code, licence=lic)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.b, portal.cancel_at_period_end, licence=lic)

	def test_customer_sees_prices_only_in_own_currency(self):
		self.account(self.b, country="United Arab Emirates")
		ctx = self.as_user(self.b, portal.portal_context)
		plan = next(p for prod in ctx["catalogue"] for p in prod["plans"] if p["plan"] == PLAN)
		self.assertEqual(plan["prices"], {"month": 35.0})


class TestTrial(PortalCase):
	def test_trial_once_per_product_and_gives_a_bound_code(self):
		self.account(self.a)
		lic = self.as_user(
			self.a, portal.start_trial, plan=PLAN, site_domain="https://ERP.portal-test.example/app"
		)["licence"]
		doc = frappe.get_doc("Abenext Product Licence", lic)
		self.assertEqual(doc.site_domain, "erp.portal-test.example")
		self.assertEqual(licensing.compute_state(doc)[0], "active")
		row = self.as_user(self.a, portal.portal_context)["licences"][0]
		self.assertEqual(row["state_label"], "Trial")
		code = self.as_user(self.a, portal.get_activation_code, licence=lic)
		self.assertTrue(code["code"].startswith("ABX-STUD-"))
		self.assertEqual(
			frappe.db.get_value("Abenext Activation Code", {"licence": lic}, "bound_site"),
			"erp.portal-test.example",
		)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="other.portal-test.example")

	def test_bad_domain_and_taken_site_are_refused(self):
		self.account(self.a)
		self.account(self.b)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="not a domain")
		self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="shared.portal-test.example")
		with self.assertRaises(portal.PortalError):
			self.as_user(self.b, portal.start_trial, plan=PLAN, site_domain="shared.portal-test.example")

	def test_code_limit_per_day(self):
		self.account(self.a)
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="limit.portal-test.example")[
			"licence"
		]
		for _i in range(3):
			self.as_user(self.a, portal.get_activation_code, licence=lic)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.get_activation_code, licence=lic)


class TestSubscriptions(PortalCase):
	def test_subscribe_pay_by_bank_transfer_then_activate(self):
		self.account(self.a)
		out = self.as_user(
			self.a,
			portal.subscribe,
			plan=PLAN,
			billing_period="month",
			site_domain="paid.portal-test.example",
		)
		inv = frappe.get_doc("Sales Invoice", out["invoice"])
		self.assertEqual((inv.docstatus, inv.currency, inv.grand_total), (1, "PKR", 9000))
		lic = frappe.get_doc("Abenext Product Licence", out["licence"])
		self.assertEqual(licensing.compute_state(lic)[0], "read_only", "nothing is granted before payment")
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.get_activation_code, licence=lic.name)

		notice, pe = self.pay(inv.name, self.a)
		self.assertEqual(frappe.db.get_value("Abenext Payment Notice", notice, "status"), "Confirmed")
		lic.reload()
		self.assertEqual(getdate(lic.paid_through), getdate(inv.to_date))
		self.assertEqual(licensing.compute_state(lic)[0], "active")
		self.assertTrue(self.as_user(self.a, portal.get_activation_code, licence=lic.name)["code"])

		pe.cancel()
		lic.reload()
		self.assertEqual(
			licensing.compute_state(lic)[0], "read_only", "a cancelled payment takes the period back"
		)
		self.assertEqual(frappe.db.get_value("Abenext Payment Notice", notice, "status"), "Submitted")

	def test_usd_customer_is_invoiced_in_usd(self):
		self.account(self.b, country="United Arab Emirates")
		out = self.as_user(
			self.b, portal.subscribe, plan=PLAN, billing_period="month", site_domain="usd.portal-test.example"
		)
		self.assertEqual(
			frappe.db.get_value("Sales Invoice", out["invoice"], ["currency", "grand_total"]), ("USD", 35)
		)
		with self.assertRaises(portal.PortalError):
			self.as_user(
				self.b,
				portal.subscribe,
				plan=PLAN,
				billing_period="year",
				site_domain="usd2.portal-test.example",
			)

	def test_usd_without_receivable_account_is_a_clear_message(self):
		self.account(self.b, country="United Arab Emirates")
		saved = frappe.db.get_single_value("Abenext Portal Settings", "receivable_account_usd")
		frappe.db.set_single_value("Abenext Portal Settings", "receivable_account_usd", None)
		frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")
		try:
			with self.assertRaises(portal.PortalError):
				self.as_user(
					self.b,
					portal.subscribe,
					plan=PLAN,
					billing_period="month",
					site_domain="nousd.portal-test.example",
				)
		finally:
			frappe.db.set_single_value("Abenext Portal Settings", "receivable_account_usd", saved)
			frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")

	def test_trial_licence_is_reused_and_second_subscription_refused(self):
		self.account(self.a)
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="trial.portal-test.example")[
			"licence"
		]
		out = self.as_user(self.a, portal.subscribe, plan=PLAN, billing_period="year")
		self.assertEqual(out["licence"], lic)
		self.assertEqual(frappe.db.get_value("Sales Invoice", out["invoice"], "grand_total"), 90000)
		self.assertEqual(
			licensing.compute_state(frappe.get_doc("Abenext Product Licence", lic))[0],
			"active",
			"trial still runs",
		)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.subscribe, plan=PLAN, billing_period="month")

	def test_renewal_invoice_extends_after_payment(self):
		self.account(self.a)
		out = self.as_user(
			self.a,
			portal.subscribe,
			plan=PLAN,
			billing_period="month",
			site_domain="renew.portal-test.example",
		)
		self.pay(out["invoice"], self.a)
		sub = frappe.get_doc("Subscription", out["subscription"])
		next_start = sub.current_invoice_start
		self.assertGreater(getdate(next_start), getdate(nowdate()))
		sub.process(posting_date=next_start)  # what the nightly job does on the renewal date
		renewal = frappe.get_all(
			"Sales Invoice",
			filters={"subscription": sub.name, "docstatus": 1},
			pluck="name",
			order_by="posting_date desc",
		)[0]
		self.assertNotEqual(renewal, out["invoice"])
		first_through = getdate(
			frappe.db.get_value("Abenext Product Licence", out["licence"], "paid_through")
		)
		self.pay(renewal, self.a)
		self.assertEqual(
			getdate(frappe.db.get_value("Abenext Product Licence", out["licence"], "paid_through")),
			getdate(frappe.db.get_value("Sales Invoice", renewal, "to_date")),
		)
		self.assertGreater(getdate(frappe.db.get_value("Sales Invoice", renewal, "to_date")), first_through)

	def test_rejected_notice_can_be_sent_again(self):
		self.account(self.a)
		out = self.as_user(
			self.a,
			portal.subscribe,
			plan=PLAN,
			billing_period="month",
			site_domain="reject.portal-test.example",
		)
		args = {"invoice": out["invoice"], "reference_no": "TRX-1", "paid_on": nowdate(), "amount": 9000}
		n1 = self.as_user(self.a, portal.submit_payment_notice, **args)["notice"]
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.submit_payment_notice, **args)
		portal.reject_payment_notice(n1, "No matching transfer found.")
		self.assertEqual(frappe.db.get_value("Abenext Payment Notice", n1, "status"), "Rejected")
		self.assertTrue(self.as_user(self.a, portal.submit_payment_notice, **args)["notice"])

	def test_customer_cannot_confirm_payments_or_future_dates(self):
		self.account(self.a)
		out = self.as_user(
			self.a,
			portal.subscribe,
			plan=PLAN,
			billing_period="month",
			site_domain="staff.portal-test.example",
		)
		n = self.as_user(
			self.a,
			portal.submit_payment_notice,
			invoice=out["invoice"],
			reference_no="T",
			paid_on=nowdate(),
			amount=1,
		)["notice"]
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.a, portal.create_payment_entry, n)
		with self.assertRaises(portal.PortalError):
			portal.reject_payment_notice(n, "x")
			self.as_user(
				self.a,
				portal.submit_payment_notice,
				invoice=out["invoice"],
				reference_no="T",
				paid_on=add_days(nowdate(), 3),
				amount=1,
			)

	def test_cancel_at_period_end(self):
		self.account(self.a)
		out = self.as_user(
			self.a,
			portal.subscribe,
			plan=PLAN,
			billing_period="month",
			site_domain="cancel.portal-test.example",
		)
		self.as_user(self.a, portal.cancel_at_period_end, licence=out["licence"])
		self.assertEqual(frappe.db.get_value("Subscription", out["subscription"], "cancel_at_period_end"), 1)


class TestAbuseAndDuplicates(PortalCase):
	def test_no_second_trial_on_the_same_site_from_another_account(self):
		self.account(self.a)
		self.account(self.b)
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="again.portal-test.example")[
			"licence"
		]
		frappe.db.set_value("Abenext Product Licence", lic, "status", "Revoked")
		with self.assertRaises(portal.PortalError):
			self.as_user(self.b, portal.start_trial, plan=PLAN, site_domain="again.portal-test.example")

	def test_one_unpaid_invoice_at_a_time(self):
		self.account(self.a)
		self.as_user(
			self.a, portal.subscribe, plan=PLAN, billing_period="month", site_domain="one.portal-test.example"
		)
		with self.assertRaises(portal.PortalError):
			self.as_user(
				self.a,
				portal.subscribe,
				plan="engage-portal-test",
				billing_period="month",
				site_domain="two.portal-test.example",
			)

	def test_no_payment_entry_for_a_paid_invoice(self):
		self.account(self.a)
		out = self.as_user(
			self.a, portal.subscribe, plan=PLAN, billing_period="month", site_domain="dup.portal-test.example"
		)
		args = {"invoice": out["invoice"], "reference_no": "TRX-DUP", "paid_on": nowdate(), "amount": 9000}
		first = self.as_user(self.a, portal.submit_payment_notice, **args)["notice"]
		portal.reject_payment_notice(first, "Testing")
		second = self.as_user(self.a, portal.submit_payment_notice, **args)["notice"]
		frappe.get_doc("Payment Entry", portal.create_payment_entry(second)).submit()
		frappe.db.set_value("Abenext Payment Notice", first, "status", "Submitted")  # a stale duplicate
		with self.assertRaises(frappe.ValidationError):
			portal.create_payment_entry(first)
		with self.assertRaises(portal.PortalError):
			self.as_user(self.a, portal.submit_payment_notice, **args)

	def test_site_move_limited_after_activation(self):
		self.account(self.a)
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="first.portal-test.example")[
			"licence"
		]
		frappe.db.set_value(
			"Abenext Product Licence",
			lic,
			{
				"installation_id": "11111111-1111-4111-8111-111111111111",
				"activated_on": frappe.utils.now_datetime(),
			},
		)
		self.assertTrue(
			self.as_user(self.a, portal.get_activation_code, licence=lic)["code"], "same site is fine"
		)
		with self.assertRaises(portal.PortalError):
			self.as_user(
				self.a, portal.get_activation_code, licence=lic, site_domain="second.portal-test.example"
			)
		frappe.db.set_value("Abenext Product Licence", lic, "activated_on", add_days(nowdate(), -31))
		self.assertTrue(
			self.as_user(
				self.a, portal.get_activation_code, licence=lic, site_domain="second.portal-test.example"
			)["code"]
		)

	def test_invoice_pdf_only_for_its_customer(self):
		self.account(self.a)
		self.account(self.b)
		out = self.as_user(
			self.a, portal.subscribe, plan=PLAN, billing_period="month", site_domain="pdf.portal-test.example"
		)
		self.as_user(self.a, portal.invoice_pdf, out["invoice"])
		self.assertTrue(frappe.local.response.filecontent.startswith(b"%PDF"))
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.b, portal.invoice_pdf, out["invoice"])

	def test_invoice_pdf_money(self):
		from abenext_server.customer_portal.invoice_pdf import money

		self.assertEqual(
			[
				money(25000, "PKR"),
				money(0.5, "PKR"),
				money(-500, "PKR"),
				money(33.33, "USD"),
				money(35, "USD"),
			],
			["PKR 25,000", "PKR 0.50", "-PKR 500", "USD 33.33", "USD 35.00"],
		)

	def test_invoice_pdf_shows_what_a_customer_needs(self):
		from abenext_server.customer_portal import invoice_pdf as design

		def page_of(invoice):
			body = design.html(invoice).split("</head>")[1]
			return re.sub(r'base64,[^"]+', "", body)  # without the embedded logo

		self.account(self.a)
		frappe.db.set_single_value(
			"Abenext Portal Settings", "bank_instructions_pkr", "Bank: <b>Example</b> & Sons"
		)
		name = self.as_user(self.a, portal.subscribe, plan=PLAN, billing_period="month")["invoice"]
		frappe.set_user("Administrator")
		page = page_of(name)
		for wanted in (
			name,
			"Unpaid",
			"Studio Business · Monthly",
			"PKR 9,000",
			"Billing period",
			"Pay by bank transfer",
		):
			self.assertIn(wanted, page)
		self.assertIn("Bank: &lt;b&gt;Example&lt;/b&gt; &amp; Sons", page)  # shown as typed, never as HTML
		for internal in ("Cost Center", "UOM", "Distributed", "Delivery Note"):
			self.assertNotIn(internal, page)

		frappe.db.set_value("Sales Invoice", name, "due_date", add_days(nowdate(), -1))
		self.assertIn("Overdue", page_of(name))
		frappe.db.set_value("Sales Invoice", name, "outstanding_amount", 0)
		page = page_of(name)
		self.assertIn("This invoice is settled", page)
		self.assertNotIn("Pay by bank transfer", page)


class TestStaffGuard(PortalCase):
	def test_staff_user_cannot_register_as_customer(self):
		with self.assertRaises(portal.PortalError):
			portal.register_account(company_name="Staff Co", country="Pakistan")  # runs as Administrator


class TestCheckoutW1(PortalCase):
	def test_billing_details_saved(self):
		out = self.as_user(
			self.a,
			portal.register_account,
			company_name="Billing Co",
			country="Pakistan",
			address_line="Office 4, Example Plaza",
			city="Lahore",
			tax_id="1234567-8",
			billing_email="accounts@example.com",
		)
		self.assertEqual(frappe.db.get_value("Customer", out["customer"], "tax_id"), "1234567-8")
		addr = frappe.get_all(
			"Dynamic Link",
			filters={"link_doctype": "Customer", "link_name": out["customer"], "parenttype": "Address"},
			pluck="parent",
		)
		self.assertEqual(
			frappe.db.get_value("Address", addr[0], ["city", "email_id"]), ("Lahore", "accounts@example.com")
		)

	def test_coming_soon_product_cannot_be_bought(self):
		self.account(self.a)
		frappe.db.set_value("Abenext Product", "abenext_studio", "release_status", "Coming soon")
		try:
			with self.assertRaises(portal.PortalError):
				self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="soon.portal-test.example")
			cat = portal.public_catalogue()
			studio = next(p for p in cat if p["product"] == "abenext_studio")
			self.assertFalse(studio["available"])
		finally:
			frappe.db.set_value("Abenext Product", "abenext_studio", "release_status", "Available")

	def test_public_catalogue_has_both_currencies(self):
		studio = next(p for p in portal.public_catalogue() if p["product"] == "abenext_studio")
		plan = next(pl for pl in studio["plans"] if pl["plan"] == PLAN)
		self.assertEqual(plan["prices"]["PKR"], {"month": 9000.0, "year": 90000.0})
		self.assertEqual(plan["prices"]["USD"], {"month": 35.0})

	def test_trial_without_site_binds_on_first_code_and_keeps_the_trial_rule(self):
		self.account(self.a)
		self.account(self.b)
		used = self.as_user(self.b, portal.start_trial, plan=PLAN, site_domain="taken.portal-test.example")[
			"licence"
		]
		frappe.db.set_value("Abenext Product Licence", used, "status", "Revoked")
		lic = self.as_user(self.a, portal.start_trial, plan=PLAN)["licence"]
		self.assertIsNone(frappe.db.get_value("Abenext Product Licence", lic, "site_domain"))
		with self.assertRaises(portal.PortalError):
			self.as_user(
				self.a, portal.get_activation_code, licence=lic, site_domain="taken.portal-test.example"
			)
		self.as_user(self.a, portal.get_activation_code, licence=lic, site_domain="fresh.portal-test.example")
		self.assertEqual(
			frappe.db.get_value("Abenext Product Licence", lic, "site_domain"), "fresh.portal-test.example"
		)

	def test_subscribe_without_site(self):
		self.account(self.a)
		out = self.as_user(self.a, portal.subscribe, plan=PLAN, billing_period="month")
		self.assertTrue(out["invoice"])
		self.assertIsNone(frappe.db.get_value("Abenext Product Licence", out["licence"], "site_domain"))

	def test_terms_required_when_configured_and_recorded(self):
		self.account(self.a)
		frappe.db.set_single_value("Abenext Portal Settings", "terms_url", "/terms")
		frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")
		try:
			with self.assertRaises(portal.PortalError):
				self.as_user(self.a, portal.start_trial, plan=PLAN, site_domain="terms.portal-test.example")
			lic = self.as_user(
				self.a, portal.start_trial, plan=PLAN, site_domain="terms.portal-test.example", accept_terms=1
			)["licence"]
			self.assertEqual(frappe.db.get_value("Abenext Product Licence", lic, "terms_accepted_by"), self.a)
		finally:
			frappe.db.set_single_value("Abenext Portal Settings", "terms_url", "")
			frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")

	def test_same_request_twice_creates_one_subscription(self):
		self.account(self.a)
		args = {
			"plan": PLAN,
			"billing_period": "month",
			"site_domain": "twice.portal-test.example",
			"request_id": "req-" + frappe.generate_hash(length=12),
		}
		first = self.as_user(self.a, portal.subscribe, **args)
		second = self.as_user(self.a, portal.subscribe, **args)
		self.assertEqual(first, second)
		customer = portal.customer_for_user(self.a)
		self.assertEqual(frappe.db.count("Subscription", {"party": customer}), 1)
