"""/studio-admin: a short way from abenext.com to the Studio console's admin screens, for Abenext staff.

The console's address comes from Abenext Portal Settings, so the shortcut keeps working if the address changes.
"""

from urllib.parse import quote, urlsplit

import frappe
from frappe import _

no_cache = 1

PAGES = {"home": "/studio", "customers": "/studio/customers", "templates": "/studio/templates"}


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=" + quote(frappe.request.full_path)
		raise frappe.Redirect
	if "System Manager" not in frappe.get_roles():
		raise frappe.PermissionError(_("Only Abenext staff can open the Studio console from here."))
	console = frappe.db.get_single_value("Abenext Portal Settings", "studio_console_url") or ""
	parts = urlsplit(console)
	if parts.scheme != "https" or not parts.netloc:
		frappe.throw(_("Set the Studio console address in Abenext Portal Settings first."))
	path = PAGES.get(frappe.form_dict.get("to") or "home", PAGES["home"])
	frappe.local.flags.redirect_location = f"https://{parts.netloc}{path}"
	raise frappe.Redirect
