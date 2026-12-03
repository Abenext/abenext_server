# Draft Engage entitlement issuer review

This branch is intentionally unmerged. Existing AI API v1, AI License, subscription jobs, database schema and hooks are untouched. The pure draft builder matches the proposed Engage client grant payload, with an explicit separate Active approval, exact site and complete route digest, approved directions, duration/daily caps, artifact flag and expiry capped to five minutes. No signing key is generated or stored outside synthetic tests. No whitelisted endpoint, approval storage, license issuance workflow, renewal, revocation service, billing integration, or production route is implemented.

Before merging or deploying, owners must approve the separate product contract, approval record authorization and audit, key custody and rotation, authenticated renewal, revocation and failure semantics, carrier reconciliation and billing. Confirm cross-repository signature verification with the Engage client and exercise real approved installation gates. The pure draft helper cannot authenticate an approval dictionary by itself; never expose it as a public or client-controlled signing endpoint.

Synthetic test command in an environment with cryptography installed: python -m unittest discover -s tests -p test_engage_entitlement_draft.py -v. Execution pending. Do not deploy this branch or issue real grants.
