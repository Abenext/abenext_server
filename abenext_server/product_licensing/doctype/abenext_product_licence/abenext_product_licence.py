# Copyright (c) 2026, Abenext. All rights reserved.

import frappe
from frappe import _
from frappe.model.document import Document

from abenext_server.product_licensing import licensing


class AbenextProductLicence(Document):
	def validate(self):
		plan_product = frappe.db.get_value("Abenext Product Plan", self.plan, "product")
		if plan_product and plan_product != self.product:
			frappe.throw(_("Plan {0} belongs to another product.").format(self.plan))
		if self.site_domain and self.status != "Revoked":
			other = frappe.db.get_value(
				"Abenext Product Licence",
				{
					"product": self.product,
					"site_domain": self.site_domain,
					"status": ["!=", "Revoked"],
					"name": ["!=", self.name],
				},
			)
			if other:
				frappe.throw(
					_("Site {0} already has licence {1} for this product.").format(self.site_domain, other)
				)

	def on_update(self):
		before = self.get_doc_before_save()
		if before and (before.status, before.on_hold, before.plan, before.get("connect_scope_digests")) != (
			self.status,
			self.on_hold,
			self.plan,
			self.get("connect_scope_digests"),
		):
			# Pausing, suspending, revoking or changing plan revokes older grants.
			licensing.bump_epoch(self.name)
		licensing.refresh_state(self.name)
