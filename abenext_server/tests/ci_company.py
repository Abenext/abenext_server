"""Set up ERPNext accounting defaults on the disposable CI site only."""

import os

import frappe
from frappe.utils import getdate, nowdate


def prepare():
	if os.environ.get("CI") != "Yes" or frappe.local.site != "test_site":
		raise PermissionError("Disposable CI site required")
	if frappe.db.exists("Company", {}):
		raise RuntimeError("Expected a fresh test database")
	from erpnext.setup.setup_wizard.setup_wizard import setup_complete

	year = getdate(nowdate()).year
	setup_complete(
		frappe._dict(
			country="Pakistan",
			currency="PKR",
			company_name="Abenext CI Company",
			company_abbr="ACI",
			chart_of_accounts="Standard",
			domain="Services",
			fy_start_date=f"{year}-01-01",
			fy_end_date=f"{year}-12-31",
			bank_account="CI Bank",
		)
	)
	# Subscription renewal can cross the calendar year during December CI.
	for next_year in (year + 1, year + 2):
		if not frappe.db.exists("Fiscal Year", str(next_year)):
			frappe.get_doc(
				{
					"doctype": "Fiscal Year",
					"year": str(next_year),
					"year_start_date": f"{next_year}-01-01",
					"year_end_date": f"{next_year}-12-31",
				}
			).insert(ignore_permissions=True)
	company = frappe.get_doc("Company", "Abenext CI Company")
	frappe.db.set_value("Currency", "USD", "enabled", 1)
	assert company.default_currency == "PKR"
	assert company.default_receivable_account
	assert company.default_bank_account
	frappe.db.commit()
	return {"fixture": company.name, "test_only": True}
