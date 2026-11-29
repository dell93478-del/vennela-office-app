# 05 — Tests, Knowledge to Collect, Things to Verify

## Scenario tests (`tests/scenarios/`)

API-level tests that simulate what Ravi's platform sends. Each: DB seed, sequence of tool calls, expected results and side effects (rows, WhatsApp messages queued, handoffs).

| # | Scenario | Expect |
|---|---|---|
| 1 | New LL request, all fields | request created, 2 WhatsApp queued |
| 2 | create_request missing fields | 400 with missing_fields, nothing stored |
| 3 | RC transfer, vehicle number with spaces/lowercase | normalised |
| 4 | Fields containing Aadhaar/PAN/OTP-like values | stripped, never stored or logged |
| 5 | Status: slot_booked | date/time/place returned |
| 6 | Status: dispatched | tracking last4 only |
| 7 | Status: stale | should_handoff true |
| 8 | Status: card at office with balance due | card_status at_office; **no money in response** |
| 9 | Caller with 2 open requests | both returned |
| 10 | Unknown caller | empty customer, lookup by vehicle number works |
| 11 | handoff urgent | handoff row + 2 WhatsApp queued |
| 12 | call_ended webhook (generic_json) | call stored, linked to customer, transcript saved |
| 13 | call_ended with new intent but no request | handoff auto-created |
| 14 | Wrong/missing secret | 401 |
| 15 | Owner sets slot_booked | slot_confirmed queued |
| 16 | 18:00 job | reminders for tomorrow's slots only |
| 17 | Register: hand over with balance > 0 | refused (409) with message |
| 18 | Register: payments sum, balance, status (not/part/fully paid) | correct |
| 19 | Office filter counts (RC vs licence at office, ready, on hold, balance total) | correct |
| 20 | Ravi's Brain publish | new version row; prompt contains active notices only; locked rules present |
| 21 | Document scan auto-delete job | deletes files past delete_after, keeps row with status `deleted` |
| 22 | Customer delete | personal data removed, audit entry kept without PII |

Also unit tests for validators, prompt builder, adapters, money calculations, and an HTMX smoke test per page.

## Knowledge to collect from the owner (fills Ravi's Brain)

- Top 10–20 customer questions with his answers (voice notes are fine).
- Typical time per stage for LL, DL, RC transfer at each RTO office; when a delay needs follow-up (stale thresholds).
- Document checklist per service (draft list in Brain seed — owner must confirm for Telangana).
- RTO offices he works with (names, codes), office timings, holidays.
- How he calms worried customers, in Telugu and Hindi.
- Whether customers should get the `card_ready` WhatsApp automatically.

## Seed data (draft, owner to confirm)

Document checklists (from public Telangana guides, not yet confirmed by owner):
- LL: Form 2, age proof, address proof, photos.
- DL: valid LL (30+ days old), Form 1, Form 2, age and address proof.
- RC transfer (sale): Forms 29 & 30 signed, original RC, valid insurance, valid PUC, PAN of buyer and seller (or Form 60/61), buyer address proof; bank NOC if financed.
- Hypothecation removal: Form 35 (from bank), bank NOC, original RC, insurance, ID.
- Duplicate RC: Form 26, police FIR copy, PUC; financier attestation if financed.
- RC address change: Form 33, RC, new address proof; financier NOC if financed.

## Verify before building the related part

- Voice platform: can it call external HTTP tools mid-call? Webhook after call? Passes caller number? API to update prompt/greeting? Indian +91 inbound number? Price at ~1,200 min/month.
- WhatsApp provider: Meta business verification for Vennela Associates (Google Business Profile category must not say "Government office"), template approval in te/hi.
- Jio/Airtel conditional call-forwarding codes on the owner's plans.
- Recording consent wording; retention periods (recordings 6 months; scans job-done + 6 months).
