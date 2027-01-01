# Copyright (c) 2026, Abenext. All rights reserved.
"""Customer portal on abenext.com: accounts, product subscriptions, payments, licences and activation codes.

One complete application, one licence, one customer site. The portal never grants anything by itself:
- A trial sets Extended Until on a new licence (once per customer per product).
- A subscription creates an ERPNext Subscription; its invoices decide Paid Through through the same rules
  as Abenext AI billing (only invoices that are really paid count).
- Bank transfers are confirmed by staff: a customer's payment notice becomes a draft Payment Entry that
  staff review and submit. Submitting it is what extends the licence.

Every function here acts only on the signed-in user's own customer. Desk DocTypes stay staff-only;
customers never get Desk permissions on licences, codes, notices or keys.
"""

import re
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, nowdate

from abenext_server.customer_portal import ai_adapter
from abenext_server.product_licensing import licensing

DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
PROOF_TYPES = {"pdf", "png", "jpg", "jpeg"}
PROOF_MAX = 5 * 1024 * 1024
SITE_MOVE_DAYS = 30  # a licence can move to another site from the portal at most once in this period
STATE_LABEL = {"active": "Active", "grace": "Renewal due", "read_only": "Read-only"}
REASON_LABEL = {
	"expired": "Not paid",
	"paused": "Paused by Abenext",
	"suspended": "Suspended",
	"revoked": "Revoked",
}


class PortalError(frappe.ValidationError):
	pass


def _fail(message):
	"""Stop with a message the portal page shows to the customer."""
	frappe.throw(message, PortalError)


# ------------------------------------------------------------------------------------- helpers
def settings():
	return frappe.get_cached_doc("Abenext Portal Settings")


def _company():
	return (
		settings().company
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.get_all("Company", pluck="name", limit=1)[0]
	)


def _require_user():
	if frappe.session.user == "Guest":
		raise frappe.PermissionError(_("Please sign in."))
	return frappe.session.user


def customer_for_user(user=None):
	"""The Customer linked to the user's Contact, or None."""
	user = user or frappe.session.user
	if user == "Guest":
		return None
	row = frappe.db.sql(
		"""select dl.link_name from `tabContact` c
		join `tabDynamic Link` dl on dl.parent = c.name and dl.parenttype = 'Contact' and dl.link_doctype = 'Customer'
		where c.user = %s order by c.creation limit 1""",
		user,
	)
	return row[0][0] if row else None


def _require_customer():
	_require_user()
	customer = customer_for_user()
	if not customer:
		_fail(_("Set up your account first."))
	return customer


def _own_licence(name):
	customer = _require_customer()
	if not name or frappe.db.get_value("Abenext Product Licence", name, "customer") != customer:
		raise frappe.PermissionError(_("Licence not found."))
	return frappe.get_doc("Abenext Product Licence", name), customer


def _own_invoice(name):
	customer = _require_customer()
	inv = frappe.db.get_value(
		"Sales Invoice",
		name,
		[
			"name",
			"customer",
			"docstatus",
			"is_return",
			"currency",
			"grand_total",
			"outstanding_amount",
			"due_date",
			"posting_date",
			"subscription",
		],
		as_dict=True,
	)
	if not inv or inv.customer != customer or inv.docstatus != 1 or inv.is_return:
		raise frappe.PermissionError(_("Invoice not found."))
	return inv, customer


def _clean_domain(value):
	value = (value or "").strip().lower().rstrip(".")
	value = re.sub(r"^https?://", "", value).split("/")[0]
	if not DOMAIN.match(value):
		_fail(_("Enter your ERPNext site's domain, for example erp.example.com."))
	return value


def _customer_currency(customer):
	return frappe.db.get_value("Customer", customer, "default_currency") or frappe.get_cached_value(
		"Company", _company(), "default_currency"
	)


def _non_group(doctype, preferred=None):
	if preferred and not frappe.db.get_value(doctype, preferred, "is_group"):
		return preferred
	return frappe.get_all(doctype, filters={"is_group": 0}, pluck="name", order_by="lft", limit=1)[0]


@contextmanager
def _as_system():
	"""ERPNext creates and submits subscription invoices with the current user's permissions. The portal has
	already checked ownership, so this one step runs as Administrator and the user is restored afterwards."""
	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(user)


def _notify(recipients, subject, message):
	"""Send an email without ever blocking the portal action."""
	recipients = [r for r in (recipients or []) if r]
	if not recipients:
		return
	try:
		frappe.sendmail(recipients=recipients, subject=subject, message=message, delayed=True)
	except Exception:
		frappe.log_error(title="Abenext portal: email failed")


