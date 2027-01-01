# Abenext Server

Licensing, billing and AI gateway for **Abenext AI**. Installed once, on Abenext's own ERPNext site. Client sites never hold an AI provider key; they send signed requests here.

> Proprietary software. Copyright © 2026 Abenext. All rights reserved. See [license.txt](license.txt).

## What it does

**Licenses**
- **AI License**: one per client site, with License ID, signing secret, plan, enabled modules, Valid Till, grace days, monthly line limit and billing email. **Show Client Settings** displays what to enter on the client site.
- **AI Usage Log**: every request, its result and the AI tokens used, per license.

**Gateway** (`abenext_server.api.process`)

Before running any task, each request is checked for:
1. a valid HMAC-SHA256 signature from the license's secret,
2. a timestamp less than 5 minutes old,
3. an unused nonce (replay protection),
4. a site URL that matches the license,
5. license status and validity,
6. the module being enabled on the license,
7. the per-minute rate limit and the monthly line limit.

Tasks:

| Task | Module | Purpose |
|---|---|---|
| `ping` | — | License status check, no AI |
| `ai.ping` | — | License check plus one tiny AI call |
| `bank.suggest` | `bank_rec` | AI suggestions for unmatched bank lines, checked here before they are returned |

Refusals include the license status, so client sites always know their state.

**Billing**
- Link an AI License to an ERPNext **Subscription**. When one of its invoices is fully paid, Valid Till moves to the end of that invoice's period and the license becomes Active.
- Daily: after Valid Till the license is in **Grace** for its grace days, then **Suspended**.
- Emails to the billing email: 7 and 3 days before Valid Till, when Grace starts, when Suspended, and when Active again.

## Requirements

- Frappe and ERPNext **version 15**
- An AI provider key (Gemini) in site config
- An outgoing Email Account for reminders
- Scheduler enabled

## Installation

```bash
cd ~/frappe-bench
bench get-app git@github.com:Abenext/abenext_server.git --branch version-15
bench --site <home-site> install-app abenext_server
bench --site <home-site> set-config gemini_api_key "<key>"
bench --site <home-site> set-config gemini_model "gemini-3.5-flash-lite"
bench --site <home-site> migrate
bench restart
```

`hooks.py` registers:

```python
scheduler_events = {"daily": ["abenext_server.billing.daily"]}
doc_events = {"Payment Entry": {"on_submit": "abenext_server.billing.on_payment"}}
```

## Issuing a license

1. **AI License → New**: Site URL (for example `client.example.com`), customer, plan, Valid Till, modules (`bank_rec`), billing email. Optionally link the Subscription.
2. Save, then **Show Client Settings**, and enter those values in **AI Settings** on the client site.
3. On the client site, click **Test Connection**.

## AI provider

All provider details live in `ai_provider.py`. The model is set in site config (`gemini_model`). Answers are requested as JSON, at temperature 0. A provider overload (HTTP 503) is retried once. Errors are shown to clients in plain words, and the technical detail goes to the Error Log.

Use a paid provider project for real client data, so the data is not used for model training.

## Structure

```
abenext_server/
  api.py              the gateway: verification, task dispatch, usage
  ai_provider.py      the only file that knows the AI provider
  bank_suggest.py     prompt and strict checks for bank suggestions
  billing.py          subscription sync, grace and suspend, reminder emails
  licenses/doctype/   AI License, AI Usage Log
  licenses/workspace/ Abenext Server workspace
```

## Abenext Control (the staff dashboard)

**Desk → Abenext Control**, for System Managers only.

- **Today:** active licences, licences ending in the next 14 days, licences on hold, payment notices waiting to be confirmed, unpaid invoices, and new customers in the last 30 days. Click a card to open its list.
- **Go to:** Studio Customers, Studio Templates and the Studio console; licences, payment notices, customers, invoices, products, Portal Settings, website content, the Help Center and the Error Log.
- The Studio shortcuts go through `/studio-admin` on abenext.com. It sends staff on to the console address set in **Abenext Portal Settings**, so the shortcuts keep working if that address changes.

To install or update it without `bench migrate`:

```bash
bench --site abenext.com execute abenext_server.install_control.run
```

## Licensing v2: Connect, Engage, CRM and Studio

One complete application, one licence, one customer site. Contract: `abenext-platform`
`docs/contracts/licensing-api-v2.md`. Abenext AI stays on v1 (`api.process`) unchanged.

| Endpoint (`/api/method/abenext_server.api_v2.…`) | |
|---|---|
| `activate` (POST) | Activation code → licence ID, signing secret, first signed entitlement, public keys |
| `entitlement` (POST, HMAC) | Signed entitlement: active, grace or read-only; 7-day offline validity |
| `grant` (POST, HMAC) | Signed grant for one paid or external operation; reserves usage atomically |
| `settle` (POST, HMAC) | used, unused or unknown (held for reconciliation) |
| `keys` (GET) | Active and retiring Ed25519 public keys |
| `catalogue` (GET) | Products, catalogue plans, prices and included usage; no customer data |

In Desk, under the Product Licensing module:
- **Abenext Product:** the four products, their internal features (from the platform registry) and lifetimes.
- **Abenext Product Plan:** price, ERPNext Item and included usage per meter.
- **Abenext Product Licence:** one per product per site. Customer and subscription (paid-through follows real
  payments, F4 rules), "Extended Until", pause, suspend or revoke. The **Create Activation Code** button shows
  the code once.
- **Abenext Signing Key:** **Generate New Key** stores the private key in `site_config.json` under
  `abenext_v2_private_keys` and retires the previous one. Back up `site_config.json` off the server afterwards.
- **Abenext Usage Reservation / Usage Meter:** granted operations and monthly usage.

Pausing, suspending, revoking, changing plan or reactivating raises the licence's revocation epoch, so older
grants stop being accepted.

## Engage commercial development — trust and authorization

The opt-in AI License Engage entitlement uses the existing license ID, signing secret and exact customer site domain. The central service signs a route-bound grant valid for four minutes, subject to an active dated license, enabled plan, directions and bounded limits. The signing key is generated and retained only by the central server operator; distribute the corresponding public key through an authenticated release/deployment channel. Never copy the private key into a client site or repository. Signed request nonces are reserved atomically with Redis SET NX/EX. There is no paid provider request in engage.grant. Client service refresh is automatic only after explicit route acceptance. Central deployment, schema migration, signing key configuration, and integration acceptance remain required. No live call is authorized merely by installing this code.
