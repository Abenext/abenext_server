app_name = "abenext_server"
app_title = "Abenext Server"
app_publisher = "Abenext"
app_description = "Licensing, billing and AI gateway for Abenext AI"
app_email = "shahrukh@ventureforceglobal.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []
required_apps = ["erpnext"]
scheduler_events = {
	"daily": ["abenext_server.billing.daily", "abenext_server.product_licensing.licensing.daily"],
	"hourly": ["abenext_server.product_licensing.licensing.expire_unsettled_grants"],
}
doc_events = {
	"Payment Entry": {
		"on_submit": [
			"abenext_server.billing.on_payment",
			"abenext_server.customer_portal.portal.on_payment_entry",
		],
		"on_cancel": [
			"abenext_server.billing.on_payment",
			"abenext_server.customer_portal.portal.on_payment_entry",
		],
	},
	"Sales Invoice": {
		"on_submit": "abenext_server.billing.on_invoice",
		"on_cancel": "abenext_server.billing.on_invoice",
	},
}
after_migrate = [
	"abenext_server.setup.ensure_plans",
	"abenext_server.product_licensing.licensing.ensure_products",
]
after_install = [
	"abenext_server.setup.ensure_plans",
	"abenext_server.product_licensing.licensing.ensure_products",
]
# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "abenext_server",
# 		"logo": "/assets/abenext_server/logo.png",
# 		"title": "Abenext Server",
# 		"route": "/abenext_server",
# 		"has_permission": "abenext_server.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/abenext_server/css/abenext_server.css"
# app_include_js = "/assets/abenext_server/js/abenext_server.js"

# include js, css files in header of web template
# web_include_css = "/assets/abenext_server/css/abenext_server.css"
# web_include_js = "/assets/abenext_server/js/abenext_server.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "abenext_server/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "abenext_server/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "abenext_server.utils.jinja_methods",
# 	"filters": "abenext_server.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "abenext_server.install.before_install"
# after_install = "abenext_server.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "abenext_server.uninstall.before_uninstall"
# after_uninstall = "abenext_server.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "abenext_server.utils.before_app_install"
# after_app_install = "abenext_server.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "abenext_server.utils.before_app_uninstall"
# after_app_uninstall = "abenext_server.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "abenext_server.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"abenext_server.tasks.all"
# 	],
# 	"daily": [
# 		"abenext_server.tasks.daily"
# 	],
# 	"hourly": [
# 		"abenext_server.tasks.hourly"
# 	],
# 	"weekly": [
# 		"abenext_server.tasks.weekly"
# 	],
# 	"monthly": [
# 		"abenext_server.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "abenext_server.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "abenext_server.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "abenext_server.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["abenext_server.utils.before_request"]
# after_request = ["abenext_server.utils.after_request"]

# Job Events
# ----------
# before_job = ["abenext_server.utils.before_job"]
# after_job = ["abenext_server.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"abenext_server.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