# ------------------------------------------------------------------------------------- account
@frappe.whitelist(methods=["POST"])
def register_account(
	company_name,
	country,
	phone=None,
	address_line=None,
	city=None,
	tax_id=None,
	billing_email=None,
	accept_terms=0,
):
	"""Create the user's Customer, Contact and billing Address. Currency: PKR in Pakistan, USD elsewhere."""
	user = _require_user()
	if customer_for_user(user):
		_fail(_("Your account is already set up."))
	if frappe.get_cached_value("User", user, "user_type") == "System User":
		_fail(_("Staff accounts can't become portal customers. Sign in with a customer email."))
	company_name = (company_name or "").strip()
	if not 2 <= len(company_name) <= 140:
		_fail(_("Enter your company name."))
	if not country or not frappe.db.exists("Country", country):
		_fail(_("Choose your country."))
	phone = (phone or "").strip()[:40]
	address_line, city = (address_line or "").strip()[:140], (city or "").strip()[:80]
	tax_id, billing_email = (tax_id or "").strip()[:40], (billing_email or "").strip()[:140]
	if billing_email and not frappe.utils.validate_email_address(billing_email):
		_fail(_("Enter a valid billing email."))
	if (address_line or city) and not (address_line and city):
		_fail(_("Enter both the billing address and the city."))
	if required_policies("Registration") and not cint(accept_terms):
		_fail(_("Please accept the terms to continue."))
	selling = frappe.get_cached_doc("Selling Settings")
	customer = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": company_name,
			"customer_type": "Company",
			"customer_group": _non_group("Customer Group", selling.customer_group),
			"territory": _non_group("Territory", selling.territory),
			"default_currency": "PKR" if country == "Pakistan" else "USD",
			"tax_id": tax_id or None,
		}
	).insert(ignore_permissions=True)
	if address_line:
		frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": company_name,
				"address_type": "Billing",
				"address_line1": address_line,
				"city": city,
				"country": country,
				"email_id": billing_email or user,
				"is_primary_address": 1,
				"links": [{"link_doctype": "Customer", "link_name": customer.name}],
			}
		).insert(ignore_permissions=True)
	full_name = frappe.db.get_value("User", user, "full_name") or user
	first, _sp, last = full_name.partition(" ")
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first,
			"last_name": last,
			"user": user,
			"email_ids": [{"email_id": user, "is_primary": 1}],
			"phone_nos": [{"phone": phone, "is_primary_phone": 1}] if phone else [],
			"links": [{"link_doctype": "Customer", "link_name": customer.name}],
		}
	)
	contact.insert(ignore_permissions=True)
	record_acceptance("Registration", "Customer", customer.name, customer.name)
	return {"customer": customer.name, "currency": customer.default_currency}


# ---------------------------------------------------------------------------------- what to show
def catalogue_for(currency, include_coming=False):
	"""Products and plans with prices in one currency. Only Available products unless include_coming."""
	out = []
	filters = {"enabled": 1}
	if not include_coming:
		filters["release_status"] = "Available"
	for product in frappe.get_all(
		"Abenext Product",
		filters=filters,
		fields=["name", "product_name", "summary", "highlights", "release_status", "licensing_system", "open_source_url"],
		order_by="product_name",
	):
		plans = []
		for name in frappe.get_all(
			"Abenext Product Plan",
			filters={"product": product.name, "enabled": 1, "show_in_catalogue": 1},
			pluck="name",
			order_by="price",
		):
			plan = frappe.get_cached_doc("Abenext Product Plan", name)
			prices = {r.billing_period: flt(r.price) for r in plan.prices if r.currency == currency}
			if prices:
				plans.append(
					{
						"plan": plan.name,
						"name": plan.plan_name,
						"prices": prices,
						"allow_trial": cint(plan.allow_trial),
						"included_usage": {u.meter: cint(u.included) for u in plan.usage if not u.unlimited},
						**(ai_adapter.plan_facts(plan) if plan.get("ai_plan") else {}),
					}
				)
		if plans or include_coming or product.open_source_url:
			out.append(
				{
					"product": product.name,
					"name": product.product_name,
					"summary": product.summary or "",
					"available": product.release_status == "Available" and bool(plans),
					"released": product.release_status == "Available",
					"highlights": [h.strip() for h in (product.highlights or "").splitlines() if h.strip()][
						:6
					],
					"plans": plans,
					"ai": product.licensing_system == "Abenext AI v1",
					"open_source_url": product.open_source_url or "",
				}
			)
	return out


