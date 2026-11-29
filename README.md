# Vennela Associates — Ravi agent backend + office app

Spec: `CLAUDE.md`, `docs/00–09` (doc 09 overrides; `docs/SRS.md` is referenced but **not in this folder yet**),
UI reference `design/mockup/`. The voice conversation runs on an external platform (doc 06); this repo is
everything else: Ravi's tool API, call webhooks, WhatsApp, and the owner's office app.

## Run it locally (Windows / PowerShell)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env     # fill SESSION_SECRET, FILE_ENCRYPTION_KEY, VOICE_TOOL_SECRET, OWNER_NAME, OWNER_PHONE
.\.venv\Scripts\python.exe scripts\seed_demo.py      # optional demo data; logins go to data\demo_logins.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000 and log in. For a real login instead of the demo ones:
`python scripts/create_user.py owner you@example.com "Your Name"` (password asked twice, stored with Argon2).
The database is migrated automatically on start (Alembic). Tests: `.\.venv\Scripts\python.exe -m pytest -q`.

## Office app (doc 07 + doc 09)

| Page | What it does |
|---|---|
| **Today** | Calls today, callbacks (urgent / normal / low, "Mark called"), **New from Ravi — review** (Confirm), requests waiting for documents, slots today/tomorrow, search, **+ New entry** |
| **Ravi's Brain** | Greeting te/hi/en (must say AI + recorded), per service: **stages**, documents, typical time, how Ravi explains it, per-stage time and follow-up days; FAQ; notices with dates; office info; locked safety rules; **Update Ravi** → version + prompt to copy (or push via adapter); versions with diff and restore |
| **Customers & documents** | People (a phone can belong to several people; RC transfers record seller + buyer); per request: stage tracker for that service, move to next stage (slot / tracking inputs, WhatsApp sent automatically), document vault (Missing → Received → Verified → Sent to RTO → Original returned), encrypted uploads, history; delete customer (owner only) |
| **Calls** | List with filters; recording, summary, next step, transcript with English lines, what Ravi did |
| **Register** | Office tabs, summary (cards at office, ready, on hold, balance to collect), filters, CSV export; detail: payments timeline, add payment / balance paid in full, **reverse** a payment or record an **adjustment** (note required — payments are never edited or deleted), card received, hand over (blocked while balance due; owner may hand over with a typed reason, audited), Send receipt / Send balance reminder on WhatsApp (only when pressed) |
| **Settings** | Business name, owner name/phone, hours, language, card-ready WhatsApp on/off, how long to keep scans and recordings |

Roles: **owner** — everything; **builder** — everything except money (view only) and deleting customers.
Every change writes an audit row (`activity`) with before/after.

## Ravi's tool API (doc 04)

Header `X-Tool-Secret: <VOICE_TOOL_SECRET>` (alias `X-Agent-Secret`, or `Authorization: Bearer`). Requests go
through the voice-platform adapter (`VOICE_PLATFORM`): `generic_json` works; `huskyvoice`, `sarvam`, `bolna`
are stubs until the platform's formats are confirmed. Responses carry a speakable `say_hint` and **never any
money field**.

| Endpoint | Notes |
|---|---|
| `POST /api/agent/find_customer_requests` | by phone → every request of every customer linked to that phone (asks "which one" if several); or by vehicle / application no. / name |
| `POST /api/agent/get_request_status` | stage, stage date, slot, tracking last 4, card status, timeline hint, `is_stale`, `should_handoff` |
| `POST /api/agent/create_request` | 400 + `missing_fields` if incomplete; Aadhaar/PAN/OTP/card/UPI values stripped, never stored; creates parties; request is **pending review** |
| `POST /api/agent/update_request_fields` | adds details only (no stage, slot, tracking or money) |
| `POST /api/agent/get_document_checklist` | from the published Brain |
| `POST /api/agent/handoff_to_owner` | `urgent: bool` or `priority`; alerts owner + callback promise on WhatsApp |
| `POST /webhooks/voice/call_ended` | stores call, transcript, recording URL; duplicate events ignored; new need without a request → callback |

`python scripts/simulate_call.py` plays a call against a running server. `python scripts/build_prompt.py`
prints the prompt Ravi would get from the current draft.

**Platform setup checklist:** set the first message to the Brain greeting (AI + recorded); pass the caller's
number; if the platform can call tools, point them at the endpoints above with the secret header; post call
summaries to `call_ended` with `intent` (`ll` | `dl` | `rc_transfer` | … | `status` | `other`), `outcome`,
`sentiment` (`calm` | `worried` | `angry`), `language`, `next_step`, `transcript`, `recording_url`.
If it can't call tools mid-call (doc 09 C15), Ravi runs from the prompt alone and `call_ended` still creates callbacks.

## Data rules

- Money is integer rupees; totals are always computed from payment rows.
- Stages and documents are per service (`service_types`). The office uses them immediately; Ravi's answers
  use the version saved by **Update Ravi**. A stage that requests are currently in can't be removed.
- Scans are encrypted with `FILE_ENCRYPTION_KEY` (dev: a key file is created in `data/`). **Back the key up**.
  Scans are deleted *N* days after the work is done (Settings, default 180); recordings after *N* days; transcripts kept.
- Daily jobs at 18:00 IST: slot reminders, scan and recording clean-up. Failed WhatsApp sends retry every
  2 minutes with backoff, at most 3 attempts.
- Backups: `python scripts/backup.py` (SQLite online backup + files folder, keeps 14). Copy `backups/`
  off the server. Postgres: `pg_dump` (see the script). Monthly restore test is manual.

## Not done / decisions left

- **SRS.md is not in `docs/`** — business rules, phase order and SRS §19 acceptance criteria are not checked against it yet.
- WhatsApp provider: only `console` (records, sends nothing). Meta/BSP adapters, the incoming webhook
  (signature check, media download → document vault) and template approval are not done.
- Voice platform adapters other than `generic_json`; pushing the prompt by API.
- PostgreSQL: column types are portable, but only SQLite has been run.
- Docker Compose + Caddy deployment, off-server backup copy, health alerts.
- Portal Helper (doc 08) — later phase.
- HTMX is not used (plain forms + a little JavaScript); fonts load from Google Fonts.
