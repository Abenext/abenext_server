# Copyright (c) 2026, Abenext. All rights reserved.
"""Licensing API v1: signature, replay, quota, pause and grants.

Calls abenext_server.api.process() in-process with a fake request, so no web server is needed.
"""

import base64
import hashlib
import hmac
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from abenext_server import api, billing

SITE = "client.example.com"


def make_license(**fields):
	frappe.db.delete("AI License", {"site_url": fields.get("site_url", SITE)})
	doc = frappe.get_doc(
		dict(
			{
				"doctype": "AI License",
				"site_url": SITE,
				"status": "Active",
				"valid_till": add_days(nowdate(), 30),
				"plan": "Starter",
				"tool_bank_rec": 1,
				"tool_watchdog": 1,
			},
			**fields,
		)
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return doc


def call(
	lic, task, payload=None, *, secret=None, nonce=None, timestamp=None, site=SITE, raw=None, signature=None
):
	body = {
		"site_url": "https://" + site,
		"task": task,
		"payload": payload or {},
		"timestamp": int(time.time()) if timestamp is None else timestamp,
		"nonce": nonce or frappe.generate_hash(length=24),
	}
	raw = raw if raw is not None else json.dumps(body).encode()
	secret = secret if secret is not None else lic.get_password("signing_secret")
	sig = signature or hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
	headers = {"X-Abenext-License": lic.name, "X-Abenext-Signature": sig}
	frappe.local.request = SimpleNamespace(get_data=lambda: raw, headers=headers)
	frappe.local.response = frappe._dict()
	reply = api.process()
	return reply, frappe.local.response.get("http_status_code", 200)


def usage(lic):
	return frappe.db.get_value("AI License", lic.name, "usage_this_month")


class TestSignedRequests(FrappeTestCase):
	def setUp(self):
		self.lic = make_license()

	def test_signed_ping(self):
		reply, status = call(self.lic, "ping")
		self.assertEqual(status, 200)
		self.assertTrue(reply["ok"])
		self.assertEqual(reply["license"]["status"], "Active")
		self.assertNotIn("paused", reply["license"])

	def test_bad_signature_and_unknown_license(self):
		reply, status = call(self.lic, "ping", secret="wrong")
		self.assertEqual((status, reply["error"]), (401, "Invalid signature."))
		before = frappe.db.count("AI Usage Log")
		ghost = SimpleNamespace(name="ABX-NOPE", get_password=lambda _f: "x")
		reply, status = call(ghost, "ping")
		self.assertEqual((status, reply["error"]), (401, "Unknown license."))
		reply, status = call(self.lic, "ping", signature="not-hex")
		self.assertEqual(status, 401)
		self.assertEqual(
			frappe.db.count("AI Usage Log"), before, "unauthenticated requests aren't stored (S1)"
		)

	def test_replay_and_timestamps(self):
		self.assertEqual(call(self.lic, "ping", nonce="same-nonce-1")[1], 200)
		reply, status = call(self.lic, "ping", nonce="same-nonce-1")
		self.assertEqual((status, reply["error"]), (401, "Repeated request."))
		self.assertEqual(call(self.lic, "ping", timestamp=int(time.time()) - 3600)[1], 401)
		self.assertEqual(call(self.lic, "ping", timestamp="soon")[1], 401, "not a 500 (S4)")

	def test_site_status_and_modules(self):
		self.assertEqual(call(self.lic, "ping", site="other.example.com")[1], 403)
		frappe.db.set_value("AI License", self.lic.name, "valid_till", add_days(nowdate(), -1))
		self.assertEqual(call(self.lic, "ping")[1], 402)
		frappe.db.set_value("AI License", self.lic.name, {"valid_till": add_days(nowdate(), 30)})
		reply, status = call(self.lic, "collections.draft", {"x": 1})
		self.assertEqual(status, 403)
		self.assertIn("collections", reply["error"])


class TestAdminPause(FrappeTestCase):
	def test_pause_blocks_and_billing_cannot_lift_it(self):
		lic = make_license(on_hold=1, hold_reason="Chargeback under review")
		reply, status = call(lic, "ping")
		self.assertEqual(status, 402)
		self.assertTrue(reply["license"]["paused"])
		self.assertNotIn("Chargeback", reply["error"], "the internal reason is not sent")
		billing.refresh_license(lic.name)
		self.assertEqual(frappe.db.get_value("AI License", lic.name, "on_hold"), 1)
		self.assertEqual(call(lic, "ping")[1], 402)
		frappe.db.set_value("AI License", lic.name, "on_hold", 0)
		self.assertEqual(call(lic, "ping")[1], 200)


def fake_suggest(payload):
	return {"matches": []}, len(payload["lines"]), {"input_tokens": 10, "output_tokens": 5}


class TestQuota(FrappeTestCase):
	def setUp(self):
		self.lic = make_license(custom_line_limit=1, monthly_line_limit=10)
		frappe.db.set_value(
			"AI License", self.lic.name, {"usage_month": nowdate()[:7], "usage_this_month": 8}
		)
		frappe.db.commit()

	def lines(self, n):
		return {"lines": [{"amount": i} for i in range(n)]}

	def test_limit_is_enforced_before_the_task_runs(self):
		with patch.object(api.bank_suggest, "suggest", side_effect=fake_suggest) as task:
			_reply, status = call(self.lic, "bank.suggest", self.lines(5))
			self.assertEqual(status, 402)
			task.assert_not_called()
			self.assertEqual(usage(self.lic), 8)
			self.assertEqual(call(self.lic, "bank.suggest", self.lines(2))[1], 200)
			self.assertEqual(usage(self.lic), 10)
			self.assertEqual(call(self.lic, "bank.suggest", self.lines(1))[1], 402)

	def test_unused_units_are_given_back(self):
		def partial(payload):
			return {"matches": []}, 1, {}

		with patch.object(api.bank_suggest, "suggest", side_effect=partial):
			self.assertEqual(call(self.lic, "bank.suggest", self.lines(2))[1], 200)
		self.assertEqual(usage(self.lic), 9)

	def test_provider_failure_gives_everything_back(self):
		with patch.object(api.bank_suggest, "suggest", side_effect=api.ai_provider.ProviderError("down")):
			self.assertEqual(call(self.lic, "bank.suggest", self.lines(2))[1], 502)
		self.assertEqual(usage(self.lic), 8)
		log = frappe.get_last_doc("AI Usage Log", filters={"license": self.lic.name})
		self.assertEqual((log.result, log.units), ("Failed", 0))

	def test_new_month_starts_from_zero(self):
		frappe.db.set_value("AI License", self.lic.name, {"usage_month": "2000-01", "usage_this_month": 10})
		frappe.db.commit()
		with patch.object(api.bank_suggest, "suggest", side_effect=fake_suggest):
			self.assertEqual(call(self.lic, "bank.suggest", self.lines(3))[1], 200)
		self.assertEqual(usage(self.lic), 3)

	def test_parallel_reservations_never_pass_the_limit(self):
		"""Ten threads, each with its own database connection, reserve 1 unit with 2 left (F1)."""
		results = []
		site = frappe.local.site

		def worker():
			frappe.init(site=site)
			frappe.connect()
			try:
				doc = frappe.get_doc("AI License", self.lic.name)
				try:
					api._reserve(doc, 1)
					results.append("ok")
				except api.Refused:
					results.append("refused")
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=worker) for _ in range(10)]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		self.assertEqual(results.count("ok"), 2)
		self.assertEqual(results.count("refused"), 8)
		frappe.db.rollback()
		self.assertEqual(usage(self.lic), 10)


