"""Pure authorization tests; no production installation or secrets."""

import unittest
from types import SimpleNamespace

from abenext_server.product_licensing import connect_authorization as policy


class ConnectAuthorizationTests(unittest.TestCase):
	def test_scope_requires_exact_preapproved_hash(self):
		self.assertTrue(policy.scope_allowed("a" * 64, "a" * 64))
		for value in (None, "", "*", "a" * 64 + "\ninvalid", "a" * 64 + "\n" + "a" * 64):
			self.assertFalse(policy.scope_allowed(value, "a" * 64))
		self.assertFalse(policy.scope_allowed("a" * 64, "b" * 64))

	def test_plan_registered_feature_and_meter_intersection(self):
		class Plan(SimpleNamespace):
			def get(self, key):
				return getattr(self, key, None)

		plan = Plan(
			enabled=True,
			product="abenext_connect",
			connect_feature_ids="connect.finance\nconnect.whatsapp.send\nconnect.unregistered",
			usage=[],
		)
		product = SimpleNamespace(
			enabled=True,
			features=[
				SimpleNamespace(feature_id="connect.finance", meter=None),
				SimpleNamespace(feature_id="connect.whatsapp.send", meter="messages.count"),
				SimpleNamespace(feature_id="connect.files", meter=None),
			],
		)
		self.assertEqual(policy.features(plan, product), {"connect.finance"})
		plan.usage.append(SimpleNamespace(meter="messages.count"))
		self.assertEqual(policy.features(plan, product), {"connect.finance", "connect.whatsapp.send"})
		plan.enabled = False
		self.assertEqual(policy.features(plan, product), set())
		plan.enabled = True
		plan.connect_feature_ids = ""
		self.assertEqual(policy.features(plan, product), set())
