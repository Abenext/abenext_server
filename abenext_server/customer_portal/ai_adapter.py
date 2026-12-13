# Copyright (c) 2026, Abenext. All rights reserved.
"""Abenext AI in the customer portal, through its own v1 licensing.

Abenext AI keeps AI License, AI Plan, usage accounting and API v1 exactly as they are. This adapter only lets
the same website account, catalogue and checkout start an AI trial or subscription:

- The product is an Abenext Product with Licensing system "Abenext AI v1"; each of its plans names the AI Plan it
  gives and the tools it includes. Prices live on the plan like every other product, and an existing
  Subscription Plan can be linked so its configured price keeps being used.
- A trial creates an AI License on the chosen plan, valid for the portal's trial days.
- A subscription creates the ERPNext Subscription and its first invoice, and an AI License that starts
  Suspended (no AI) until the invoice is paid. The existing billing refresh then makes it Active and keeps
  Valid Till in step with payments, as it already does for staff-made AI subscriptions.
- The portal shows the customer's AI Licenses, their License ID, and lets the customer reveal or replace the
  signing secret. Every reveal and replacement is recorded on the licence.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, nowdate

TOOLS = {
	"tool_bank_rec": "Bank Reconciliation",
	"tool_watchdog": "Audit Watchdog",
	"tool_collections": "Collections Agent",
	"tool_whatsapp": "WhatsApp Assistant",
	"tool_portal": "Customer & Supplier Portal",
}
STATUS_LABEL = {"Active": "Active", "Grace": "Renewal due", "Suspended": "Paused"}


def _p():
	from abenext_server.customer_portal import portal

	return portal


def is_ai_product(product):
	return frappe.db.get_value("Abenext Product", product, "licensing_system") == "Abenext AI v1"


def plan_facts(plan):
	"""What the catalogue shows for an AI plan: its monthly AI lines and the tools it includes."""
	lines = cint(frappe.db.get_value("AI Plan", plan.ai_plan, "monthly_line_limit"))
	return {"ai_lines": lines, "ai_tools": [label for field, label in TOOLS.items() if plan.get(field)]}


def _plan_doc(plan_name):
	plan = frappe.get_doc("Abenext Product Plan", plan_name)
	if not plan.ai_plan or not frappe.db.get_value("AI Plan", plan.ai_plan, "enabled"):
		_p()._fail(_("This plan isn't available."))
	return plan


def _site(site_domain):
	if not site_domain:
		_p()._fail(_("Enter the ERPNext site address Abenext AI will be used on, for example erp.example.com."))
	return _p()._clean_domain(site_domain)


def _check_site(site, licence=None):
	from abenext_server.licenses.doctype.ai_license.ai_license import normalize_site

	other = frappe.db.get_value(
		"AI License", {"site_url": normalize_site(site), "name": ["!=", licence or ""]}, ["name", "customer"], as_dict=True
	)
	if other:
		_p()._fail(_("{0} already has an Abenext AI licence. Contact us if you're moving it.").format(site))


def _apply_plan(lic, plan):
	lic.plan = plan.ai_plan
	for field in TOOLS:
		lic.set(field, cint(plan.get(field)))


def _own_ai_licence(name, customer):
	lic = frappe.get_doc("AI License", name) if frappe.db.exists("AI License", name) else None
	if not lic or lic.customer != customer:
		_p()._fail(_("That licence isn't in your account."))
	return lic


def start_trial(p, site_domain, accept_terms):
	portal = _p()
	customer = portal._require_customer()
	days = cint(portal.settings().trial_days)
	plan = _plan_doc(p.name)
	if days <= 0 or not p.allow_trial:
		portal._fail(_("A free trial isn't available for this plan."))
	if frappe.db.exists("AI License", {"customer": customer}):
		portal._fail(_("You've already had an Abenext AI licence, so a new trial isn't available."))
	site = _site(site_domain)
	_check_site(site)
	portal._check_terms(accept_terms)
	until = add_days(nowdate(), days)
	lic = frappe.get_doc(
		{
			"doctype": "AI License",
			"customer": customer,
			"site_url": site,
			"status": "Active",
			"extended_until": until,
			"valid_till": until,
			"billing_email": frappe.session.user,
		}
	)
	_apply_plan(lic, plan)
	lic.insert(ignore_permissions=True)
	_note(lic, _("Trial started from the customer portal by {0} ({1} days).").format(frappe.session.user, days))
	portal.record_acceptance("Trial", "AI License", lic.name, customer)
	return {"licence": lic.name, "ai": True}


def subscribe(p, billing_period, site_domain, licence, accept_terms, sub_plan, customer):
	portal = _p()
	plan = _plan_doc(p.name)
	if licence:
		lic = _own_ai_licence(licence, customer)
	else:
		name = frappe.db.get_value("AI License", {"customer": customer}, order_by="creation desc")
		lic = frappe.get_doc("AI License", name) if name else None
	if lic and lic.get("on_hold"):
		portal._fail(_("This licence is paused by Abenext. Contact us."))
	if lic and lic.subscription:
		status = frappe.db.get_value("Subscription", lic.subscription, "status")
		if status not in ("Cancelled", "Completed"):
			portal._fail(_("This licence already has a subscription. Pay its open invoice to renew."))
	site = _clean_or_none(site_domain) or (lic.site_url if lic else None)
	if not site:
		_site(None)
	_check_site(site, lic.name if lic else None)
	portal._check_terms(accept_terms)

	s = portal.settings()
	portal._ensure_receivable_account(customer, portal._customer_currency(customer))
	with portal._as_system():
		sub = portal._create_subscription(customer, sub_plan, s)

	if lic:
		lic.site_url = site
		lic.subscription = sub.name
		_apply_plan(lic, plan)
		lic.flags.ignore_permissions = True
		lic.save()
	else:
		lic = frappe.get_doc(
			{
				"doctype": "AI License",
				"customer": customer,
				"site_url": site,
				# No AI until the first invoice is paid; the billing refresh then makes it Active.
				"status": "Suspended",
				"subscription": sub.name,
				"billing_email": frappe.session.user,
			}
		)
		_apply_plan(lic, plan)
		lic.insert(ignore_permissions=True)
	_note(lic, _("Subscription {0} started from the customer portal by {1}.").format(sub.name, frappe.session.user))
	portal.record_acceptance("Checkout", "AI License", lic.name, customer)
	from abenext_server.billing import refresh_license

	refresh_license(lic.name)
	invoice = frappe.db.get_value(
		"Sales Invoice", {"subscription": sub.name, "docstatus": 1}, "name", order_by="creation desc"
	)
	return {"licence": lic.name, "subscription": sub.name, "invoice": invoice, "ai": True}


def _clean_or_none(site_domain):
	return _p()._clean_domain(site_domain) if site_domain else None


def licence_rows(customer):
	"""The customer's AI Licenses for the portal. Never includes the signing secret."""
	rows = []
	for lic in frappe.get_all(
		"AI License",
		filters={"customer": customer},
		fields=["name", "site_url", "status", "plan", "valid_till", "extended_until", "subscription", "on_hold"]
		+ list(TOOLS),
		order_by="creation desc",
	):
		sub = (
			frappe.db.get_value("Subscription", lic.subscription, ["status", "cancel_at_period_end"], as_dict=True)
			if lic.subscription
			else None
		)
		open_invoice = (
			frappe.db.get_value(
				"Sales Invoice",
				{"subscription": lic.subscription, "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0.005]},
				"name",
				order_by="posting_date asc",
			)
			if lic.subscription
			else None
		)
		trial = bool(lic.extended_until and not lic.subscription)
		waiting = lic.status == "Suspended" and lic.subscription and not lic.valid_till
		rows.append(
			{
				"name": lic.name,
				"product_name": "Abenext AI",
				"plan_name": lic.plan,
				"site_domain": lic.site_url,
				"status": lic.status,
				"state_label": (
					"Paused by Abenext"
					if lic.on_hold
					else "Waiting for payment"
					if waiting
					else "Trial"
					if trial and lic.status == "Active"
					else STATUS_LABEL.get(lic.status, lic.status)
				),
				"valid_till": str(lic.valid_till) if lic.valid_till else None,
				"trial": trial,
				"tools": [label for field, label in TOOLS.items() if lic.get(field)],
				"monthly_lines": cint(frappe.db.get_value("AI Plan", lic.plan, "monthly_line_limit")) if lic.plan else 0,
				"subscription_status": sub.status if sub else None,
				"cancels_at_period_end": bool(sub and sub.cancel_at_period_end),
				"has_live_subscription": bool(sub and sub.status not in ("Cancelled", "Completed")),
				"open_invoice": open_invoice,
				"can_reveal": not lic.on_hold,
			}
		)
	return rows


def _note(lic, text):
	lic.add_comment("Info", text)


@frappe.whitelist(methods=["POST"])
def reveal_secret(licence):
	"""The licence's signing secret, for the customer's own ERPNext settings. Each reveal is recorded."""
	portal = _p()
	customer = portal._require_customer()
	lic = _own_ai_licence(licence, customer)
	if lic.get("on_hold"):
		portal._fail(_("This licence is paused by Abenext. Contact us."))
	secret = lic.get_password("signing_secret", raise_exception=False)
	if not secret:
		portal._fail(_("This licence has no signing secret yet. Contact us."))
	_note(lic, _("Signing secret shown in the customer portal to {0} from {1}.").format(
		frappe.session.user, getattr(frappe.local, "request_ip", "") or "unknown address"))
	frappe.db.commit()
	return {"license_id": lic.name, "signing_secret": secret, "site": lic.site_url, "server_url": frappe.utils.get_url()}


@frappe.whitelist(methods=["POST"])
def rotate_secret(licence):
	"""Replace the signing secret. The old one stops working at once; the customer enters the new one in ERPNext."""
	portal = _p()
	customer = portal._require_customer()
	lic = _own_ai_licence(licence, customer)
	if lic.get("on_hold"):
		portal._fail(_("This licence is paused by Abenext. Contact us."))
	lic.signing_secret = frappe.generate_hash(length=40)
	lic.flags.ignore_permissions = True
	lic.save()
	_note(lic, _("Signing secret replaced in the customer portal by {0} from {1}.").format(
		frappe.session.user, getattr(frappe.local, "request_ip", "") or "unknown address"))
	frappe.db.commit()
	return {"license_id": lic.name, "signing_secret": lic.get_password("signing_secret"), "site": lic.site_url, "server_url": frappe.utils.get_url()}


@frappe.whitelist(methods=["POST"])
def cancel_at_period_end(licence):
	portal = _p()
	customer = portal._require_customer()
	lic = _own_ai_licence(licence, customer)
	if not lic.subscription:
		portal._fail(_("This licence has no subscription."))
	with portal._as_system():
		frappe.db.set_value("Subscription", lic.subscription, "cancel_at_period_end", 1)
	_note(lic, _("Cancellation at the end of the period requested by {0}.").format(frappe.session.user))
	return {"ok": True}

