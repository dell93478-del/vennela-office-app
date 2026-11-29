# RTO Agent — business backend

This is the backend from spec doc 06: customers, requests, stages, handoffs, the knowledge base,
the tool API the hosted voice agent (Bolna AI or Sarvam Voice Agents) calls during a call,
WhatsApp triggers, and the owner dashboard.

The voice side is not here: phone number, speech, voice, interruptions and recording come from the
platform (doc 06 replaces the self-built Exotel/Sarvam pipeline from docs 02/05).

## Run locally (Windows / PowerShell)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env          # then fill AGENT_API_SECRET, DASHBOARD_USERS, SESSION_SECRET, OWNER_*
.\.venv\Scripts\python.exe scripts\hash_password.py owner   # paste the output into DASHBOARD_USERS
.\.venv\Scripts\python.exe scripts\seed.py                   # optional demo data
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Dashboard: http://localhost:8000/dashboard/ · API docs: http://localhost:8000/docs · Tests: `.\.venv\Scripts\python.exe -m pytest -q`

## Tool API for the voice platform

Every call needs the header `X-Agent-Secret: <AGENT_API_SECRET>` (or `Authorization: Bearer …`).
Only `/webhooks/voice/call_ended` also accepts `?secret=` in the URL, for platforms whose webhooks
cannot send headers; the value is masked in uvicorn's access log. Bodies are JSON. Business
problems return HTTP 200 with `ok: false`. Every response has a short English `say` sentence the
agent can speak (translated). If a status result has `must_handoff: true`, the agent must call
`handoff_to_owner`.

| Endpoint | Body | Notes |
|---|---|---|
| `POST /api/agent/find_customer_requests` | `phone?, vehicle_number?, application_number?, name?` | vehicle/app number win over phone; asks "which one" if several |
| `POST /api/agent/get_request_status` | `request_id` | only source for status; slot only when booked; tracking last 4 only; `timeline_hint`/`is_stale` from `timelines.yaml` |
| `POST /api/agent/create_request` | `service, fields, phone, customer_name?, language?, call_id?` | checks required fields per service, rejects Aadhaar/OTP/card/UPI, ignores retries within 15 min; sends `request_received` + `owner_new_request` |
| `POST /api/agent/update_request_fields` | `request_id, fields` | adds details only; cannot change stage, slot, amount or tracking |
| `POST /api/agent/handoff_to_owner` | `phone, reason, urgent?, note?, request_id?, call_id?` | urgent forced for anger/complaints and slots within 48 h; sends `owner_handoff` + `callback_promise` |
| `POST /api/agent/get_document_checklist` | `service` | from `documents.yaml` |
| `GET  /api/agent/knowledge` | – | knowledge as markdown |
| `POST /webhooks/voice/call_ended` | the platform's payload | common key names accepted, raw payload stored; new-service call with no request creates a handoff |

`python scripts/build_prompt.py` prints the system prompt (doc 03, adapted for the tool API)
with business details and the current knowledge filled in, ready to paste into the platform.
Re-run and re-paste it after the owner changes the knowledge.

### Platform setup checklist

- **Disclosure (golden rule 6):** set the platform's welcome / first message to the disclosure in
  te, hi and en: "Namaste, this is the AI assistant for {business}. This call is recorded to serve
  you better. How can I help you?" The prompt also tells the agent to say it first.
- **Caller number:** pass the caller's number into the prompt's `{caller_phone}` variable.
- **Post-call extraction** must fill these fields in the `call_ended` webhook, with exactly these values,
  or the "nothing is lost" handoff (doc 04) cannot fire:
  - `intent`: `ll` | `dl` | `rc_transfer` | `challan` | `other` (a new service) or `status` | `info` | `handoff`
  - `outcome`: `request_created` | `status_answered` | `handoff` | `info_only` | `dropped`
  - `sentiment`: `calm` | `worried` | `angry`
  - `language`: `te` | `hi` | `en` (`te-IN`, `Telugu` etc. are also accepted)
  - plus `call_id`, caller `phone`, `transcript`, `summary`, `recording_url`, `duration`
- Pass `call_id` to `create_request` and `handoff_to_owner` too, so they are linked to the call.

## What the owner must fill before going live

Knowledge lives in `data/knowledge/` (with the DB, so it is backed up and survives rebuilds). On
first start it is copied from the templates in `app/agent/knowledge/`. Every file is a placeholder
marked **OWNER TO FILL**. The agent reads it
to callers, so nothing was made up: no timelines, documents, offices or FAQ answers.
Two values are defaults to confirm: `stale_after_days.default: 7`, and `rules.dl_min_days_after_ll: 30`
(from the spec). Edit them on the dashboard Knowledge page; YAML is checked before saving.

## Not done yet / decisions left

- **WhatsApp provider**: `WA_PROVIDER=log` records every message (dashboard shows them) but sends nothing.
  Add a class in `app/messaging/providers.py` once Interakt / AiSensy / Gupshup / Meta is chosen.
  Incoming WhatsApp documents need that provider's webhook too.
- **Platform payload formats** (Bolna / Sarvam) are not verified: `call_ended` accepts common key
  names and keeps the raw payload; check it after the first real call.
- The 20 conversation scenarios in doc 05 test the LLM's behaviour and need the platform; the tests
  here cover the backend rules they rely on (no invented status/amount/slot, sensitive data rejected,
  handoffs, stale detection, WhatsApp triggers).
- No post-call LLM summary of our own: the summary comes from the platform's webhook.
- Callback promises use working hours only, not working days: on Saturday evening the agent says
  "tomorrow morning" even if Sunday is closed. Add holidays/weekly off to Settings if that matters.
- DB tables are created at startup (`create_all`); add Alembic when the schema starts changing in production.
- Deployment (India-region VPS, Caddy HTTPS, daily backup of `data/` and `recordings/`) not set up yet.
