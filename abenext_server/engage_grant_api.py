"""Proposed authenticated endpoint. Disabled unless separately approved on central server.
No AI License access, no guest access, no provider request, no billing mutation.
"""
import base64
import datetime as dt
import os
import stat
from pathlib import Path
from zoneinfo import ZoneInfo
import frappe
from frappe.utils import get_datetime, get_system_timezone
from abenext_server.engage_entitlement_draft import sign_draft

def signing_key():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    path=Path(frappe.get_site_path("private","engage-central-signing.key"))
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size!=32:
            raise ValueError("Protected central signing key required")
        return Ed25519PrivateKey.from_private_bytes(stream.read(33))

@frappe.whitelist(methods=["POST"])
def verify(site,route_digest):
    """Only the dedicated authenticated Frappe user bound to the current approval."""
    request=frappe.local.request
    if (type(frappe.conf.get("abenext_engage_grant_api_enabled")) is not int
            or frappe.conf.get("abenext_engage_grant_api_enabled")!=1
            or frappe.session.user in ("Administrator","Guest")
            or request.query_string or request.mimetype!="application/json"
            or not (request.is_secure or request.headers.get("X-Forwarded-Proto")=="https")):
        frappe.throw("Engage grant service unavailable",frappe.PermissionError)
    try:
        row=frappe.db.get_value("Engage License",{"client_user":frappe.session.user,"site":site},
            ["site","route_digest","status","approved_until","incoming","outgoing","max_daily_calls","max_seconds","artifacts"],as_dict=True)
        if not row:raise ValueError("No approval")
        end=get_datetime(row.approved_until)
        if end.tzinfo is None:end=end.replace(tzinfo=ZoneInfo(get_system_timezone()))
        approval={"product":"abenext_engage","site":row.site,"route_digest":row.route_digest,
            "status":row.status,"approved_until":end.isoformat(),
            "directions":[k for k in ("incoming","outgoing") if row.get(k)==1],
            "max_daily_calls":row.max_daily_calls,"max_seconds":row.max_seconds,"artifacts":row.artifacts==1}
        grant,signature=sign_draft(approval,site,route_digest,signing_key(),now=dt.datetime.now(dt.timezone.utc))
        return {"ok":True,"grant":grant,"signature":base64.b64encode(signature).decode("ascii")}
    except Exception:
        frappe.throw("Engage grant refused",frappe.PermissionError)
