# 04 — Data Model, Agent Tool API, WhatsApp

Doc 07 adds the office-app tables (offices, payments, documents, brain versions, notices, activity). Together they are the full schema.

## Core tables

```sql
customers (id PK, phone TEXT UNIQUE NOT NULL /*E.164*/, name, preferred_language /*te|hi|en*/,
           notes, created_at, updated_at, deleted_at)

requests (id PK, customer_id FK, service /*ll|dl|rc_transfer|duplicate_rc|hypothecation_removal|
           rc_address_change|challan|insurance|other*/,
          stage /*see below*/, stage_updated_at,
          fields_json NOT NULL, vehicle_number, application_number,
          rto_office_id FK NULL,
          slot_datetime, slot_place,                 -- owner only
          tracking_number,                           -- owner only
          card_status /*none|applied|at_office|handed_over*/, card_received_at, handed_over_at,
          total_charge_inr INTEGER,                  -- owner only
          challan_amount_inr INTEGER,                -- owner only
          urgent BOOLEAN DEFAULT 0, source /*ravi|owner|whatsapp*/, source_call_id FK NULL,
          created_at, updated_at)

calls (id PK, platform, platform_call_id UNIQUE, customer_id FK, from_phone,
       started_at, ended_at, duration_s, language, intent, outcome
       /*request_created|status_answered|handoff|info_only|dropped*/,
       summary, next_step, sentiment /*calm|worried|angry*/,
       transcript_json, recording_url, recording_path, handoff BOOLEAN)

handoffs (id PK, call_id FK NULL, customer_id FK, request_id FK NULL, reason, urgent,
          note, status /*open|done*/, created_at, resolved_at, resolved_by)

whatsapp_messages (id PK, direction /*in|out*/, phone, template, params_json, body,
                   media_document_id FK NULL, provider_message_id, status, related_request_id,
                   created_at, updated_at)
```

### Request stages
`received → documents_received → slot_booked → test_done → approved → dispatched → delivered`
Side: `on_hold`, `cancelled`, `closed` (challan/insurance/other).
Only the owner can set `slot_booked` (with date/time/place), `approved`, `dispatched` (tracking), `delivered`, `on_hold`, and all money fields. Ravi can only create requests (`received`) and add notes.

## Agent tool API (Ravi calls these during calls)

All `POST`, JSON, header `X-Tool-Secret`. Responses short and speakable; include `say_hint` where useful.

| Endpoint | Body | Returns |
|---|---|---|
| `/api/agent/find_customer_requests` | `phone?`, `vehicle_number?`, `application_number?`, `name?` | `customer {name, language}`, `requests [{request_id, service, stage, vehicle_number, stage_updated_at}]` |
| `/api/agent/get_request_status` | `request_id` | `stage, stage_date, slot {date,time,place}?, tracking_last4?, card_status, timeline_hint, is_stale, should_handoff, say_hint` — **never any money fields** |
| `/api/agent/create_request` | `service, fields, customer_name, phone, language` | `request_id, missing_fields[]` (400 with `missing_fields` if incomplete) |
| `/api/agent/get_document_checklist` | `service` | `documents[]` from Ravi's Brain |
| `/api/agent/handoff_to_owner` | `phone, reason, urgent, note, request_id?` | `ok, callback_promise` |
| `/webhooks/voice/call_ended` | platform payload (via adapter) | `ok` |

Validation in `create_request`:
- Vehicle number normalised (uppercase, no spaces) and matched against Indian format `^[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4}$` (TS/TG/AP etc.).
- Reject/strip anything that looks like Aadhaar (12 digits), OTP, PAN (`[A-Z]{5}\d{4}[A-Z]`), card numbers; never store them.
- Dates in IST, preferred dates in the future.

`is_stale`: days since `stage_updated_at` > threshold for that stage in Ravi's Brain timelines.

## WhatsApp templates (submit as Utility, in te/hi/en)

| Template | To | Body (English) |
|---|---|---|
| `request_received` | customer | Hi {{1}}, we have received your {{2}} request. Please send these documents here: {{3}}. – Vennela Associates |
| `slot_confirmed` | customer | Hi {{1}}, your {{2}} is booked on {{3}} at {{4}}, {{5}}. Please bring: {{6}}. |
| `slot_reminder` | customer | Reminder: your {{1}} is tomorrow, {{2}} at {{3}}, {{4}}. |
| `status_update` | customer | Hi {{1}}, update on your {{2}}: {{3}}. |
| `card_ready` | customer | Hi {{1}}, your {{2}} has arrived at our office. Please contact us to collect it. |
| `callback_promise` | customer | Hi {{1}}, thanks for calling. {{2}} will call you back {{3}}. |
| `owner_new_request` | owner | New {{1}} request: {{2}}, {{3}}. Details: {{4}}. Urgent: {{5}} |
| `owner_handoff` | owner | Call back {{1}} ({{2}}). Reason: {{3}}. Urgent: {{4}}. Summary: {{5}} |

Triggers: create_request → `request_received` + `owner_new_request`; stage→slot_booked → `slot_confirmed`; daily 18:00 IST → `slot_reminder` for tomorrow; stage→dispatched → `status_update` with tracking; card_status→at_office → `card_ready` (owner can switch this off); handoff → `owner_handoff` + `callback_promise`.
Incoming WhatsApp media → saved to the customer's open request as a document (status `received`), owner notified. Free-form replies only inside the 24-hour window.