class TestAiPing(FrappeTestCase):
	def test_provider_asked_once_per_ten_minutes(self):
		lic = make_license()
		frappe.cache().delete_value("abenext_ai_ping:" + lic.name)
		answer = ({"status": "ok"}, {"model": "test-model", "input_tokens": 3, "output_tokens": 2})
		with patch.object(api.ai_provider, "generate_json", return_value=answer) as provider:
			first, _ = call(lic, "ai.ping")
			second, _ = call(lic, "ai.ping")
		self.assertEqual(first["result"]["ai"], "working (test-model)", first)
		self.assertEqual(provider.call_count, 1, second)
		self.assertEqual(second["result"]["ai"], first["result"]["ai"])


class TestEngageGrant(FrappeTestCase):
	def setUp(self):
		from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
		from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

		self.key = Ed25519PrivateKey.generate()
		raw = self.key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
		self.conf = patch.dict(
			frappe.conf, {"abenext_engage_grant_private_key": base64.b64encode(raw).decode()}
		)
		self.conf.start()
		self.lic = make_license(tool_engage=1, engage_outgoing=1, engage_daily_calls=5, engage_max_seconds=60)

	def tearDown(self):
		self.conf.stop()

	def test_signed_grant_verifies(self):
		reply, status = call(self.lic, "engage.grant", {"route_digest": "a" * 64})
		self.assertEqual(status, 200, reply)
		grant = reply["result"]["grant"]
		canonical = json.dumps(grant, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
		self.key.public_key().verify(base64.b64decode(reply["result"]["signature"]), canonical)
		self.assertEqual(
			(grant["site"], grant["directions"], grant["max_daily_calls"]), (SITE, ["outgoing"], 5)
		)

	def test_grace_uses_the_billing_grace_days(self):
		frappe.db.set_value(
			"AI License",
			self.lic.name,
			{"status": "Grace", "valid_till": add_days(nowdate(), -3), "grace_days": 10},
		)
		self.assertEqual(call(self.lic, "engage.grant", {"route_digest": "b" * 64})[1], 200)
		frappe.db.set_value("AI License", self.lic.name, {"grace_days": 2})
		self.assertEqual(call(self.lic, "engage.grant", {"route_digest": "b" * 64})[1], 402)

	def test_refused_without_engage_or_with_a_bad_route(self):
		self.assertEqual(call(self.lic, "engage.grant", {"route_digest": "nope"})[1], 400)
		self.assertEqual(call(self.lic, "engage.grant", {"route_digest": "a" * 64, "extra": 1})[1], 400)
		lic = make_license(tool_engage=0)
		self.assertEqual(call(lic, "engage.grant", {"route_digest": "a" * 64})[1], 403)


class TestAbenextAIClientCompatibility(FrappeTestCase):
	"""Requests built exactly as abenext_ai 1.4.4 builds them (ai_client.process) keep working."""

	def test_client_request_format_and_reply_fields(self):
		import secrets

		lic = make_license()
		body = json.dumps(
			{
				"site_url": "https://" + SITE,
				"task": "ping",
				"payload": {},
				"timestamp": int(time.time()),
				"nonce": secrets.token_hex(16),
			},
			separators=(",", ":"),
			sort_keys=True,
			ensure_ascii=False,
		).encode("utf-8")
		reply, status = call(lic, "ping", raw=body)
		self.assertEqual(status, 200)
		self.assertEqual(set(reply), {"ok", "result", "license"})
		self.assertEqual(set(reply["license"]), {"status", "valid_till", "modules"})
		self.assertEqual(reply["license"]["modules"], ["bank_rec", "watchdog"])
