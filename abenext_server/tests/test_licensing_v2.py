# Copyright (c) 2026, Abenext. All rights reserved.
"""Licensing API v2: the acceptance tests listed in the contract (section 12).

Server replies are checked with the contract's own reference client code and, when jsonschema is
installed, against the contract's JSON schemas (both copied unchanged into tests/contract_v2).
"""

import base64
import hashlib
import json
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, now_datetime, nowdate

from abenext_server import api_v2
from abenext_server.product_licensing import licensing
from abenext_server.tests.contract_v2 import abenext_licence_check as ref

SITE = "client-v2.example.com"
PRODUCT = "abenext_engage"
PLAN = "engage-test"

try:
	import pathlib

	from jsonschema import Draft202012Validator
	from referencing import Registry, Resource

	_DIR = pathlib.Path(__file__).parent / "contract_v2" / "schemas"
	_SCHEMAS = {p.name: json.loads(p.read_text()) for p in _DIR.glob("*.schema.json")}
	_REG = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in _SCHEMAS.values())
except ImportError:  # schema checks are skipped where jsonschema isn't installed
	_SCHEMAS = None


def assert_schema(case, name, instance):
	if _SCHEMAS is None:
		return
	errors = list(Draft202012Validator(_SCHEMAS[f"{name}.schema.json"], registry=_REG).iter_errors(instance))
	case.assertEqual([e.message for e in errors], [], name)


