# CLAUDE.md — Vennela Associates: Ravi agent backend + office app

You are building the software for **Vennela Associates**, an RTA works & insurance agency in Karmanghat, Hyderabad. An AI phone assistant called **Ravi** runs on an external voice platform; you build everything else.

**Read every file in `docs/` (00 → 08) before writing code.** Higher-numbered docs win where they disagree. UI reference: `design/mockup/*.dc.html` (a clickable mockup; read it for layout, content and behaviour — do not reuse its `.dc.html` template syntax).

## What to build (in this repo)

1. **Backend + DB** (doc 04 + doc 07 tables): customers, requests, rto_offices, payments, documents, calls, handoffs, whatsapp_messages, brain_versions, notices, activity, users.
2. **Agent tool API** for the voice platform (doc 04) + **voice platform adapter layer** (doc 02): `generic_json` fully implemented; `huskyvoice`, `sarvam`, `bolna` stubbed with clear TODOs.
3. **Office app** (doc 07) — Jinja2 + HTMX, mobile-first, login required: Today, Ravi's Brain, Customers & documents (stage tracker + document vault + history), Calls, **Register** (per-office cards + payments + hold rule).
4. **Ravi's Brain → prompt builder** (doc 03 "Prompt assembly"), versioning, push via adapter or copy-to-clipboard.
5. **WhatsApp** (doc 04): provider interface; `console` adapter (dev) and `meta` adapter; templates; triggers; 18:00 IST reminder job; incoming media → document vault.
6. **Retention jobs**: scan auto-delete, recording cleanup; daily backup script.
7. **Portal Helper** (doc 08) — **last**, only after 1–6 work and the owner has confirmed flows. Start with the API endpoints; the Chrome extension is a separate folder `portal-helper/`.

## Golden rules — enforce in code, not only in prompts
- Agent-facing API never returns money fields (total, paid, balance, challan amount).
- Never store or log Aadhaar/PAN/OTP/card/UPI-like values from agent input; strip them in validators.
- Owner-only actions: stage changes beyond `received`, slot, tracking, all money, card status.
- Hand-over refused (409) while balance > 0.
- Every mutation writes an `activity` row with before/after.
- Portal Helper: no CAPTCHA/OTP/payment/final-submit automation, no polling (doc 08).
- Document scans encrypted at rest; only logged-in users can view; access logged.

## Stack & conventions
Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, Jinja2, HTMX, APScheduler, pytest, httpx. Config via `.env` (`.env.example` from doc 02). Timezone Asia/Kolkata. Phones E.164; display masked. Money in integer rupees. Docker Compose (app + Caddy) for deployment.

Suggested layout:
```
app/
  main.py  config.py  security.py
  db/ (models.py, session.py, migrations/)
  api/agent.py  api/helper.py  webhooks/voice.py  webhooks/whatsapp.py
  voice_platform/ (base.py, generic_json.py, huskyvoice.py, sarvam.py, bolna.py)
  brain/ (builder.py, seed.yaml)
  messaging/ (base.py, console.py, meta.py, templates.py, triggers.py)
  services/ (requests.py, register.py, documents.py, activity.py, retention.py)
  web/ (routes/, templates/, static/)
scripts/ (seed_demo.py, simulate_call.py, backup.sh)
tests/ (unit/, scenarios/)
portal-helper/   # later
```

## Build order (commit after each step; run tests; summarise what works and what is stubbed)
1. Skeleton, config, models, migrations, `seed_demo.py` (data like the mockup: 3 offices, ~10 customers, requests in every stage, payments in every state).
2. Auth (owner + builder users), base layout, nav.
3. Register page + services (offices, payments, card status, hold rule, summaries, filters, CSV export).
4. Customers & documents page (stage tracker, document vault with encrypted uploads, history).
5. Today page + search.
6. Agent tool API + validators + `generic_json` adapter + `simulate_call.py` + scenario tests 1–14.
7. Calls page + call_ended webhook.
8. Ravi's Brain editor + prompt builder + versions + copy/push.
9. WhatsApp console adapter + triggers + reminder job; then Meta adapter + webhook.
10. Retention jobs, backup, Docker + Caddy, README for deployment.
11. (Later) Portal Helper API + Chrome extension, after owner confirms flows.

## Ask the builder (Dell) before
Choosing a voice platform payload format, sending any real WhatsApp message, deploying, deleting data, or anything the docs leave open.
