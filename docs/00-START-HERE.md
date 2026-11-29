# RTO Voice Agent + Office App — START HERE

Build specification for **Vennela Associates** (RTA works & insurance agency, Karmanghat, Hyderabad). Read every doc in this folder in order before writing code. Where docs disagree, the **higher-numbered doc wins** (06 overrides 02/05 on voice; 07 extends 04 on the dashboard; 08 adds the Portal Helper).

## Documents

| # | Document | What it answers |
|---|---|---|
| 00 | START-HERE (this file) | What we are building, golden rules, stack, glossary |
| 01 | product-spec.md | Users, problems, scope, success criteria |
| 02 | architecture.md | Original self-built voice architecture (**voice parts superseded by 06**) |
| 03 | agent-behaviour.md | How the phone agent "Ravi" talks: persona, languages, flows, handoff, prompt |
| 04 | data-and-tools.md | DB schema, request stages, agent tool API, WhatsApp templates, dashboard basics |
| 05 | build-plan-and-tests.md | Test scenarios, knowledge to collect, things to verify (**phases superseded by 06/CLAUDE.md**) |
| 06 | decision-use-platforms.md | Voice runs on an existing platform; we build only the business backend |
| 07 | office-app-features.md | Office app pages incl. Register (cards + payments per RTO office) |
| 08 | portal-helper.md | Browser helper that pre-fills Sarathi/Vahan forms; owner does OTP/CAPTCHA/payment/submit |

UI reference: `../design/mockup/*.dc.html` (clickable mockup; live version https://claude.ai/artifact/7D749N5hgKdW3DwxxjJsYn).

## One-paragraph summary

Customers call the owner's Jio/Airtel number. Unanswered calls forward to a voice-agent platform number (currently trialling **HuskyVoice**; Sarvam and Bolna were tested — Sarvam switched language on vehicle numbers). The platform runs the AI assistant **Ravi** (male voice, Telugu first, plus Hindi and English). During calls Ravi calls our backend API to find customers, read request status, create requests and hand off to the owner. After calls the platform posts transcript, summary and recording to our webhook. Our **office app** gives the owner: Today view, Ravi's Brain (edit what Ravi says), customers with document vault, calls, and a **Register** that replaces paper notebooks (per RTO office, card status, payments, balances). A later **Portal Helper** pre-fills government portal forms from app data. WhatsApp messages go to customers and the owner automatically.

## Golden rules (never break these)

1. **No payments by the agent.** Ravi never collects, quotes or promises amounts. Payments are recorded only by the owner in the Register.
2. **No OTPs, Aadhaar numbers, passwords, card/UPI numbers** asked for, spoken, stored or logged by the agent.
3. **No CAPTCHA bypass, no OTP automation, no auto-submit, no slot-polling bots** on government portals. The Portal Helper fills fields and attaches files only; the owner completes OTP, CAPTCHA, payment and Submit.
4. **Never invent facts.** Status, dates and timelines come only from the database or the owner's knowledge (Ravi's Brain). Unknown → honest callback + owner alert.
5. **Never confirm a slot date** unless the owner entered it.
6. **Always disclose** at call start: Ravi is an AI assistant and the call is recorded.
7. **Hand off** when asked, when upset, on money/disputes, or after 2 failed understanding attempts.
8. **Log everything:** every change keeps an audit record with before/after.
9. **Hold rule:** a card at the office with balance > 0 cannot be marked handed over.

## Stack

| Layer | Choice |
|---|---|
| Voice conversation | External platform (HuskyVoice preferred; adapter layer so Sarvam/Bolna can be swapped) |
| Backend | Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, APScheduler |
| DB | SQLite (WAL) → Postgres later if needed |
| Office app UI | FastAPI + Jinja2 + HTMX, mobile-first (owner uses phone and laptop) |
| WhatsApp | Provider interface; adapters: console (dev), Meta Cloud API, BSP (Interakt/AiSensy) |
| Files | Local disk in dev; S3-compatible storage in prod; document scans encrypted at rest |
| Portal Helper | Chrome extension (Manifest V3), later phase |
| Hosting | Small VPS in an India region, Docker Compose + Caddy, daily backups |

## Glossary

- **Owner / brother:** runs Vennela Associates; uses the office app.
- **Ravi:** the AI phone assistant.
- **Sarathi:** licence portal (sarathi.parivahan.gov.in). **Vahan:** vehicle registration portal.
- **LL / DL:** learner's licence / driving licence. **RC:** registration certificate.
- **RC transfer:** ownership transfer after sale (Forms 29/30). **Hypothecation removal:** removing a bank loan from the RC (Form 35 + bank NOC).
- **Challan:** traffic fine.
- **Request / job:** one piece of customer work, tracked through stages, card status and payments.
- **RTO office:** the government transport office a job is filed at (the business works with several; each keeps separate records).