def public_catalogue():
	"""For the public pricing page: every enabled product with its status, and prices in PKR and USD."""
	pkr = {p["product"]: p for p in catalogue_for("PKR", include_coming=True)}
	usd = {p["product"]: p for p in catalogue_for("USD", include_coming=True)}
	out = []
	for product, row in pkr.items():
		row = dict(row)
		usd_plans = {pl["plan"]: pl["prices"] for pl in usd.get(product, {}).get("plans", [])}
		row["plans"] = [
			dict(pl, prices={"PKR": pl["prices"], "USD": usd_plans.get(pl["plan"], {})})
			for pl in row["plans"]
		]
		out.append(row)
	return out


def terms_links():
	s = settings()
	return {
		"terms": s.terms_url or "",
		"privacy": s.privacy_url or "",
		"refund": s.refund_url or "",
		"registration": required_policies("Registration"),
		"checkout": required_policies("Checkout"),
	}


def required_policies(context):
	"""The policies a customer accepts at registration or checkout, with their current versions."""
	return [
		{"policy": p.policy, "title": p.title, "url": p.url, "version": p.version}
		for p in settings().get("policies") or []
		if p.accept_at in (context, "Registration and checkout")
	]


def _check_terms(accept_terms, context="Checkout"):
	needed = bool(settings().terms_url or required_policies(context))
	if needed and not cint(accept_terms):
		_fail(_("Please accept the terms to continue."))
	return (
		{"terms_accepted_on": frappe.utils.now_datetime(), "terms_accepted_by": frappe.session.user}
		if cint(accept_terms)
		else {}
	)


def record_acceptance(context, reference_doctype=None, reference_name=None, customer=None):
	"""Record which version of each required policy the signed-in user accepted (one row per policy)."""
	for p in required_policies("Checkout" if context == "Trial" else context):
		frappe.get_doc(
			{
				"doctype": "Abenext Policy Acceptance",
				"user": frappe.session.user,
				"customer": customer,
				"policy": p["policy"],
				"policy_title": p["title"],
				"version": p["version"],
				"context": context,
				"accepted_on": frappe.utils.now_datetime(),
				"ip_address": getattr(frappe.local, "request_ip", None),
				"reference_doctype": reference_doctype,
				"reference_name": reference_name,
			}
		).insert(ignore_permissions=True)


@contextmanager
def _once(request_id):
	"""Same checkout request again (double click, resent form): return the first result instead of acting twice."""
	if not request_id:
		yield None
		return
	if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", str(request_id)):
		_fail(_("Invalid request."))
	key = f"abx_portal_req:{frappe.session.user}:{request_id}"
	done = frappe.cache().get_value(key, expires=True)
	if done and done != "pending":
		raise _Repeat(done)
	if not frappe.cache().set(frappe.cache().make_key(key + ":lock"), b"1", nx=True, ex=60):
		_fail(_("We're already processing this request. Please wait a moment."))
	box = {}
	try:
		yield box
		if "result" in box:
			frappe.cache().set_value(key, box["result"], expires_in_sec=900)
	finally:
		frappe.cache().delete(frappe.cache().make_key(key + ":lock"))


class _Repeat(Exception):
	def __init__(self, result):
		self.result = result


def _licence_row(lic):
	state, reason, through, grace_until = licensing.compute_state(lic)
	product_name = frappe.db.get_value("Abenext Product", lic.product, "product_name")
	plan_name = frappe.db.get_value("Abenext Product Plan", lic.plan, "plan_name")
	sub = (
		frappe.db.get_value(
			"Subscription", lic.subscription, ["status", "cancel_at_period_end"], as_dict=True
		)
		if lic.subscription
		else None
	)
	open_invoice = None
	if lic.subscription:
		open_invoice = frappe.db.get_value(
			"Sales Invoice",
			{
				"subscription": lic.subscription,
				"docstatus": 1,
				"is_return": 0,
				"outstanding_amount": [">", 0.005],
			},
			"name",
			order_by="posting_date asc",
		)
	trial = bool(lic.extended_until and not lic.subscription)
	return {
		"name": lic.name,
		"product": lic.product,
		"product_name": product_name,
		"plan_name": plan_name,
		"site_domain": lic.site_domain,
		"activated": bool(lic.installation_id),
		"state": state,
		"state_label": "Trial" if trial and state == "active" else STATE_LABEL[state],
		"reason": REASON_LABEL.get(reason, reason),
		"paid_through": through,
		"grace_until": grace_until,
		"trial": trial,
		"subscription_status": sub.status if sub else None,
		"cancels_at_period_end": bool(sub and sub.cancel_at_period_end),
		"has_live_subscription": bool(sub and sub.status not in ("Cancelled", "Completed")),
		"open_invoice": open_invoice,
		"can_get_code": state != "read_only" and lic.status == "Active",
		**_studio_websites(lic),
	}


