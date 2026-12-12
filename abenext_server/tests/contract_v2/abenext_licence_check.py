"""Reference client checks for Abenext licensing API v2.

Connect, Engage, CRM and Studio use this logic (copied or vendored unchanged) so that every
application signs requests and judges entitlements and grants the same way. Depends only on
`cryptography`. No network calls here: the application does the HTTP request and passes the
reply in.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CLOCK_SKEW = 300  # seconds allowed between client and server clocks


def canonical(obj) -> bytes:
	"""The exact bytes that are signed: sorted keys, no spaces, ASCII only, UTF-8."""
	return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def digest(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scope_digest(kind: str, value: str) -> str:
	"""Digest of a local scope, e.g. scope_digest("company", "Example Trading LLC")."""
	return digest(f"{kind}:{value}")


# ----------------------------------------------------------------------------- outgoing requests
def signed_request(body: dict, licence_id: str, secret: str) -> tuple[bytes, dict]:
	"""Return (raw_body, headers) for an HMAC-signed v2 request. Adds timestamp and nonce if missing."""
	body = dict(body)
	body.setdefault("timestamp", int(time.time()))
	body.setdefault("nonce", secrets.token_urlsafe(18))
	raw = canonical(body)
	headers = {
		"Content-Type": "application/json",
		"X-Abenext-Licence": licence_id,
		"X-Abenext-Product": body["product"],
		"X-Abenext-Signature": hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(),
	}
	return raw, headers


# ------------------------------------------------------------------------------- signed replies
class LicenceCheckError(Exception):
	"""The reply can't be trusted. Treat as 'no valid entitlement/grant'."""


def verify_envelope(envelope: dict, trusted_keys: dict[str, str], expected_type: str) -> dict:
	"""Verify an Ed25519-signed envelope and return its payload.

	trusted_keys maps kid -> base64 public key, shipped with the app release and updated from the
	keys endpoint. A key ID starting with "test-" must never be in a production build.
	"""
	try:
		if envelope.get("alg") != "Ed25519":
			raise LicenceCheckError("Unsupported algorithm.")
		key = trusted_keys.get(envelope.get("kid"))
		if not key:
			raise LicenceCheckError("Unknown signing key.")
		payload = envelope["payload"]
		Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(
			base64.b64decode(envelope["signature"]), canonical(payload)
		)
	except (InvalidSignature, KeyError, TypeError, ValueError) as exc:
		raise LicenceCheckError("Signature verification failed.") from exc
	if payload.get("type") != expected_type or payload.get("version") != 2 or payload.get("iss") != "abenext.com":
		raise LicenceCheckError("Not a v2 %s from abenext.com." % expected_type)
	return payload


@dataclass(frozen=True)
class Installation:
	product: str
	site_domain: str
	installation_id: str


@dataclass(frozen=True)
class LicenceState:
	state: str  # "active", "grace" or "read_only"
	reason: str | None  # why read-only, or None
	needs_refresh: bool  # refresh_after has passed
	renew_reminder: bool  # in grace: show renewal reminders
	revocation_epoch: int


def _same_installation(payload: dict, me: Installation):
	if (payload.get("product"), payload.get("site_domain"), payload.get("installation_id"), payload.get("aud")) != (
		me.product,
		me.site_domain,
		me.installation_id,
		me.installation_id,
	):
		raise LicenceCheckError("Issued for a different product, site or installation.")


def evaluate_entitlement(
	envelope: dict | None, trusted_keys: dict[str, str], me: Installation, now: float | None = None,
	last_seen_issued_at: int = 0,
) -> LicenceState:
	"""Decide what the application may do right now. Works offline from the last stored entitlement.

	Read-only when there is no valid entitlement, it was issued for someone else, the clock went back
	before an entitlement already seen, the offline period ended, or the signed dates say grace is over.
	"""
	now = time.time() if now is None else now
	if not envelope:
		return LicenceState("read_only", "no_entitlement", True, False, 0)
	try:
		p = verify_envelope(envelope, trusted_keys, "entitlement")
		_same_installation(p, me)
	except LicenceCheckError:
		return LicenceState("read_only", "invalid_entitlement", True, False, 0)

	epoch = int(p["revocation_epoch"])
	if now + CLOCK_SKEW < max(int(p["issued_at"]), int(last_seen_issued_at)):
		return LicenceState("read_only", "clock_invalid", True, False, epoch)
	if now > int(p["offline_valid_until"]):
		return LicenceState("read_only", "entitlement_stale", True, False, epoch)
	if p["state"] == "read_only":
		return LicenceState("read_only", p.get("read_only_reason") or "expired", now >= p["refresh_after"], False, epoch)

	today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
	if today > dt.date.fromisoformat(p["grace_until"]):
		return LicenceState("read_only", "expired", True, False, epoch)
	in_grace = today > dt.date.fromisoformat(p["paid_through"])
	return LicenceState("grace" if in_grace else "active", None, now >= p["refresh_after"], in_grace, epoch)


def check_grant(
	envelope: dict, trusted_keys: dict[str, str], me: Installation, *, feature: str, action: str, operation_id: str,
	scope: str, payload: str, current_epoch: int, now: float | None = None,
) -> dict:
	"""Verify a grant immediately before the external action. Raises LicenceCheckError to fail closed."""
	now = time.time() if now is None else now
	p = verify_envelope(envelope, trusted_keys, "grant")
	_same_installation(p, me)
	if (p["feature"], p["action"], p["operation_id"]) != (feature, action, operation_id):
		raise LicenceCheckError("Grant is for a different operation.")
	if p["scope_digest"] != scope or p["payload_digest"] != payload:
		raise LicenceCheckError("Grant scope or payload doesn't match this operation.")
	if not (p["issued_at"] - CLOCK_SKEW <= now <= p["expires_at"]):
		raise LicenceCheckError("Grant expired or not yet valid.")
	if int(p["revocation_epoch"]) < int(current_epoch):
		raise LicenceCheckError("Grant was issued before a revocation.")
	return p
