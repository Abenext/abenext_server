import json
import os
from unittest.mock import patch

import frappe
from frappe.desk.doctype.number_card.number_card import get_result
from frappe.tests.utils import FrappeTestCase

from abenext_server import install_control
from abenext_server.www import studio_admin

HERE = os.path.dirname(os.path.dirname(__file__))
WORKSPACE = os.path.join(HERE, "product_licensing", "workspace", "abenext_control", "abenext_control.json")


class TestControlWorkspace(FrappeTestCase):
	def setUp(self):
		with open(WORKSPACE) as f:
			self.ws = json.load(f)

	def test_blocks_match_cards_and_shortcuts(self):
		blocks = json.loads(self.ws["content"])
		cards = {c["number_card_name"] for c in self.ws["number_cards"]}
		shortcuts = {s["label"] for s in self.ws["shortcuts"]}
		self.assertEqual({b["data"]["number_card_name"] for b in blocks if b["type"] == "number_card"}, cards)
		self.assertEqual({b["data"]["shortcut_name"] for b in blocks if b["type"] == "shortcut"}, shortcuts)
		self.assertEqual([r["role"] for r in self.ws["roles"]], ["System Manager"], "staff only")

	def test_every_number_card_counts(self):
		for row in self.ws["number_cards"]:
			card = frappe.get_doc("Number Card", row["number_card_name"])
			self.assertTrue(card.is_standard)
			self.assertIsInstance(get_result(card.as_dict(), "[]"), int | float, card.name)

	def test_installer_knows_every_card(self):
		folder = os.path.join(HERE, "product_licensing", "number_card")
		on_disk = {
			n for n in os.listdir(folder) if os.path.isdir(os.path.join(folder, n)) and n != "__pycache__"
		}
		self.assertEqual(set(install_control.CARDS), on_disk)
		self.assertEqual(install_control.run(), {"number_cards": 6, "workspace": True})

	def test_shortcut_targets_exist(self):
		for s in self.ws["shortcuts"]:
			if s["type"] == "DocType":
				self.assertTrue(frappe.db.exists("DocType", s["link_to"]), s["link_to"])
			else:
				self.assertTrue(s["url"].startswith("/"), "shortcuts stay on abenext.com")


class TestStudioAdminRedirect(FrappeTestCase):
	def go(self, to=None):
		frappe.local.flags.redirect_location = None
		frappe.local.form_dict = frappe._dict({"to": to} if to else {})
		with self.assertRaises(frappe.Redirect):
			studio_admin.get_context(frappe._dict())
		return frappe.local.flags.redirect_location

	def test_staff_goes_to_the_console(self):
		with patch.object(
			frappe.db, "get_single_value", return_value="https://start.sites.example.com/studio-account"
		):
			self.assertEqual(self.go("customers"), "https://start.sites.example.com/studio/customers")
			self.assertEqual(self.go("templates"), "https://start.sites.example.com/studio/templates")
			self.assertEqual(self.go(), "https://start.sites.example.com/studio")
			self.assertEqual(
				self.go("../evil"), "https://start.sites.example.com/studio", "unknown pages go home"
			)

	def test_needs_an_https_console(self):
		with patch.object(frappe.db, "get_single_value", return_value="http://start.sites.example.com"):
			with self.assertRaises(frappe.ValidationError):
				studio_admin.get_context(frappe._dict())

	def test_not_for_customers(self):
		with patch.object(frappe, "get_roles", return_value=["Customer"]):
			with self.assertRaises(frappe.PermissionError):
				studio_admin.get_context(frappe._dict())
