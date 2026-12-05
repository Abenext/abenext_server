import datetime as dt
import unittest
from abenext_server.engage_entitlement_draft import build_grant,canonical,sign_draft

class GrantDraftTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime(2026,12,3,tzinfo=dt.timezone.utc)
        self.site="example.invalid"
        self.route="a"*64
        self.approval={"product":"abenext_engage","site":self.site,"route_digest":self.route,
            "status":"Active","approved_until":(self.now+dt.timedelta(days=1)).isoformat(),
            "directions":["outgoing","incoming"],"max_daily_calls":3,"max_seconds":60,"artifacts":False}
    def test_short_expiry_and_bounds(self):
        g=build_grant(self.approval,self.site,self.route,now=self.now)
        self.assertEqual(dt.datetime.fromisoformat(g["expires"]),self.now+dt.timedelta(minutes=5))
        self.assertEqual(g["directions"],["incoming","outgoing"])
        self.assertEqual(g["max_daily_calls"],3)
        self.assertFalse(g["artifacts"])
    def test_no_implicit_ai_or_suspended_approval(self):
        for k,v in (("product","abenext_ai"),("status","Suspended"),("status","Grace"),("max_daily_calls",21),("max_seconds",True),("approved_until",self.now.isoformat())):
            with self.assertRaises(ValueError):
                build_grant({**self.approval,k:v},self.site,self.route,now=self.now)
    def test_wrong_site_and_route(self):
        with self.assertRaises(ValueError):build_grant(self.approval,"other.invalid",self.route,now=self.now)
        with self.assertRaises(ValueError):build_grant(self.approval,self.site,"b"*64,now=self.now)
    def test_signature(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key=Ed25519PrivateKey.generate()
        grant,sig=sign_draft(self.approval,self.site,self.route,key,now=self.now)
        key.public_key().verify(sig,canonical(grant))
        with self.assertRaises(Exception):key.public_key().verify(sig,canonical({**grant,"artifacts":True}))