def _studio_websites(lic):
	"""Studio licences with websites: how many are used, and the console where they're managed."""
	if lic.product != licensing.STUDIO or lic.get("parent_licence"):
		return {}
	limit = licensing.site_limit(lic)
	console = (settings().get("studio_console_url") or "").strip()
	return {
		"studio_account": True,
		"storage_mb": licensing.storage_mb(lic) or None,
		"site_limit": limit or None,
		"sites_used": len(licensing.websites(lic)),
		"studio_console": console if console.startswith("https://") else None,
		# One login (Studio R109): the button signs the customer straight in to the console.
		"studio_handoff": bool(
			console.startswith("https://") and len(frappe.conf.get("studio_handoff_secret") or "") >= 32
		),
	}


def portal_context():
	"""Everything the portal pages show, for the signed-in user only."""
	user = frappe.session.user
	customer = customer_for_user(user)
	if not customer:
		return {"customer": None}
	cust = frappe.db.get_value(
		"Customer", customer, ["name", "customer_name", "default_currency"], as_dict=True
	)
	currency = cust.default_currency or _customer_currency(customer)
	licences = [
		_licence_row(frappe.get_doc("Abenext Product Licence", n))
		for n in frappe.get_all(
			"Abenext Product Licence",
			# a software house's websites each have a licence of their own; the portal shows them as a count
			filters={"customer": customer, "status": ["!=", "Revoked"], "parent_licence": ["is", "not set"]},
			pluck="name",
			order_by="creation desc",
		)
	]
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "is_return": 0},
		fields=[
			"name",
			"posting_date",
			"due_date",
			"currency",
			"grand_total",
			"outstanding_amount",
			"status",
			"subscription",
		],
		order_by="posting_date desc, name desc",
		limit=50,
	)
	notices = {
		n.sales_invoice: n
		for n in frappe.get_all(
			"Abenext Payment Notice",
			filters={"customer": customer},
			fields=["sales_invoice", "status", "staff_note", "creation"],
			order_by="creation asc",
		)
	}
	for inv in invoices:
		n = notices.get(inv.name)
		inv["notice_status"] = n.status if n else None
		inv["notice_note"] = n.staff_note if n and n.status == "Rejected" else None
	tried = set(frappe.get_all("Abenext Product Licence", filters={"customer": customer}, pluck="product"))
	ai_licences = ai_adapter.licence_rows(customer)
	if ai_licences:
		tried |= set(frappe.get_all("Abenext Product", filters={"licensing_system": "Abenext AI v1"}, pluck="name"))
	return {
		"customer": cust.name,
		"customer_name": cust.customer_name,
		"currency": currency,
		"licences": licences,
		"ai_licences": ai_licences,
		"invoices": invoices,
		"catalogue": catalogue_for(currency),
		"trial_days": cint(settings().trial_days),
		"products_with_licence": sorted(tried),
	}


def invoice_context(name):
	inv, _customer = _own_invoice(name)
	s = settings()
	notice = frappe.get_all(
		"Abenext Payment Notice",
		filters={"sales_invoice": inv.name},
		fields=["name", "status", "reference_no", "paid_on", "amount", "staff_note", "creation"],
		order_by="creation desc",
		limit=1,
	)
	items = frappe.get_all(
		"Sales Invoice Item",
		filters={"parent": inv.name},
		fields=["item_name", "qty", "amount"],
		order_by="idx",
	)
	period = frappe.db.get_value("Sales Invoice", inv.name, ["from_date", "to_date"], as_dict=True)
	return {
		"invoice": inv,
		"items": items,
		"period": period,
		"bank_instructions": s.bank_instructions_usd if inv.currency == "USD" else s.bank_instructions_pkr,
		"notice": notice[0] if notice else None,
	}


@frappe.whitelist(methods=["GET"])
def invoice_pdf(name):
	"""The customer's own invoice as a PDF. ERPNext's print view needs Desk print permission, which customers
	don't have, so ownership is checked here and the standard print format is rendered as the system."""
	inv, _customer = _own_invoice(name)
	from frappe.utils.pdf import get_pdf

	with _as_system():
		html = frappe.get_print("Sales Invoice", inv.name)
	frappe.local.response.filename = f"{inv.name}.pdf"
	frappe.local.response.filecontent = get_pdf(html)
	frappe.local.response.type = "pdf"


