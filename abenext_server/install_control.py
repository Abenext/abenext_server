"""Install or update the Abenext Control workspace and its number cards without `bench migrate`."""

import frappe

CARDS = (
	"active_licences",
	"licences_ending_in_14_days",
	"licences_on_hold",
	"payment_notices_to_confirm",
	"unpaid_invoices",
	"new_customers_in_30_days",
)


def run():
	for card in CARDS:
		frappe.reload_doc("product_licensing", "number_card", card, force=True)
	frappe.reload_doc("product_licensing", "workspace", "abenext_control", force=True)
	frappe.db.commit()
	return {"number_cards": len(CARDS), "workspace": bool(frappe.db.exists("Workspace", "Abenext Control"))}
