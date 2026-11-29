# 09 — Changes and SRS alignment (29 Nov 2026) — READ THIS LAST, IT OVERRIDES

The owner's SRS (`docs/SRS.md`) and docs 00–08 are both valid. Where they conflict:

* SRS decides business requirements (what the app must do, modules, acceptance criteria).
* Docs 00–08 decide technical details (API fields, table columns, prompt rules, tests).
* This file overrides both where it says so.

## A. Technical decisions (SRS wins)

1. Database: PostgreSQL in production, SQLite allowed for local dev and tests. Use SQLAlchemy types that work on both.
2. Passwords: Argon2 (not bcrypt). Sessions expire; login rate-limited.
3. Money: integer rupees everywhere (`*_inr INTEGER`). No floats. Totals always computed from payment rows.
4. Payments are never edited or deleted. Corrections = a new row with `kind = reversal | adjustment` (negative amount allowed only for these), with a required note.
5. Webhooks (voice + WhatsApp) are idempotent: store provider event/message IDs with a unique constraint; ignore duplicates. Failed WhatsApp sends retry with backoff (max 3).
6. Build order follows the SRS roadmap (Phases 1–10), but within it: Register + payments (Phase 5) must be usable before Ravi's Brain. Acceptance criteria = SRS section 19.

## B. Data model changes

7. Phone ≠ customer. New tables:
   * `contacts (id, phone UNIQUE, name, preferred_language, notes)` — who calls / who we message.
   * `customers` stays (the person the work is for) with optional `primary_contact_id`.
   * `contact_customers (contact_id, customer_id, relation)` — one phone can link to many customers (father/son, dealer).
   * `request_parties (request_id, customer_id, role)` — roles: `applicant | seller | buyer | owner`. RC transfer has seller + buyer. Ravi's `find_customer_requests` searches by contact phone → returns requests of all linked customers; if more than one, Ravi asks which.
8. Service workflows are per service, not one 7-stage list for all. Table `service_types (code, name, stages_json, documents_json, active)` seeded with:
   * `rc_transfer`: received → documents_in → slot_booked → inspection_done → approved → posted → delivered
   * `ll`: received → documents_in → slot_booked → test_done → issued
   * `dl`: received → documents_in → slot_booked → test_done → approved → posted → delivered
   * `duplicate_rc`, `hypothecation_removal`, `rc_address_change`: received → documents_in → applied → approved → posted → delivered
   * `challan`: received → amount_checked → paid → closed
   * `insurance`: received → quote_sent → issued → closed

   Owner can edit stages/documents per service in Ravi's Brain → Services.
9. Card status stored values: `none | applied | at_office | handed_over`. "Ready for handover" is computed (`at_office AND balance = 0`), never stored.
10. Hand-over exception: handing over with balance > 0 requires owner role + a typed reason; writes `activity` with `action = handover_exception`. API returns 409 without it.
11. Document status values: `missing | received | verified | sent_to_rto | original_returned | deleted`. UI labels: Missing, Received, Verified, Sent to RTO, Original returned.

## C. Ravi / agent rules

12. Ravi never mentions money: no charges, amounts, balances or payment status. Agent API never returns money fields. For a card at office: "Your card has arrived at our office. Please contact [owner] to collect it."
13. Language rule: start in Telugu; reply in the caller's language; never switch language because of vehicle numbers, application numbers or English RTO words (RC, licence, slot, challan, insurance).
14. Requests created by Ravi are `pending_review` until the owner opens and confirms them (SRS 8.3). They show on Today as "New from Ravi — review".
15. Voice integration fallback: if the chosen platform (HuskyVoice preferred) cannot call our API during calls, Ravi works from the prompt only (takes requests, promises callbacks) and the app imports call summaries/transcripts after each call via webhook, API polling or the summary email. Build `generic_json` adapter first; real adapter after the platform's API is confirmed.

## D. Office app additions

16. Walk-in entry: "+ New entry" on Today and Register — create/find contact by phone, customer(s), service, office, total charge, first payment, documents received — in one form.
17. Services list in Ravi's Brain includes: Learner licence, Driving licence, RC transfer, Duplicate RC, Loan (hypothecation) removal, RC address change, Challan, Insurance.
18. WhatsApp payment messages (balance reminders, payment receipts) are sent only when the owner presses Send — never automatic. Card-arrival message is automatic but configurable (on/off).
19. Callbacks have priority `urgent | normal | low` and status `open | done` (SRS 3.3).

## E. Retention defaults (owner can change in Settings)

20. Call recordings: 6 months. Transcripts + summaries: kept.
21. Document scans: deleted 6 months after the request is closed/delivered (row kept with status `deleted`).
22. Customers, requests, payments, activity: kept until the owner deletes a customer on request (personal data removed, audit rows kept without personal data).
23. Daily backup to off-server storage; monthly restore test (SRS 16).

## F. Tests to add (on top of doc 05)

* One phone linked to 2 customers → Ravi lookup returns both; RC transfer with seller + buyer parties.
* Per-service stage lists enforced (cannot jump to a stage not in that service's list).
* Ready-for-handover computed correctly; handover exception requires reason and is audited.
* Payment reversal keeps history; balance correct.
* Duplicate webhook event ignored.
* Ravi-created request is `pending_review` until confirmed.
* Agent API responses contain no money fields (schema test).
