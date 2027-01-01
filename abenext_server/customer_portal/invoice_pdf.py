# Copyright (c) 2026, Abenext. All rights reserved.
"""The invoice a customer downloads from the portal, in Abenext's own design (invoice/invoice.html).

ERPNext's standard print format shows internal fields (cost centre, stock unit, distributed discount) and its
table is wider than the page, so the Amount column was cut off. This page shows only what a customer needs.

Everything on it comes from the invoice, the company, the customer and Abenext Portal Settings; a detail that
isn't filled in is left out. The logo and fonts are embedded, because the PDF tool can't be relied on to fetch files.
"""

import base64
import os

import frappe
from frappe import _
from frappe.utils import flt, formatdate, getdate, nowdate, strip_html

FOLDER = os.path.join(os.path.dirname(__file__), "invoice")
TEMPLATE = "abenext_server/customer_portal/invoice/invoice.html"
MARGINS = {
	"page-size": "A4",
	"margin-top": "14mm",
	"margin-bottom": "14mm",
	"margin-left": "15mm",
	"margin-right": "15mm",
}
PERIOD = {"month": "Monthly", "year": "Yearly"}


def money(amount, currency):
	"""PKR 9,000 / USD 35.00, as on the portal pages. Paisa are shown only when there are any."""
	amount = flt(amount, 2)
	places = 0 if currency == "PKR" and amount == int(amount) else 2
	return f"{'-' if amount < 0 else ''}{currency} {abs(amount):,.{places}f}"


def day(date):
	return formatdate(date, "d MMM yyyy") if date else ""


def _embed(name):
	with open(os.path.join(FOLDER, name), "rb") as f:
		return base64.b64encode(f.read()).decode()


def _address(name):
	"""An Address as plain lines, without its title, phone or email."""
	a = (
		frappe.db.get_value(
			"Address",
			name,
			["address_line1", "address_line2", "city", "state", "pincode", "country"],
			as_dict=True,
		)
		if name
		else None
	)
	if not a:
		return []
	city = ", ".join(x for x in (a.city, a.state) if x)
	return [
		x
		for x in (a.address_line1, a.address_line2, " ".join(x for x in (city, a.pincode) if x), a.country)
		if x
	]


def _linked_address(doctype, name):
	from frappe.contacts.doctype.address.address import get_default_address

	return get_default_address(doctype, name)


def _plan(subscription):
	"""The portal plan behind a subscription's invoice, for example "5 websites · Monthly"."""
	plans = (
		frappe.get_all("Subscription Plan Detail", filters={"parent": subscription}, pluck="plan")
		if subscription
		else []
	)
	if len(plans) != 1:
		return ""
	price = frappe.db.get_value(
		"Abenext Plan Price",
		{"subscription_plan": plans[0], "parenttype": "Abenext Product Plan"},
		["parent", "billing_period"],
		as_dict=True,
	)
	if not price:
		return ""
	name = frappe.db.get_value("Abenext Product Plan", price.parent, "plan_name")
	return " · ".join(x for x in (name, _(PERIOD.get(price.billing_period, ""))) if x)


def _items(inv):
	plan = _plan(inv.subscription)
	rows = []
	for it in inv.items:
		text = plan if len(inv.items) == 1 else ""
		if not text:
			text = " ".join(strip_html(it.description or "").split())
			if text == it.item_name:
				text = ""
		rows.append(
			{
				"name": it.item_name,
				"text": text,
				"qty": f"{flt(it.qty):g}",
				"rate": money(it.rate, inv.currency),
				"amount": money(it.amount, inv.currency),
			}
		)
	return rows


def _totals(inv):
	"""The lines between the items and the total: shown only when they change something."""
	rows = []
	discount, rounding = flt(inv.discount_amount, 2), flt(inv.rounding_adjustment, 2)
	if discount or inv.taxes or rounding:
		rows.append((_("Subtotal"), money(inv.total, inv.currency)))
	if discount and inv.apply_discount_on == "Net Total":
		rows.append((_("Discount"), money(-discount, inv.currency)))
	for tax in inv.taxes:
		if flt(tax.tax_amount):
			rows.append(
				(strip_html(tax.description or tax.account_head), money(tax.tax_amount, inv.currency))
			)
	if discount and inv.apply_discount_on != "Net Total":
		rows.append((_("Discount"), money(-discount, inv.currency)))
	if rounding:
		rows.append((_("Rounding"), money(rounding, inv.currency)))
	return rows


def context(name):
	inv = frappe.get_doc("Sales Invoice", name)
	settings = frappe.get_cached_doc("Abenext Portal Settings")
	company = frappe.db.get_value(
		"Company", inv.company, ["company_name", "tax_id", "email", "phone_no", "website"], as_dict=True
	)
	total = flt(inv.rounded_total) or flt(inv.grand_total)
	to_pay = flt(inv.outstanding_amount, 2)
	paid = to_pay <= 0.005
	overdue = bool(not paid and inv.due_date and getdate(inv.due_date) < getdate(nowdate()))
	return {
		"invoice": inv.name,
		"company": company.company_name or inv.company,
		"company_address": _address(inv.company_address or _linked_address("Company", inv.company)),
		"company_contact": [x for x in (company.email, company.phone_no, company.website) if x],
		"company_tax_id": company.tax_id,
		"customer": inv.customer_name,
		"customer_address": _address(inv.customer_address or _linked_address("Customer", inv.customer)),
		"customer_tax_id": inv.tax_id or frappe.db.get_value("Customer", inv.customer, "tax_id"),
		"date": day(inv.posting_date),
		"due": day(inv.due_date),
		"period": f"{day(inv.from_date)} to {day(inv.to_date)}" if inv.from_date and inv.to_date else "",
		"items": _items(inv),
		"totals": _totals(inv),
		"total": money(total, inv.currency),
		"settled": money(total - to_pay, inv.currency) if total - to_pay > 0.005 else "",
		"to_pay": money(max(to_pay, 0), inv.currency),
		"status": "paid" if paid else ("overdue" if overdue else "unpaid"),
		"status_label": _("Paid") if paid else (_("Overdue") if overdue else _("Unpaid")),
		"bank": (
			(settings.bank_instructions_usd if inv.currency == "USD" else settings.bank_instructions_pkr)
			or ""
		).strip()
		if not paid
		else "",
		"logo": _embed("logo.png"),
		"fonts": {
			"abx-text": _embed("inter-400.ttf"),
			"abx-strong": _embed("inter-600.ttf"),
			"abx-head": _embed("manrope-800.ttf"),
		},
	}


def html(name):
	return frappe.render_template(TEMPLATE, context(name))


def pdf(name):
	"""The PDF's bytes. The caller checks who may have it."""
	from frappe.utils.pdf import get_pdf

	return get_pdf(html(name), options={**MARGINS, "title": f"{_('Invoice')} {name}"})