# ------------------------------------------------------------------------------ trial, subscribe
def _plan(plan_name):
	plan = frappe.db.get_value(
		"Abenext Product Plan",
		plan_name,
		["name", "product", "enabled", "show_in_catalogue", "allow_trial"],
		as_dict=True,
	)
	if (
		not plan
		or not plan.enabled
		or not plan.show_in_catalogue
		or frappe.db.get_value("Abenext Product", plan.product, "release_status") != "Available"
	):
		_fail(_("This plan isn't available."))
	return plan


def _check_site_free(product, site_domain, licence=None):
	other = frappe.db.get_value(
		"Abenext Product Licence",
		{
			"product": product,
			"site_domain": site_domain,
			"status": ["!=", "Revoked"],
			"name": ["!=", licence or ""],
		},
	)
	if other:
		_fail(
			_("{0} already has a licence for this product. Contact us if you're moving it.").format(
				site_domain
			)
		)


@frappe.whitelist(methods=["POST"])
def start_trial(plan, site_domain=None, accept_terms=0, request_id=None):
	try:
		with _once(request_id) as box:
			result = _start_trial(plan, site_domain, accept_terms)
			if box is not None:
				box["result"] = result
			return result
	except _Repeat as r:
		return r.result


def _start_trial(plan, site_domain, accept_terms):
	customer = _require_customer()
	days = cint(settings().trial_days)
	p = _plan(plan)
	if ai_adapter.is_ai_product(p.product):
		return ai_adapter.start_trial(p, site_domain, accept_terms)
	if days <= 0 or not p.allow_trial:
		_fail(_("A free trial isn't available for this plan."))
	if frappe.db.exists("Abenext Product Licence", {"customer": customer, "product": p.product}):
		_fail(_("You've already had a licence for this product, so a new trial isn't available."))
	site = _clean_domain(site_domain) if site_domain else None
	if site:
		_check_trial_site(p.product, site)
		_check_site_free(p.product, site)
	terms = _check_terms(accept_terms)
	lic = frappe.get_doc(
		{
			"doctype": "Abenext Product Licence",
			"product": p.product,
			"plan": p.name,
			"customer": customer,
			"status": "Active",
			"site_domain": site,
			"extended_until": add_days(nowdate(), days),
			**terms,
		}
	).insert(ignore_permissions=True)
	record_acceptance("Trial", "Abenext Product Licence", lic.name, customer)
	return {"licence": lic.name}


def _check_trial_site(product, site, licence=None):
	if frappe.db.exists(
		"Abenext Product Licence", {"product": product, "site_domain": site, "name": ["!=", licence or ""]}
	):
		_fail(
			_(
				"{0} has already had a licence or trial for this product, so a new trial isn't available."
			).format(site)
		)


@frappe.whitelist(methods=["POST"])
def subscribe(plan, billing_period, site_domain=None, licence=None, accept_terms=0, request_id=None):
	"""Start a paid subscription; the first invoice is created now. Reuses the customer's licence for the product."""
	try:
		with _once(request_id) as box:
			result = _subscribe(plan, billing_period, site_domain, licence, accept_terms)
			if box is not None:
				box["result"] = result
			return result
	except _Repeat as r:
		return r.result


