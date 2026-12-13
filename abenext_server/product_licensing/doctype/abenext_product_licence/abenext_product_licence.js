// Copyright (c) 2026, Abenext. All rights reserved.

frappe.ui.form.on("Abenext Product Licence", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Create Activation Code"), () => {
			frappe.prompt(
				[
					{
						fieldname: "bound_site",
						fieldtype: "Data",
						label: __("Only for site (optional)"),
					},
				],
				(values) => {
					frappe.call({
						method: "abenext_server.product_licensing.licensing.create_activation_code",
						args: { licence: frm.doc.name, bound_site: values.bound_site },
						callback: (r) => {
							frappe.msgprint({
								title: __("Activation code (shown once, valid 24 hours)"),
								message: `<p style="font-size:18px;font-family:monospace">${frappe.utils.escape_html(
									r.message
								)}</p>`,
								indicator: "green",
							});
						},
					});
				},
				__("Create Activation Code"),
				__("Create")
			);
		});
	},
});
