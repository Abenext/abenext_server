# Copyright (c) 2026, Abenext. All rights reserved.

import re

import frappe
from frappe import _
from frappe.model.document import Document

TOOLS = {
	"tool_bank_rec": "bank_rec",
	"tool_watchdog": "watchdog",
	"tool_collections": "collections",
	"tool_whatsapp": "whatsapp",
	"tool_portal": "portal",
	"tool_engage": "engage",
}


DEFAULT_GRACE_DAYS = 10


def grace_days(license_doc):
	"""Grace days after Valid Till; the same rule for billing and for every product."""
	value = license_doc.get("grace_days")
	return DEFAULT_GRACE_DAYS if value is None or value == "" else max(0, int(value))


def normalize_site(url):
	return (url or "").strip().lower().replace("https://", "").replace("http://", "").rstrip("/")


class AILicense(Document):
	def autoname(self):
		self.license_id = "ABX-" + frappe.generate_hash(length=10).upper()
		self.name = self.license_id

	def validate(self):
		self.site_url = normalize_site(self.site_url)
		if not self.site_url:
			frappe.throw(_("Site URL is required."))
		if frappe.db.exists("AI License", {"site_url": self.site_url, "name": ["!=", self.name]}):
			frappe.throw(_("Another license already exists for {0}.").format(self.site_url))
		if not self.signing_secret:
			self.signing_secret = frappe.generate_hash(length=40)
		self._sync_tools()
		if self.get("tool_engage"):
			if (
				len(self.site_url) > 253
				or "." not in self.site_url
				or ".." in self.site_url
				or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", self.site_url)
			):
				frappe.throw(_("Engage requires the exact customer site domain, without a path or port."))
			if not (self.get("engage_incoming") or self.get("engage_outgoing")):
				frappe.throw(_("Select an Engage calling direction."))
			if (
				not 1 <= int(self.get("engage_daily_calls") or 0) <= 20
				or not 30 <= int(self.get("engage_max_seconds") or 0) <= 90
			):
				frappe.throw(_("Engage limits must be 1-20 calls/day and 30-90 seconds/call."))
		if self.plan and not self.custom_line_limit:
			self.monthly_line_limit = frappe.db.get_value("AI Plan", self.plan, "monthly_line_limit") or 0

	def _sync_tools(self):
		"""The tickboxes decide the module codes. Older licenses with only codes get their boxes ticked once."""
		ticked = [field for field in TOOLS if self.get(field)]
		if not ticked and self.modules:
			codes = [c.strip() for c in self.modules.split(",")]
			for field, code in TOOLS.items():
				self.set(field, 1 if code in codes else 0)
			ticked = [field for field in TOOLS if self.get(field)]
		self.modules = ", ".join(TOOLS[field] for field in ticked)


@frappe.whitelist()
def get_signing_secret(name):
	"""Show the secret once to a System Manager, to enter on the client site."""
	frappe.only_for("System Manager")
	return frappe.get_doc("AI License", name).get_password("signing_secret")
