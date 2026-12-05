import base64
import datetime as dt
import json
import unittest
from pathlib import Path

# Public synthetic vector only. Private key discarded; never a trust anchor.
VECTOR=json.loads((Path(__file__).parent/"fixtures"/"engage_grant_contract.json").read_text())
NOW=dt.datetime.fromisoformat(VECTOR["message"]["grant"]["not_before"])
GRANT=VECTOR["message"]["grant"]

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from abenext_server.engage_entitlement_draft import build_grant,canonical

class SharedContractTests(unittest.TestCase):
    def approval(self):
        return {"product":GRANT["product"],"site":GRANT["site"],"route_digest":GRANT["route_digest"],
                "status":"Active","approved_until":(NOW+dt.timedelta(days=1)).isoformat(),
                "directions":["outgoing","incoming"],"max_daily_calls":10,"max_seconds":90,"artifacts":True}
    def test_shared_public_vector(self):
        actual=build_grant(self.approval(),GRANT["site"],GRANT["route_digest"],now=NOW)
        self.assertEqual(actual,GRANT)
        key=Ed25519PublicKey.from_public_bytes(base64.b64decode(VECTOR["public_key"]))
        key.verify(base64.b64decode(VECTOR["message"]["signature"]),canonical(actual))
    def test_revoked_and_changed_binding(self):
        for patch in ({"status":"Suspended"},{"site":"other.invalid"},{"route_digest":"b"*64},
                      {"approved_until":NOW.isoformat()}):
            with self.assertRaises(ValueError):
                build_grant({**self.approval(),**patch},GRANT["site"],GRANT["route_digest"],now=NOW)
