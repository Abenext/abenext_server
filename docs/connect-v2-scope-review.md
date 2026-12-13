# Connect scope and plan authorization — draft for central owner

This proposal changes Connect only. It does not deploy, activate, issue a licence, change AI v1, or configure any customer's scopes or paid plan. Existing Connect plans and licences are deliberately fail-closed until the central administrator explicitly sets:

- Abenext Product Plan → Approved Connect Features: newline-separated approved registry feature IDs; metered features also require the corresponding plan usage row.
- Abenext Product Licence → Approved Connect Scope Digests: newline-separated SHA-256 digests of `company:<local-company-scope-id>`, verified out of band against the installation/customer. Never enroll a scope just because it appears in a client request. No wildcard.
- The signed entitlement uses the same registered plan feature intersection. Scope and plan changes bump the revocation epoch; existing reservations can still settle after revocation.

Before enabling Connect on any server, review provisioning policy, run Frappe migrations and full integration tests in isolation, verify new/renewed/duplicate grant and cross-scope denial, quota race, and settlement after expiry. No default grant, no local bypass, no production scope enrollment. This draft deliberately leaves other v2 products' policy unchanged for their own maintainers, and leaves the central AI task addendum pending. Scope-denial uses existing contract INSTALLATION_MISMATCH; confirm this choice with the central owner. Plan changes require review because existing unconfigured Connect plans will deny new writes. 
