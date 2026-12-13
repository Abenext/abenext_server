# Copyright (c) 2026, Abenext. All rights reserved.
"""Keeps each AI License in step with its subscription, and tells the client in time.

- Valid Till follows real payments: it is the end of the latest subscription invoice that is
  fully paid and not taken back by a credit note. Cancelled invoices, cancelled payments and
  credit notes move it back again (F4). "Extended Until" keeps a manual date (trial, goodwill).
- After Valid Till the license is in Grace for its grace days, then Suspended.
- Paying again makes it Active at once.
- Emails: 7 and 3 days before Valid Till, when Grace starts, when Suspended, and when Active again.
Suspension only pauses AI features on the client; the client's ERPNext keeps working.
"Paused by Abenext" (on_hold) is separate: billing never changes it, so a payment can't lift an admin pause (F5).
"""

import frappe
from frappe.utils import add_days, add_months, date_diff, flt, formatdate, getdate, nowdate

from abenext_server.licenses.doctype.ai_license.ai_license import grace_days

REMIND_DAYS_BEFORE = (7, 3)


def daily():
	for name in frappe.get_all("AI License", pluck="name"):
		try:
			refresh_license(name)
			send_due_reminder(name)
		except Exception:
			frappe.log_error(
				title="Abenext billing: license refresh failed",
				reference_doctype="AI License",
				reference_name=name,
			)
	frappe.db.commit()


def on_payment(doc, method=None):
	"""Payment Entry submitted or cancelled: refresh licences whose subscription invoices it touched."""
	invoices = [
		ref.reference_name for ref in doc.get("references") or [] if ref.reference_doctype == "Sales Invoice"
	]
	_refresh_for_invoices(invoices)


def on_invoice(doc, method=None):
	"""Sales Invoice submitted or cancelled, including credit notes against subscription invoices."""
	_refresh_for_invoices([doc.name] + ([doc.return_against] if doc.get("return_against") else []))


def _refresh_for_invoices(invoices):
	invoices = [i for i in invoices if i]
	if not invoices:
		return
	# A credit note points to the original invoice, which carries the subscription.
	originals = frappe.get_all("Sales Invoice", filters={"name": ["in", invoices]}, pluck="return_against")
	names = list({*invoices, *[o for o in originals if o]})
	subscriptions = frappe.get_all(
		"Sales Invoice", filters={"name": ["in", names], "subscription": ["is", "set"]}, pluck="subscription"
	)
	if not subscriptions:
		return
	for name in frappe.get_all(
		"AI License", filters={"subscription": ["in", list(set(subscriptions))]}, pluck="name"
	):
		refresh_license(name)
	_refresh_product_licences(set(subscriptions))


def _refresh_product_licences(subscriptions):
	"""Update product licences paid by these subscriptions without ever blocking the ERPNext document.

	This runs inside Payment Entry and Sales Invoice submit and cancel. If anything here fails, the
	accounting document still goes through; the daily refresh corrects the licence and the error is logged.
	"""
	from abenext_server.product_licensing.licensing import refresh_for_subscriptions

	frappe.db.savepoint("abx_product_licences")
	try:
		refresh_for_subscriptions(subscriptions)
	except Exception:
		frappe.db.rollback(save_point="abx_product_licences")
		frappe.log_error(title="Abenext licensing: product licence refresh failed after a payment")


def refresh_license(name):
	lic = frappe.get_doc("AI License", name)
	old_status = lic.status
	old_valid = getdate(lic.valid_till) if lic.valid_till else None
	valid_till = old_valid

	if lic.subscription:
		# Recomputed from payments each time, so it can also move back (F4).
		dates = [d for d in (_paid_until(lic.subscription), _date(lic.get("extended_until"))) if d]
		valid_till = max(dates) if dates else None
	elif lic.get("extended_until") and (not valid_till or getdate(lic.extended_until) > valid_till):
		valid_till = getdate(lic.extended_until)

	status = old_status
	today = getdate(nowdate())
	if valid_till and valid_till >= today:
		status = "Active"
	elif valid_till:
		grace_end = add_days(valid_till, grace_days(lic))
		status = "Grace" if getdate(grace_end) >= today else "Suspended"
	elif lic.subscription and old_valid:
		# Its only paid period was taken back (credit note, cancelled payment): nothing is paid now.
		status = "Suspended"

	if status != old_status or valid_till != old_valid:
		frappe.db.set_value("AI License", name, {"status": status, "valid_till": valid_till})
	if status != old_status:
		lic.status, lic.valid_till = status, valid_till
		_email_status_change(lic, old_status)