# ------------------------------------------------------------------------------------- harness
def make_key(kid):
	key = Ed25519PrivateKey.generate()
	private = base64.b64encode(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode()
	public = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
	keys = dict(frappe.conf.get(licensing.KEY_CONFIG) or {})
	keys[kid] = private
	frappe.local.conf[licensing.KEY_CONFIG] = keys
	for old in frappe.get_all("Abenext Signing Key", filters={"status": "Active"}, pluck="name"):
		frappe.db.set_value("Abenext Signing Key", old, "status", "Retiring")
	frappe.get_doc(
		{
			"doctype": "Abenext Signing Key",
			"kid": kid,
			"status": "Active",
			"public_key": public,
			"not_before": now_datetime(),
		}
	).insert(ignore_permissions=True)
	return public


def call(fn, body=None, *, raw=None, headers=None, method="POST"):
	raw = raw if raw is not None else (ref.canonical(body) if body is not None else b"")
	frappe.local.request = SimpleNamespace(get_data=lambda: raw, headers=headers or {}, method=method)
	frappe.local.request_ip = "203.0.113.7"
	frappe.local.response = frappe._dict()
	reply = fn()
	return reply, frappe.local.response.get("http_status_code", 200)


class Client:
	"""A product installation using the contract's reference client code."""

	def __init__(self, case, site=SITE, product=PRODUCT):
		self.case, self.site, self.product = case, site, product
		self.installation_id = str(uuid.uuid4())
		self.licence_id = self.secret = None
		self.keys = {k["kid"]: k["public_key"] for k in licensing.public_keys()}
		self.entitlement = None

	@property
	def me(self):
		return ref.Installation(self.product, self.site, self.installation_id)

	def body(self, **fields):
		return {
			"product": self.product,
			"site_domain": self.site,
			"installation_id": self.installation_id,
			"timestamp": int(time.time()),
			"nonce": uuid.uuid4().hex,
			**fields,
		}

	def activate(self, code, **override):
		body = self.body(activation_code=code, app_version="1.0.0", frappe_version="15.130.1", **override)
		reply, status = call(api_v2.activate, body)
		if status == 200:
			self.licence_id, self.secret = reply["licence_id"], reply["signing_secret"]
			self.keys.update({k["kid"]: k["public_key"] for k in reply["keys"]})
			self.entitlement = reply["entitlement"]
		return reply, status

	def signed(self, fn, body, secret=None, licence=None, product_header=None):
		raw, headers = ref.signed_request(body, licence or self.licence_id, secret or self.secret)
		if product_header:
			headers["X-Abenext-Product"] = product_header
		return call(fn, raw=raw, headers=headers)

	def refresh(self):
		reply, status = self.signed(api_v2.entitlement, self.body(app_version="1.0.0"))
		if status == 200:
			self.entitlement = reply["entitlement"]
		return reply, status

	def state(self, now=None):
		return ref.evaluate_entitlement(self.entitlement, self.keys, self.me, now=now)

	def grant(
		self,
		operation_id=None,
		payload="{}",
		scope="company:Example Trading LLC",
		units=300,
		feature="engage.calls_outgoing",
		action="call",
	):
		body = self.body(
			feature=feature,
			action=action,
			operation_id=operation_id or "op-" + uuid.uuid4().hex,
			scope_digest=hashlib.sha256(scope.encode()).hexdigest(),
			payload_digest=hashlib.sha256(payload.encode()).hexdigest(),
			meter="telephony.seconds",
			units=units,
		)
		if feature != "engage.calls_outgoing":
			body.pop("meter")
			body.pop("units")
		return self.signed(api_v2.grant, body)

	def settle(self, grant_env, outcome, units_used=None):
		p = grant_env["payload"]
		body = self.body(grant_id=p["grant_id"], operation_id=p["operation_id"], outcome=outcome)
		if units_used is not None:
			body["units_used"] = units_used
		return self.signed(api_v2.settle, body)


def meter_used(licence):
	return (
		frappe.db.get_value(
			"Abenext Usage Meter", {"meter_key": f"{licence}|telephony.seconds|{nowdate()[:7]}"}, "used"
		)
		or 0
	)


class V2Case(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		licensing.ensure_products()
		product = frappe.get_doc("Abenext Product", PRODUCT)
		product.features = []
		product.append(
			"features",
			{"feature_id": "engage.calls_outgoing", "actions": "call", "meter": "telephony.seconds"},
		)
		product.append("features", {"feature_id": "engage.recordings", "actions": "read"})
		product.save(ignore_permissions=True)
		if not frappe.db.exists("Abenext Product Plan", PLAN):
			frappe.get_doc(
				{
					"doctype": "Abenext Product Plan",
					"plan_id": PLAN,
					"plan_name": "Engage test",
					"product": PRODUCT,
					"price": 5000,
					"billing_period": "month",
					"show_in_catalogue": 1,
					"usage": [{"meter": "telephony.seconds", "included": 1000}],
				}
			).insert(ignore_permissions=True)
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		for dt in (
			"Abenext Usage Reservation",
			"Abenext Usage Meter",
			"Abenext Activation Code",
			"Abenext Product Licence",
			"Abenext Signing Key",
		):
			frappe.db.delete(dt)
		self.conf = patch.dict(frappe.local.conf, {licensing.KEY_CONFIG: {}})
		self.conf.start()
		make_key("prod-test-1")
		self.lic = frappe.get_doc(
			{
				"doctype": "Abenext Product Licence",
				"product": PRODUCT,
				"plan": PLAN,
				"customer": None,
				"extended_until": add_days(nowdate(), 30),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.client = Client(self)

	def tearDown(self):
		self.conf.stop()

	def code(self, licence=None, bound_site=None):
		"""Create an activation code and commit it, as the Desk request that creates it would."""
		code = licensing.create_activation_code(licence or self.lic.name, bound_site=bound_site)
		frappe.db.commit()
		return code

	def activated(self):
		reply, status = self.client.activate(self.code())
		self.assertEqual(status, 200, reply)
		return reply


# --------------------------------------------------------------------------------- activation
class TestActivation(V2Case):
	def test_activation_returns_credentials_and_a_valid_entitlement(self):
		reply = self.activated()
		assert_schema(self, "activate-response", reply)
		assert_schema(self, "entitlement-payload", reply["entitlement"]["payload"])
		self.assertEqual(self.client.state().state, "active")
		lic = frappe.get_doc("Abenext Product Licence", self.lic.name)
		self.assertEqual((lic.site_domain, lic.installation_id), (SITE, self.client.installation_id))
		self.assertEqual(lic.get_password("signing_secret"), reply["signing_secret"])

	def test_code_is_single_use(self):
		code = self.code()
		self.assertEqual(self.client.activate(code)[1], 200)
		reply, status = Client(self).activate(code)
		self.assertEqual((status, reply["error"]["code"]), (404, "ACTIVATION_CODE_INVALID"))

	def test_expired_wrong_product_and_bound_site(self):
		code = self.code()
		frappe.db.set_value(
			"Abenext Activation Code",
			{"code_hint": code[-4:]},
			"expires_at",
			add_to_date(now_datetime(), hours=-1),
		)
		frappe.db.commit()
		_reply, status = self.client.activate(code)
		self.assertEqual(status, 404)
		self.assertIsNone(
			frappe.db.get_value("Abenext Activation Code", {"code_hint": code[-4:]}, "used_at"), "not spent"
		)
		code = self.code()
		self.assertEqual(
			self.client.activate(code.replace("ENGA", "CONN"), product="abenext_connect")[1], 404
		)
		code = self.code(bound_site="other.example.com")
		self.assertEqual(self.client.activate(code)[1], 404)
		self.assertIsNotNone(frappe.db.get_value("Abenext Activation Code", {"code_hint": code[-4:]}, "name"))

	def test_one_licence_per_product_per_site(self):
		self.activated()
		second = frappe.get_doc(
			{
				"doctype": "Abenext Product Licence",
				"product": PRODUCT,
				"plan": PLAN,
				"extended_until": add_days(nowdate(), 30),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		reply, status = Client(self).activate(self.code(second.name))
		self.assertEqual((status, reply["error"]["code"]), (403, "SITE_MISMATCH"))

	def test_bad_code_format_is_a_schema_error(self):
		reply, status = self.client.activate("ABX-ENGA-LLLL-0000-0000")
		self.assertEqual((status, reply["error"]["code"]), (400, "INVALID_REQUEST"))
		assert_schema(self, "error-response", reply)


# ------------------------------------------------------------------------- signing and tenancy
class TestSignedRequests(V2Case):
	def setUp(self):
		super().setUp()
		self.activated()

	def test_refresh(self):
		reply, status = self.client.refresh()
		self.assertEqual(status, 200)
		assert_schema(self, "entitlement-response", reply)

	def test_authentication_failures(self):
		body = self.client.body(app_version="1.0.0")
		self.assertEqual(
			self.client.signed(api_v2.entitlement, body, secret="wrong")[0]["error"]["code"], "BAD_SIGNATURE"
		)
		self.assertEqual(
			self.client.signed(api_v2.entitlement, body, licence="ABX-LIC-9999999999")[0]["error"]["code"],
			"UNKNOWN_LICENCE",
		)
		reply, status = call(api_v2.entitlement, body)
		self.assertEqual((status, reply["error"]["code"]), (401, "UNSIGNED"))

	def test_replay_and_stale_timestamp(self):
		body = self.client.body(app_version="1.0.0")
		self.assertEqual(self.client.signed(api_v2.entitlement, body)[1], 200)
		self.assertEqual(self.client.signed(api_v2.entitlement, body)[0]["error"]["code"], "REPLAYED_NONCE")
		old = self.client.body(app_version="1.0.0", timestamp=int(time.time()) - 3600)
		self.assertEqual(self.client.signed(api_v2.entitlement, old)[0]["error"]["code"], "STALE_TIMESTAMP")

	def test_schema_rejection(self):
		body = self.client.body(app_version="1.0.0", extra="x")
		reply, status = self.client.signed(api_v2.entitlement, body)
		self.assertEqual((status, reply["error"]["code"]), (400, "INVALID_REQUEST"))

	def test_tenant_swap(self):
		for override, code in (
			({"site_domain": "other.example.com"}, "SITE_MISMATCH"),
			({"installation_id": str(uuid.uuid4())}, "INSTALLATION_MISMATCH"),
			({"product": "abenext_connect"}, "PRODUCT_MISMATCH"),
		):
			reply, status = self.client.signed(
				api_v2.entitlement, self.client.body(app_version="1.0.0", **override)
			)
			self.assertEqual((status, reply["error"]["code"]), (403, code), override)
		reply, status = self.client.signed(
			api_v2.entitlement, self.client.body(app_version="1.0.0"), product_header="abenext_connect"
		)
		self.assertEqual(reply["error"]["code"], "PRODUCT_MISMATCH")


# ---------------------------------------------------------------------------------- lifecycle
class TestLifecycle(V2Case):
	def setUp(self):
		super().setUp()
		self.activated()

	def set(self, **values):
		doc = frappe.get_doc("Abenext Product Licence", self.lic.name)
		doc.update(values)
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		self.client.refresh()
		return self.client.state()

	def test_grace_then_read_only_then_renewal_restores(self):
		self.assertEqual(self.set(extended_until=add_days(nowdate(), -3)).state, "grace")
		st = self.set(extended_until=add_days(nowdate(), -11))
		self.assertEqual((st.state, st.reason), ("read_only", "expired"))
		self.assertEqual(self.set(extended_until=add_days(nowdate(), 30)).state, "active")

	def test_pause_is_read_only_and_raises_the_epoch(self):
		before = self.client.state().revocation_epoch
		st = self.set(on_hold=1, hold_reason="Chargeback")
		self.assertEqual((st.state, st.reason), ("read_only", "paused"))
		self.assertGreater(st.revocation_epoch, before)
		self.assertNotIn("Chargeback", json.dumps(self.client.entitlement))
		self.assertEqual(self.set(on_hold=0).state, "active")

	def test_read_only_refuses_grants_and_returns_the_entitlement(self):
		self.set(status="Suspended")
		reply, status = self.client.grant()
		self.assertEqual((status, reply["error"]["code"]), (402, "LICENCE_READ_ONLY"))
		assert_schema(self, "error-response", reply)
		self.client.entitlement = reply["entitlement"]
		self.assertEqual(self.client.state().reason, "suspended")


# --------------------------------------------------------------------------- grants and usage
class TestGrants(V2Case):
	def setUp(self):
		super().setUp()
		self.activated()

	def check(self, env, op, scope="company:Example Trading LLC", payload="{}"):
		return ref.check_grant(
			env,
			self.client.keys,
			self.client.me,
			feature=env["payload"]["feature"],
			action=env["payload"]["action"],
			operation_id=op,
			scope=hashlib.sha256(scope.encode()).hexdigest(),
			payload=hashlib.sha256(payload.encode()).hexdigest(),
			current_epoch=self.client.state().revocation_epoch,
		)

	def test_grant_verifies_and_reserves(self):
		reply, status = self.client.grant(operation_id="call-000000001")
		self.assertEqual(status, 200, reply)
		assert_schema(self, "grant-response", reply)
		assert_schema(self, "grant-payload", reply["grant"]["payload"])
		self.assertEqual(self.check(reply["grant"], "call-000000001")["units"], 300)
		self.assertEqual(meter_used(self.lic.name), 300)

	def test_same_operation_same_grant_and_changed_payload_conflicts(self):
		first = self.client.grant(operation_id="call-000000002")[0]["grant"]
		again = self.client.grant(operation_id="call-000000002")[0]["grant"]
		self.assertEqual(first["payload"]["grant_id"], again["payload"]["grant_id"])
		self.assertEqual(meter_used(self.lic.name), 300, "reserved once")
		reply, status = self.client.grant(operation_id="call-000000002", payload='{"to":"other"}')
		self.assertEqual((status, reply["error"]["code"]), (409, "OPERATION_CONFLICT"))
		reply, status = self.client.grant(operation_id="call-000000002", scope="company:Other LLC")
		self.assertEqual(reply["error"]["code"], "OPERATION_CONFLICT")

	def test_unknown_feature_action_and_unmetered_feature(self):
		self.assertEqual(self.client.grant(feature="engage.nothing")[0]["error"]["code"], "UNKNOWN_FEATURE")
		self.assertEqual(
			self.client.grant(feature="engage.recordings", action="send")[0]["error"]["code"],
			"INVALID_ACTION",
		)
		reply, status = self.client.grant(feature="engage.recordings", action="read")
		self.assertEqual((status, reply["grant"]["payload"]["units"]), (200, 0))

	def test_quota_edge_with_parallel_requests(self):
		"""Five parallel 300-unit grants against 1000 included: exactly three succeed."""
		results = []
		site = frappe.local.site
		conf_keys = dict(frappe.local.conf[licensing.KEY_CONFIG])
		bodies = []
		for i in range(5):
			body = self.client.body(
				feature="engage.calls_outgoing",
				action="call",
				operation_id=f"race-{i:08d}",
				scope_digest="a" * 64,
				payload_digest="b" * 64,
				meter="telephony.seconds",
				units=300,
			)
			bodies.append(ref.signed_request(body, self.client.licence_id, self.client.secret))

		def worker(raw, headers):
			frappe.init(site=site)
			frappe.connect()
			frappe.local.conf[licensing.KEY_CONFIG] = conf_keys
			try:
				reply, status = call(api_v2.grant, raw=raw, headers=headers)
				results.append(status if status != 402 else reply["error"]["code"])
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=worker, args=b) for b in bodies]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		self.assertEqual(
			sorted(map(str, results)), ["200", "200", "200", "QUOTA_EXHAUSTED", "QUOTA_EXHAUSTED"]
		)
		frappe.db.rollback()
		self.assertEqual(meter_used(self.lic.name), 900)

	def test_settle_used_unused_unknown_and_idempotency(self):
		used = self.client.grant()[0]["grant"]
		reply, status = self.client.settle(used, "used", 187)
		self.assertEqual((status, reply["reservation"], reply["units_charged"]), (200, "settled", 187))
		assert_schema(self, "settle-response", reply)
		self.assertEqual(meter_used(self.lic.name), 187, "unused part given back")
		self.assertEqual(self.client.settle(used, "used", 187)[0]["units_charged"], 187, "same reply again")
		self.assertEqual(self.client.settle(used, "unused")[0]["error"]["code"], "GRANT_ALREADY_SETTLED")

		unused = self.client.grant()[0]["grant"]
		self.assertEqual(self.client.settle(unused, "unused")[0]["reservation"], "released")
		self.assertEqual(meter_used(self.lic.name), 187)

		lost = self.client.grant()[0]["grant"]
		self.assertEqual(self.client.settle(lost, "unknown")[0]["reservation"], "held_for_reconciliation")
		self.assertEqual(meter_used(self.lic.name), 487, "an unknown outcome keeps its reservation")

	def test_unsettled_grants_become_held(self):
		g = self.client.grant()[0]["grant"]
		frappe.db.set_value(
			"Abenext Usage Reservation",
			{"grant_id": g["payload"]["grant_id"]},
			"expires_at",
			add_to_date(now_datetime(), hours=-25),
		)
		licensing.expire_unsettled_grants()
		self.assertEqual(
			frappe.db.get_value(
				"Abenext Usage Reservation", {"grant_id": g["payload"]["grant_id"]}, "status"
			),
			"Held",
		)

	def test_revocation_during_dispatch(self):
		"""A grant issued before a pause is refused by the client once it has seen the newer entitlement."""
		g = self.client.grant(operation_id="call-000000099")[0]["grant"]
		doc = frappe.get_doc("Abenext Product Licence", self.lic.name)
		doc.on_hold = 1
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		self.client.refresh()
		with self.assertRaises(ref.LicenceCheckError):
			self.check(g, "call-000000099")
		self.assertEqual(self.client.grant()[0]["error"]["code"], "LICENCE_READ_ONLY")


# ----------------------------------------------------------------------- keys and catalogue
class TestKeysAndCatalogue(V2Case):
	def test_key_rotation(self):
		self.activated()
		old_entitlement = self.client.entitlement
		make_key("prod-test-2")
		frappe.db.commit()
		listed = {k["kid"]: k["status"] for k in call(api_v2.keys, method="GET")[0]["keys"]}
		self.assertEqual(listed, {"prod-test-2": "active", "prod-test-1": "retiring"})
		self.client.keys.update({k["kid"]: k["public_key"] for k in licensing.public_keys()})
		self.client.refresh()
		self.assertEqual(self.client.entitlement["kid"], "prod-test-2")
		self.client.entitlement = old_entitlement
		self.assertEqual(
			self.client.state().state, "active", "the retiring key still verifies older entitlements"
		)
		assert_schema(self, "keys-response", call(api_v2.keys, method="GET")[0])

	def test_catalogue_is_public_and_has_no_customer_data(self):
		self.activated()
		reply, status = call(api_v2.catalogue, method="GET")
		self.assertEqual(status, 200)
		assert_schema(self, "catalogue-response", reply)
		engage = next(p for p in reply["products"] if p["product"] == PRODUCT)
		self.assertEqual(engage["plans"][0]["included_usage"], {"telephony.seconds": 1000})
		text = json.dumps(reply)
		for secret in (SITE, self.client.licence_id, self.client.installation_id):
			self.assertNotIn(secret, text)

	def test_no_signing_key_is_an_internal_error_not_a_crash(self):
		code = self.code()
		frappe.db.delete("Abenext Signing Key")
		frappe.db.commit()
		reply, status = self.client.activate(code)
		self.assertEqual((status, reply["error"]["code"]), (500, "INTERNAL"))


class TestRegistrySync(V2Case):
	def test_sync_loads_only_approved_features_and_is_repeatable(self):
		from abenext_server.product_licensing import registry

		report = registry.sync()
		connect = {r.feature_id: r for r in frappe.get_doc("Abenext Product", "abenext_connect").features}
		self.assertIn("connect.whatsapp.send", connect)
		self.assertEqual(connect["connect.whatsapp.send"].meter, "messages.count")
		self.assertNotIn("connect.whatsapp.public_faq_draft", connect, "proposed entries are not loaded")
		self.assertNotIn("call", connect["connect.voice"].actions)
		engage = {r.feature_id for r in frappe.get_doc("Abenext Product", "abenext_engage").features}
		self.assertIn("engage.calls_outgoing", engage)
		self.assertEqual(report["abenext_crm"]["features"], 0)
		again = registry.sync()
		self.assertTrue(all(not (v["added"] or v["removed"] or v["changed"]) for v in again.values()))

	def test_integration_licence_activates_and_grants(self):
		from abenext_server.product_licensing import registry

		registry.sync()
		site = "engage-integration.example.com"
		out = registry.create_integration_licence("abenext_engage", site)
		self.assertTrue(out["activation_code"].startswith("ABX-ENGA-"))
		self.assertEqual(frappe.db.get_value("Abenext Product Licence", out["licence"], "customer"), None)
		client = Client(self, site=site)
		reply, status = client.activate(out["activation_code"])
		self.assertEqual(status, 200, reply)
		reply, status = client.grant(feature="engage.calls_outgoing", action="call", units=60)
		self.assertEqual(status, 200, reply)
		again = registry.create_integration_licence("abenext_engage", site)
		self.assertEqual(again["licence"], out["licence"], "same test licence, new code")
		frappe.db.set_value("Abenext Product Licence", self.lic.name, "site_domain", "real-customer.example.com")
		with self.assertRaises(frappe.ValidationError):
			registry.create_integration_licence("abenext_engage", "real-customer.example.com")


# ----------------------------------------------------------------- Studio: one licence, several websites
STUDIO_PLAN = "studio-five-test"


class StudioCase(V2Case):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for plan_id, limit in ((STUDIO_PLAN, 5), ("studio-two-test", 2), ("studio-unlimited-test", 0)):
			if not frappe.db.exists("Abenext Product Plan", plan_id):
				frappe.get_doc(
					{
						"doctype": "Abenext Product Plan",
						"plan_id": plan_id,
						"plan_name": plan_id,
						"product": licensing.STUDIO,
						"price": 1000,
						"billing_period": "month",
						"site_limit": limit,
						"storage_mb": 2048,
					}
				).insert(ignore_permissions=True)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.agency = frappe.get_doc(
			{
				"doctype": "Abenext Product Licence",
				"product": licensing.STUDIO,
				"plan": "studio-two-test",
				"extended_until": add_days(nowdate(), 30),
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.house = Client(self, site="pixel.agencies.sites.example.com", product=licensing.STUDIO)
		reply, status = self.house.activate(self.code(self.agency.name))
		self.assertEqual(status, 200, reply)

	def ask(self, domain):
		return self.house.signed(api_v2.site_code, self.house.body(website_domain=domain))


class TestStudioWebsites(StudioCase):
	def test_codes_up_to_the_plan_limit_then_refused(self):
		one, s1 = self.ask("alpha.sites.example.com")
		self.assertEqual(s1, 200, one)
		self.assertEqual((one["site_limit"], one["sites_used"], one["storage_mb"]), (2, 1, 2048))
		self.assertTrue(one["activation_code"].startswith("ABX-STUD-"))
		two, _ = self.ask("beta.sites.example.com")
		self.assertEqual(two["sites_used"], 2)
		three, s3 = self.ask("gamma.sites.example.com")
		self.assertEqual((s3, three["error"]["code"]), (402, "SITE_LIMIT_REACHED"))

	def test_asking_again_for_the_same_website_uses_no_second_place(self):
		first, _ = self.ask("alpha.sites.example.com")
		again, status = self.ask("alpha.sites.example.com")
		self.assertEqual((status, again["sites_used"]), (200, 1))
		site = Client(self, site="alpha.sites.example.com", product=licensing.STUDIO)
		reply, status = site.activate(first["activation_code"])
		self.assertEqual((status, reply["error"]["code"]), (404, "ACTIVATION_CODE_INVALID"), "the older code stopped working")
		reply, status = site.activate(again["activation_code"])
		self.assertEqual(status, 200, reply)

	def test_website_activates_only_on_its_address_and_follows_the_software_house(self):
		got, _ = self.ask("alpha.sites.example.com")
		wrong = Client(self, site="other.example.com", product=licensing.STUDIO)
		self.assertEqual(wrong.activate(got["activation_code"])[1], 404)
		site = Client(self, site="alpha.sites.example.com", product=licensing.STUDIO)
		self.assertEqual(site.activate(got["activation_code"])[1], 200)
		self.assertEqual(site.state().state, "active")
		frappe.db.set_value("Abenext Product Licence", self.agency.name, "on_hold", 1)
		frappe.db.commit()
		reply, status = site.refresh()
		self.assertEqual(status, 200, reply)
		self.assertEqual((site.state().state, site.state().reason), ("read_only", "paused"))
		frappe.db.set_value("Abenext Product Licence", self.agency.name, {"on_hold": 0, "extended_until": add_days(nowdate(), -40)})
		frappe.db.commit()
		site.refresh()
		self.assertEqual((site.state().state, site.state().reason), ("read_only", "expired"))
		frappe.db.set_value("Abenext Product Licence", self.agency.name, "extended_until", add_days(nowdate(), 30))
		frappe.db.commit()
		site.refresh()
		self.assertEqual(site.state().state, "active", "renewing the software house's licence restores its websites")

	def test_release_frees_a_place_and_makes_the_website_view_only(self):
		got, _ = self.ask("alpha.sites.example.com")
		self.ask("beta.sites.example.com")
		site = Client(self, site="alpha.sites.example.com", product=licensing.STUDIO)
		site.activate(got["activation_code"])
		reply, status = self.house.signed(api_v2.release_site, self.house.body(website_domain="alpha.sites.example.com"))
		self.assertEqual((status, reply["released"], reply["sites_used"]), (200, True, 1))
		site.refresh()
		self.assertEqual((site.state().state, site.state().reason), ("read_only", "revoked"))
		self.assertEqual(self.ask("gamma.sites.example.com")[1], 200, "the freed place can be used again")

	def test_list_override_unlimited_and_read_only(self):
		self.ask("alpha.sites.example.com")
		reply, status = self.house.signed(api_v2.websites, self.house.body())
		self.assertEqual(status, 200, reply)
		self.assertEqual([(w["website_domain"], w["activated"]) for w in reply["websites"]], [("alpha.sites.example.com", False)])
		frappe.db.set_value("Abenext Product Licence", self.agency.name, {"plan": "studio-unlimited-test", "site_limit_override": 3})
		frappe.db.commit()
		for name in ("beta", "gamma"):
			self.assertEqual(self.ask(f"{name}.sites.example.com")[1], 200)
		self.assertEqual(self.ask("delta.sites.example.com")[0]["error"]["code"], "SITE_LIMIT_REACHED", "the fair-use cap")
		frappe.db.set_value("Abenext Product Licence", self.agency.name, "site_limit_override", 0)
		frappe.db.commit()
		self.assertIsNone(self.ask("delta.sites.example.com")[0]["site_limit"], "unlimited")
		frappe.db.set_value("Abenext Product Licence", self.agency.name, "extended_until", add_days(nowdate(), -40))
		frappe.db.commit()
		self.assertEqual(self.ask("epsilon.sites.example.com")[0]["error"]["code"], "LICENCE_READ_ONLY")

	def test_only_a_software_house_licence_may_ask_and_addresses_stay_unique(self):
		got, _ = self.ask("alpha.sites.example.com")
		site = Client(self, site="alpha.sites.example.com", product=licensing.STUDIO)
		site.activate(got["activation_code"])
		reply, status = site.signed(api_v2.site_code, site.body(website_domain="x.sites.example.com"))
		self.assertEqual((status, reply["error"]["code"]), (403, "NOT_ALLOWED"), "a website can't make websites")
		other = frappe.get_doc(
			{"doctype": "Abenext Product Licence", "product": licensing.STUDIO, "plan": STUDIO_PLAN, "extended_until": add_days(nowdate(), 30)}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		second = Client(self, site="second.agencies.sites.example.com", product=licensing.STUDIO)
		second.activate(self.code(other.name))
		reply, status = second.signed(api_v2.site_code, second.body(website_domain="alpha.sites.example.com"))
		self.assertEqual((status, reply["error"]["code"]), (403, "SITE_MISMATCH"))
		reply, status = self.client.activate(self.code())
		self.assertEqual(status, 200)
		reply, status = self.client.signed(api_v2.site_code, self.client.body(website_domain="y.sites.example.com"))
		self.assertEqual(reply["error"]["code"], "NOT_ALLOWED", "Engage licences have no websites")

	def test_portal_code_for_a_studio_account_needs_no_site(self):
		from unittest.mock import patch

		from abenext_server.customer_portal import portal

		lic = frappe.get_doc("Abenext Product Licence", self.agency.name)
		lic.db_set("site_domain", None)
		with patch.object(portal, "_own_licence", return_value=(lic, None)):
			got = portal.get_activation_code(lic.name)
		self.assertTrue(got["code"].startswith("ABX-STUD-"))
		self.assertIsNone(got["site_domain"], "the console binds it to the account's address")
		self.assertIsNone(frappe.db.get_value("Abenext Product Licence", lic.name, "site_domain"))
		console = Client(self, site="pixel.accounts.sites.example.com", product=licensing.STUDIO)
		self.assertEqual(console.activate(got["code"])[1], 200)

	def test_open_studio_console_signs_a_ticket_with_a_fresh_code_the_first_time(self):
		import base64
		import hashlib
		import hmac
		import json
		from unittest.mock import patch
		from urllib.parse import parse_qs, urlsplit

		from abenext_server.customer_portal import portal

		secret = "k" * 48
		lic = frappe.get_doc("Abenext Product Licence", self.agency.name)
		lic.db_set({"site_domain": None, "installation_id": None})
		s = frappe.get_single("Abenext Portal Settings")
		s.db_set("studio_console_url", "https://start.sites.example.com/studio-account")
		frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")
		try:
			own = patch.object(
				portal,
				"_own_licence",
				return_value=(frappe.get_doc("Abenext Product Licence", lic.name), None),
			)
			with own:
				with (
					patch.dict(frappe.local.conf, {"studio_handoff_secret": ""}),
					self.assertRaises(portal.PortalError),
				):
					portal.open_studio_console(lic.name)
				with patch.dict(frappe.local.conf, {"studio_handoff_secret": secret}):
					out = portal.open_studio_console(lic.name)
					self.assertTrue(portal._studio_websites(lic)["studio_handoff"])
			url = urlsplit(out["redirect"])
			self.assertEqual(
				(url.scheme, url.netloc, url.path),
				(
					"https",
					"start.sites.example.com",
					"/api/method/abenext_studio.api.account_login.from_abenext",
				),
			)
			raw, sig = parse_qs(url.query)["t"][0].split(".")
			self.assertEqual(sig, hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest())
			data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
			self.assertEqual((data["v"], data["licence"], data["email"]), (1, lic.name, frappe.session.user))
			self.assertTrue(data["code"].startswith("ABX-STUD-"))
			console = Client(self, site="pixel.accounts.sites.example.com", product=licensing.STUDIO)
			self.assertEqual(
				console.activate(data["code"])[1], 200, "the code in the ticket activates the account"
			)
			own = patch.object(
				portal,
				"_own_licence",
				return_value=(frappe.get_doc("Abenext Product Licence", lic.name), None),
			)
			with own, patch.dict(frappe.local.conf, {"studio_handoff_secret": secret}):
				again = portal.open_studio_console(lic.name)
			raw = parse_qs(urlsplit(again["redirect"]).query)["t"][0].split(".")[0]
			data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
			self.assertNotIn("code", data, "no new code once activated")
		finally:
			s.db_set("studio_console_url", None)

	def test_portal_shows_the_count_and_the_console_not_each_website(self):
		from abenext_server.customer_portal import portal

		self.ask("alpha.sites.example.com")
		s = frappe.get_single("Abenext Portal Settings")
		s.db_set("studio_console_url", "https://start.sites.example.com/studio-account")
		frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")
		row = portal._studio_websites(frappe.get_doc("Abenext Product Licence", self.agency.name))
		self.assertEqual(
			row,
			{
				"studio_account": True,
				"storage_mb": 2048,
				"site_limit": 2,
				"sites_used": 1,
				"studio_console": "https://start.sites.example.com/studio-account",
				"studio_handoff": False,
			},
		)
		child = frappe.get_value("Abenext Product Licence", {"parent_licence": self.agency.name})
		self.assertEqual(portal._studio_websites(frappe.get_doc("Abenext Product Licence", child)), {})
		s.db_set("studio_console_url", "http://not-https.example.com")
		frappe.clear_document_cache("Abenext Portal Settings", "Abenext Portal Settings")
		self.assertIsNone(portal._studio_websites(frappe.get_doc("Abenext Product Licence", self.agency.name))["studio_console"])
		s.db_set("studio_console_url", None)
