# Copyright (c) 2026, Abenext. All rights reserved.
"""Default plans, created once. Change their limits and billing items in AI Plan."""

import frappe

PLANS = [
	{
		"plan_name": "Trial",
		"monthly_line_limit": 300,
		"description": "Free trial or beta. AI for up to 300 lines a month.",
	},
	{"plan_name": "Starter", "monthly_line_limit": 1000, "description": "Up to 1,000 AI lines a month."},
	{"plan_name": "Business", "monthly_line_limit": 5000, "description": "Up to 5,000 AI lines a month."},
	{"plan_name": "Pro", "monthly_line_limit": 20000, "description": "Up to 20,000 AI lines a month."},
]


def ensure_plans():
	for plan in PLANS:
		if not frappe.db.exists("AI Plan", plan["plan_name"]):
			frappe.get_doc(dict(plan, doctype="AI Plan", enabled=1)).insert(ignore_permissions=True)
	# Plans named in older licenses (for example "Full Suite") become plans too, so links stay valid.
	for name in frappe.db.sql_list("select distinct plan from `tabAI License` where ifnull(plan, '') != ''"):
		if not frappe.db.exists("AI Plan", name):
			frappe.get_doc(
				{"doctype": "AI Plan", "plan_name": name, "monthly_line_limit": 0, "enabled": 1}
			).insert(ignore_permissions=True)
	frappe.db.commit()