def _subscribe(plan, billing_period, site_domain, licence, accept_terms):
	customer = _require_customer()
	p = _plan(plan)
	if billing_period not in ("month", "year"):
		_fail(_("Choose monthly or yearly billing."))
	currency = _customer_currency(customer)
	sub_plan = frappe.db.get_value(
		"Abenext Plan Price",
		{
			"parent": p.name,
			"parenttype": "Abenext Product Plan",
			"billing_period": billing_period,
			"currency": currency,
		},
		"subscription_plan",
	)
	if not sub_plan:
		_fail(_("This plan has no {0} price in {1}.").format(_(billing_period + "ly"), currency))

	unpaid = frappe.db.get_value(
		"Sales Invoice",
		{
			"customer": customer,
			"docstatus": 1,
			"is_return": 0,
			"subscription": ["is", "set"],
			"outstanding_amount": [">", 0.005],
		},
		"name",
	)
	if unpaid:
		_fail(_("Please pay invoice {0} first, or contact us about it.").format(unpaid))
	if ai_adapter.is_ai_product(p.product):
		result = ai_adapter.subscribe(p, billing_period, site_domain, licence, accept_terms, sub_plan, customer)
		_invoice_email(result["invoice"])
		return result

	if licence:
		lic, _c = _own_licence(licence)
	else:
		name = frappe.db.get_value(
			"Abenext Product Licence",
			{"customer": customer, "product": p.product, "status": ["!=", "Revoked"]},
		)
		lic = frappe.get_doc("Abenext Product Licence", name) if name else None
	if lic and lic.product != p.product:
		_fail(_("That licence is for another product."))
	if lic and lic.status != "Active":
		_fail(_("This licence is {0}. Contact us.").format(lic.status.lower()))
	if lic and lic.subscription:
		status = frappe.db.get_value("Subscription", lic.subscription, "status")
		if status not in ("Cancelled", "Completed"):
			_fail(_("This licence already has a subscription. Pay its open invoice to renew."))

	site = _clean_domain(site_domain) if site_domain else (lic.site_domain if lic else None)
	if site:
		_check_site_free(p.product, site, lic.name if lic else None)
	terms = _check_terms(accept_terms)

	s = settings()
	_ensure_receivable_account(customer, currency)
	with _as_system():
		sub = _create_subscription(customer, sub_plan, s)

	if lic:
		lic.update({"plan": p.name, "subscription": sub.name, "site_domain": site, **terms})
		lic.flags.ignore_permissions = True
		lic.save()
	else:
		lic = frappe.get_doc(
			{
				"doctype": "Abenext Product Licence",
				"product": p.product,
				"plan": p.name,
				"customer": customer,
				"subscription": sub.name,
				"status": "Active",
				"site_domain": site,
				**terms,
			}
		).insert(ignore_permissions=True)
	invoice = frappe.db.get_value(
		"Sales Invoice", {"subscription": sub.name, "docstatus": 1}, "name", order_by="creation desc"
	)
	record_acceptance("Checkout", "Abenext Product Licence", lic.name, customer)
	_invoice_email(invoice)
	return {"licence": lic.name, "subscription": sub.name, "invoice": invoice}


def _invoice_email(invoice):
	_notify(
		[frappe.session.user],
		_("Your Abenext invoice {0}").format(invoice),
		_(
			"Thank you for subscribing. Your invoice {0} is ready in your account at abenext.com/portal. "
			"Your licence becomes active as soon as the payment is confirmed."
		).format(invoice),
	)


def _ensure_receivable_account(customer, currency):
	"""Invoices in a foreign currency need the customer's receivable account in that currency."""
	company = _company()
	if currency == frappe.get_cached_value("Company", company, "default_currency"):
		return
	account = settings().receivable_account_usd if currency == "USD" else None
	if not account or frappe.db.get_value("Account", account, ["account_currency", "company"]) != (
		currency,
		company,
	):
		frappe.log_error(title=f"Abenext portal: no {currency} receivable account in Abenext Portal Settings")
		_fail(_("Billing in {0} isn't available yet. Please contact us.").format(currency))
	if not frappe.db.exists(
		"Party Account", {"parenttype": "Customer", "parent": customer, "company": company}
	):
		cust = frappe.get_doc("Customer", customer)
		cust.append("accounts", {"company": company, "account": account})
		cust.flags.ignore_permissions = True
		cust.save()


def _create_subscription(customer, sub_plan, s):
	sub = frappe.get_doc(
		{
			"doctype": "Subscription",
			"party_type": "Customer",
			"party": customer,
			"company": _company(),
			"start_date": nowdate(),
			"generate_invoice_at": "Beginning of the current subscription period",
			"days_until_due": cint(s.days_until_due) or 7,
			"submit_invoice": 1,
			"plans": [{"plan": sub_plan, "qty": 1}],
		}
	)
	sub.insert(ignore_permissions=True)
	sub.process(posting_date=nowdate())  # ERPNext would otherwise wait for the nightly run
	return sub


@frappe.whitelist(methods=["POST"])
def cancel_at_period_end(licence):
	lic, _c = _own_licence(licence)
	if not lic.subscription:
		_fail(_("This licence has no subscription."))
	sub = frappe.get_doc("Subscription", lic.subscription)
	if sub.status in ("Cancelled", "Completed"):
		_fail(_("This subscription has already ended."))
	sub.cancel_at_period_end = 1
	with _as_system():
		sub.save()
	return {"ok": True}


