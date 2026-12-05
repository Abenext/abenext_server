"""Offline draft grant builder for review, not a Frappe endpoint or deployed license issuer.

Existing AI API and licenses remain unchanged. Caller must supply an independently
approved and current entitlement record and central signing key. No provisioned
key, activation, billing mutation, network access, or grant persistence here.
"""
import datetime as dt
import json
import re

def canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")

def build_grant(approval,site,route_digest,*,now):
    if not isinstance(approval,dict) or set(approval)!={"product","site","route_digest","status","approved_until","directions","max_daily_calls","max_seconds","artifacts"}:
        raise ValueError("Separate approved Engage entitlement required")
    if approval["product"]!="abenext_engage" or approval["status"]!="Active":
        raise ValueError("Engage entitlement not active")
    if not isinstance(site,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",site) or ".." in site or site.endswith("."):
        raise ValueError("Invalid site")
    if not isinstance(route_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",route_digest):
        raise ValueError("Invalid route digest")
    if approval["site"]!=site or approval["route_digest"]!=route_digest:
        raise ValueError("Exact approved site and route required")
    if not isinstance(now,dt.datetime) or now.tzinfo is None:
        raise ValueError("Trusted timezone-aware clock required")
    now=now.astimezone(dt.timezone.utc)
    end=dt.datetime.fromisoformat(approval["approved_until"])
    if end.tzinfo is None or end<=now:
        raise ValueError("Approval expired")
    directions=approval["directions"]
    if not isinstance(directions,list) or not directions or any(x not in ("incoming","outgoing") for x in directions) or len(set(directions))!=len(directions):
        raise ValueError("Invalid approved directions")
    for field,lo,hi in (("max_daily_calls",1,20),("max_seconds",30,90)):
        if type(approval[field]) is not int or not lo<=approval[field]<=hi:
            raise ValueError("Invalid approved limits")
    if type(approval["artifacts"]) is not bool:
        raise ValueError("Explicit artifact approval required")
    # Proposed short-lived grants. Renewal/revocation still needs approved service.
    expiry=min(end,now+dt.timedelta(minutes=5))
    return {"product":"abenext_engage","site":site,"route_digest":route_digest,
            "not_before":now.isoformat(),"expires":expiry.isoformat(),
            "directions":sorted(directions),"max_daily_calls":approval["max_daily_calls"],
            "max_seconds":approval["max_seconds"],"artifacts":approval["artifacts"]}

def sign_draft(approval,site,route_digest,signer,*,now):
    """Pure injected signer, intended only for isolated synthetic review tests."""
    grant=build_grant(approval,site,route_digest,now=now)
    signature=signer.sign(canonical(grant))
    if not isinstance(signature,bytes) or len(signature)!=64:
        raise ValueError("Expected Ed25519 signature")
    return grant,signature