def _date(value):
	return getdate(value) if value else None


def send_due_reminder(name):
	"""Remind 7 and 3 days before Valid Till, once each."""
	lic = frappe.get_doc("AI License", name)
	if lic.status != "Active" or not lic.valid_till:
		return
	days_left = date_diff(lic.valid_till, nowdate())
	if days_left not in REMIND_DAYS_BEFORE:
		return
	key = "%s:%s" % (lic.valid_till, days_left)
	if lic.last_reminder == key:
		return
	_send(
		lic,
		"Your Abenext AI subscription renews on %s" % formatdate(lic.valid_till),
		"<p>Your Abenext AI subscription for <b>%s</b> is paid until <b>%s</b> (%s days from today).</p>"
		"<p>Please settle the renewal invoice before that date so AI suggestions keep working without interruption.</p>"
		% (lic.site_url, formatdate(lic.valid_till), days_left),
	)
	frappe.db.set_value("AI License", name, "last_reminder", key, update_modified=False)


def _email_status_change(lic, old_status):
	if lic.status == "Grace":
		grace_end = add_days(lic.valid_till, grace_days(lic))
		_send(
			lic,
			"Abenext AI: subscription payment overdue",
			"<p>The Abenext AI subscription for <b>%s</b> ended on <b>%s</b>.</p>"
			"<p>AI suggestions will pause on <b>%s</b> unless payment is received. Your ERPNext and all your data keep working.</p>"
			% (lic.site_url, formatdate(lic.valid_till), formatdate(grace_end)),
		)
	elif lic.status == "Suspended":
		_send(
			lic,
			"Abenext AI: AI suggestions paused",
			"<p>AI suggestions for <b>%s</b> are paused because the subscription is unpaid.</p>"
			"<p>Reading statements, rule matching and reconciliation still work, and your ERPNext is not affected. "
			"AI suggestions resume as soon as payment is received.</p>" % lic.site_url,
		)
	elif lic.status == "Active" and old_status in ("Grace", "Suspended"):
		_send(
			lic,
			"Abenext AI: subscription active again",
			"<p>Thank you. The Abenext AI subscription for <b>%s</b> is active until <b>%s</b>.</p>"
			% (lic.site_url, formatdate(lic.valid_till)),
		)


def _send(lic, subject, message):
	recipient = lic.billing_email or (
		frappe.db.get_value("Customer", lic.customer, "email_id") if lic.customer else None
	)
	if not recipient:
		frappe.log_error(
			title="Abenext billing: no email for license",
			message=subject,
			reference_doctype="AI License",
			reference_name=lic.name,
		)
		return
	frappe.sendmail(
		recipients=[recipient],
		subject=subject,
		message=message,
		reference_doctype="AI License",
		reference_name=lic.name,
	)


TOLERANCE = 0.005


def _paid_until(subscription):
	"""End date of the latest invoice of this subscription that is really paid.

	An invoice counts only if it is submitted, not itself a credit note, has nothing outstanding,
	and credit notes against it haven't taken back its whole amount. So a refund or a full credit
	note no longer looks paid, and a cancelled invoice or payment drops out at once (F4).
	"""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"subscription": subscription, "docstatus": 1, "is_return": 0},
		fields=["name", "grand_total", "outstanding_amount", "to_date", "posting_date"],
		order_by="posting_date desc",
		limit=24,
	)
	ends = []
	for inv in invoices:
		if flt(inv.outstanding_amount) > TOLERANCE:
			continue
		credited = -flt(
			frappe.db.sql(
				"""select sum(grand_total) from `tabSales Invoice`
				where return_against = %s and is_return = 1 and docstatus = 1""",
				inv.name,
			)[0][0]
		)
		if flt(inv.grand_total) - credited <= TOLERANCE:
			continue
		ends.append(getdate(inv.to_date) if inv.to_date else getdate(add_months(inv.posting_date, 1)))
	return max(ends) if ends else None
