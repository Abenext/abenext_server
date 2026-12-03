"""Review branch only. Separate Engage approval records; never modifies AI License."""
import re
import frappe
from frappe.model.document import Document
from frappe.utils import get_datetime, now_datetime

class EngageLicense(Document):
    def validate(self):
        frappe.only_for("System Manager")
        if not isinstance(self.site,str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}",self.site) or ".." in self.site or self.site.endswith("."):
            frappe.throw("Use the exact lower-case client site name")
        if not isinstance(self.route_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",self.route_digest):
            frappe.throw("Exact route digest required")
        if self.client_user in ("Administrator","Guest") or not frappe.db.get_value("User",self.client_user,"enabled"):
            frappe.throw("Use a dedicated enabled API user")
        if self.status not in ("Draft","Active","Suspended"):
            frappe.throw("Invalid status")
        if not 1<=self.max_daily_calls<=20 or not 30<=self.max_seconds<=90:
            frappe.throw("Call limits outside accepted bounds")
        if self.status=="Active" and (not (self.incoming or self.outgoing) or get_datetime(self.approved_until)<=now_datetime()):
            frappe.throw("Active approval requires a direction and future expiry")
        if not str(self.approval_note or "").strip():
            frappe.throw("Owner approval reference required")
