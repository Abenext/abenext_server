// Copyright (c) 2026, Abenext. All rights reserved.

frappe.ui.form.on("AI License", {
	refresh(frm) {
		if (frm.is_new()) {
			return;
		}
		frm.add_custom_button(__("Show Client Settings"), () => {
			frappe
				.call({
					method: "abenext_server.licenses.doctype.ai_license.ai_license.get_signing_secret",
					args: { name: frm.doc.name },
				})
				.then((r) => {
					frappe.msgprint({
						title: __("Enter these in AI Settings on {0}", [frm.doc.site_url]),
						message: `<p><b>${__("Server URL")}:</b> ${frappe.utils.escape_html(
							window.location.origin
						)}</p>
							<p><b>${__("License ID")}:</b> ${frappe.utils.escape_html(frm.doc.license_id)}</p>
							<p><b>${__("Signing Secret")}:</b> <code>${frappe.utils.escape_html(r.message)}</code></p>
							<p class="text-muted">${__("Treat the signing secret like a password.")}</p>`,
					});
				});
		});
	},
});