# ------------------------------------------------------------------------------------ payments
@frappe.whitelist(methods=["POST"])
def submit_payment_notice(invoice, reference_no, paid_on, amount, note=None):
	"""Tell Abenext a bank transfer was made. Staff check it and record the payment."""
	inv, customer = _own_invoice(invoice)
	if flt(inv.outstanding_amount) <= 0.005:
		_fail(_("This invoice is already paid."))
	if frappe.db.exists("Abenext Payment Notice", {"sales_invoice": inv.name, "status": "Submitted"}):
		_fail(_("We already have your payment details for this invoice and are checking them."))
	reference_no = (reference_no or "").strip()[:140]
	if not reference_no:
		_fail(_("Enter the bank reference or transaction ID."))
	try:
		paid = getdate(paid_on)
	except Exception:
		_fail(_("Enter the payment date."))
	if paid > getdate(nowdate()) or paid < getdate(add_days(nowdate(), -60)):
		_fail(_("Enter the date the payment was made."))
	amount = flt(amount)
	if amount <= 0:
		_fail(_("Enter the amount you paid."))

	notice = frappe.get_doc(
		{
			"doctype": "Abenext Payment Notice",
			"customer": customer,
			"sales_invoice": inv.name,
			"currency": inv.currency,
			"amount": amount,
			"paid_on": paid,
			"reference_no": reference_no,
			"customer_note": (note or "").strip()[:1000],
			"submitted_by": frappe.session.user,
			"status": "Submitted",
		}
	).insert(ignore_permissions=True)

	upload = frappe.request and frappe.request.files.get("proof")
	if upload and upload.filename:
		ext = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
		content = upload.stream.read(PROOF_MAX + 1)
		if ext not in PROOF_TYPES or len(content) > PROOF_MAX:
			frappe.db.rollback()
			_fail(_("Attach a PDF, PNG or JPG up to 5 MB."))
		f = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"payment-{inv.name}.{ext}",
				"attached_to_doctype": "Abenext Payment Notice",
				"attached_to_name": notice.name,
				"attached_to_field": "proof",
				"is_private": 1,
				"content": content,
			}
		).insert(ignore_permissions=True)
		notice.db_set("proof", f.file_url)

	_notify(
		[settings().staff_email],
		_("Payment notice {0}: {1} {2} for {3}").format(notice.name, inv.currency, amount, inv.name),
		_(
			"{0} says they paid invoice {1} on {2}, reference {3}. Check the bank and record the payment from the "
			"payment notice in Desk."
		).format(frappe.db.get_value("Customer", customer, "customer_name"), inv.name, paid, reference_no),
	)
	return {"notice": notice.name}


@frappe.whitelist(methods=["POST"])
def create_payment_entry(notice):
	"""Staff: a draft Payment Entry for the notice's invoice, to check and submit."""
	frappe.only_for(["Accounts Manager", "System Manager"])
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	n = frappe.get_doc("Abenext Payment Notice", notice)
	if n.status != "Submitted":
		frappe.throw(_("This notice is already {0}.").format(n.status.lower()))
	if n.payment_entry and frappe.db.get_value("Payment Entry", n.payment_entry, "docstatus") == 0:
		return n.payment_entry
	inv = frappe.db.get_value(
		"Sales Invoice", n.sales_invoice, ["docstatus", "outstanding_amount"], as_dict=True
	)
	if not inv or inv.docstatus != 1 or inv.outstanding_amount <= 0.005:
		frappe.throw(
			_("Invoice {0} has nothing left to pay. Reject this notice if it's a duplicate.").format(
				n.sales_invoice
			)
		)
	pe = get_payment_entry("Sales Invoice", n.sales_invoice)
	pe.reference_no = n.reference_no
	pe.reference_date = n.paid_on
	mode = settings().mode_of_payment
	if mode:
		pe.mode_of_payment = mode
	pe.remarks = f"Bank transfer reported in payment notice {n.name}."
	pe.insert()
	n.db_set("payment_entry", pe.name)
	return pe.name


@frappe.whitelist(methods=["POST"])
def reject_payment_notice(notice, staff_note):
	frappe.only_for(["Accounts Manager", "System Manager"])
	n = frappe.get_doc("Abenext Payment Notice", notice)
	if n.status != "Submitted":
		frappe.throw(_("This notice is already {0}.").format(n.status.lower()))
	n.db_set({"status": "Rejected", "staff_note": (staff_note or "").strip()[:1000]})
	_notify(
		[n.submitted_by],
		_("We couldn't confirm your payment for {0}").format(n.sales_invoice),
		_(
			"We couldn't match your payment for invoice {0}. {1} You can send the details again from your account at "
			"abenext.com/portal."
		).format(n.sales_invoice, n.staff_note or ""),
	)
	return {"ok": True}


