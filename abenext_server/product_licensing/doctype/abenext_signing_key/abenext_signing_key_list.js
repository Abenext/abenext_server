// Copyright (c) 2026, Abenext. All rights reserved.

frappe.listview_settings["Abenext Signing Key"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Generate New Key"), () => {
			frappe.confirm(
				__(
					"Create a new signing key? The current active key becomes Retiring. Back up site_config.json off the server afterwards."
				),
				() =>
					frappe.call({
						method: "abenext_server.product_licensing.licensing.generate_signing_key",
						callback: (r) => {
							frappe.msgprint(__("New key {0} is active.", [r.message]));
							listview.refresh();
						},
					})
			);
		});
	},
};
