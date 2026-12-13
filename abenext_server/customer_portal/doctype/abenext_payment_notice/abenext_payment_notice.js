// Copyright (c) 2026, Abenext. All rights reserved.
// Staff check the bank, then record the payment. Submitting the Payment Entry extends the licence.

frappe.ui.form.on("Abenext Payment Notice", {
	refresh(frm) {
		if (frm.doc.status !== "Submitted") return;
		frm.add_custom_button(__("Create Payment Entry"), () => {
			frappe.call({
				method: "abenext_server.customer_portal.portal.create_payment_entry",
				args: { notice: frm.doc.name },
				freeze: true,
				callback: (r) => r.message && frappe.set_route("Form", "Payment Entry", r.message),
			});
		}).addClass("btn-primary");
		frm.add_custom_button(__("Reject"), () => {
			frappe.prompt(
				{
					fieldname: "staff_note",
					fieldtype: "Small Text",
					label: __("Reason shown to the customer"),
					reqd: 1,
				},
				(v) =>
					frappe.call({
						method: "abenext_server.customer_portal.portal.reject_payment_notice",
						args: { notice: frm.doc.name, staff_note: v.staff_note },
						callback: () => frm.reload_doc(),
					}),
				__("Reject payment notice"),
				__("Reject")
			);
		});
	},
});