def on_payment_entry(doc, method=None):
	"""Payment Entry hook: confirm or reopen the notice it came from. Never blocks the payment."""
	try:
		for name in frappe.get_all(
			"Abenext Payment Notice", filters={"payment_entry": doc.name}, pluck="name"
		):
			if method == "on_submit":
				frappe.db.set_value("Abenext Payment Notice", name, "status", "Confirmed")
				n = frappe.db.get_value(
					"Abenext Payment Notice", name, ["submitted_by", "sales_invoice"], as_dict=True
				)
				_notify(
					[n.submitted_by],
					_("Payment received for {0}").format(n.sales_invoice),
					_(
						"Thank you. Your payment for invoice {0} is confirmed and your licence is active. You can get an "
						"activation code from your account at abenext.com/portal."
					).format(n.sales_invoice),
				)
			elif method == "on_cancel":
				frappe.db.set_value(
					"Abenext Payment Notice", name, {"status": "Submitted", "payment_entry": None}
				)
	except Exception:
		frappe.log_error(title="Abenext portal: payment notice update failed")


# ---------------------------------------------------------------------------- activation codes
@frappe.whitelist(methods=["POST"])
def get_activation_code(licence, site_domain=None):
	"""A single-use code for the customer's own licence, bound to their site. Shown once."""
	lic, _c = _own_licence(licence)
	state, _reason, _t, _g = licensing.compute_state(lic)
	if state == "read_only" or lic.status != "Active":
		_fail(_("This licence isn't active. Pay the open invoice to activate it."))
	site = _clean_domain(site_domain) if site_domain else lic.site_domain
	if not site and _studio_account(lic):
		# A Studio account binds its licence to its own address when the code is entered in the console.
		return _code(lic, None)
	if not site:
		_fail(_("Enter your site's domain."))
	_check_site_free(lic.product, site, lic.name)
	if not lic.site_domain:
		if lic.extended_until and not lic.subscription:
			_check_trial_site(lic.product, site, lic.name)
		lic.db_set("site_domain", site)
	if (
		lic.installation_id
		and site != lic.site_domain
		and lic.activated_on
		and getdate(lic.activated_on) > getdate(add_days(nowdate(), -SITE_MOVE_DAYS))
	):
		_fail(
			_(
				"This licence was activated on {0} less than {1} days ago. Contact us to move it to another site."
			).format(lic.site_domain, SITE_MOVE_DAYS)
		)
	return _code(lic, site)


@frappe.whitelist(methods=["POST"])
def open_studio_console(licence):
	"""One login (Studio R109): a signed ticket that lets the Studio console sign this customer in, and
	make their account and activate the licence the first time. Good for five minutes, once."""
	import base64
	import hashlib
	import hmac
	import json
	import secrets
	import time
	from urllib.parse import quote, urlsplit

	lic, customer = _own_licence(licence)
	if not _studio_account(lic):
		_fail(_("This licence isn't for the Studio console."))
	secret = frappe.conf.get("studio_handoff_secret") or ""
	console = (settings().get("studio_console_url") or "").strip()
	if len(secret) < 32 or not console.startswith("https://"):
		_fail(_("The Studio console isn't connected to your account yet. Contact us."))
	code = None
	if not lic.installation_id:
		state, _reason, _t, _g = licensing.compute_state(lic)
		if state == "read_only" or lic.status != "Active":
			_fail(_("This licence isn't active. Pay the open invoice to activate it."))
		code = _code(lic, None)["code"]
	user = frappe.session.user
	payload = {
		"v": 1,
		"licence": lic.name,
		"email": user,
		"name": frappe.utils.get_fullname(user),
		"company": frappe.db.get_value("Customer", customer, "customer_name") or "",
		"exp": int(time.time()) + 300,
		"nonce": secrets.token_urlsafe(16),
	}
	if code:
		payload["code"] = code
	raw = (
		base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
		.decode()
		.rstrip("=")
	)
	ticket = raw + "." + hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
	parts = urlsplit(console)
	path = "/api/method/abenext_studio.api.account_login.from_abenext"
	return {"redirect": f"https://{parts.netloc}{path}?t={quote(ticket)}"}


def _studio_account(lic):
	"""A Studio licence for several websites (R104), managed in the Studio console, not on one site."""
	return lic.product == licensing.STUDIO and not lic.get("parent_licence")


def _code(lic, site):
	limit = cint(settings().max_codes_per_day) or 5
	today = frappe.db.count("Abenext Activation Code", {"licence": lic.name, "creation": [">=", nowdate()]})
	if today >= limit:
		_fail(_("You've reached today's limit of {0} activation codes for this licence.").format(limit))
	code = licensing.issue_activation_code(lic.name, bound_site=site)
	return {"code": code, "site_domain": site, "expires_in_hours": 24}
