# 02 — Architecture (current)

The original plan built our own telephony + speech pipeline (Exotel streaming, Sarvam STT/TTS, VAD, barge-in). **That is cancelled** (doc 06). The voice conversation runs on an external platform. We build the business backend, office app, WhatsApp automation and, later, the Portal Helper.

## Components

```
Customer phone ──calls──► Owner's Jio/Airtel mobile
                              │ conditional call forwarding (busy / no answer / unreachable)
                              ▼
                 Voice platform number (HuskyVoice or alternative)
                 Ravi: speech, voice, interruptions, recording, transcript
                    │  tool calls during call (HTTPS, shared secret)
                    │  call-ended webhook after call
                    ▼
┌──────────────────────────── Our backend (FastAPI) ────────────────────────────┐
│ api/agent/*        tool API used by Ravi during calls                          │
│ webhooks/voice     call summaries, transcripts, recording URLs                │
│ webhooks/whatsapp  incoming messages + documents, delivery statuses           │
│ office app (UI)    Today · Ravi's Brain · Customers · Calls · Register         │
│ brain/             builds Ravi's prompt from owner's knowledge; pushes it      │
│ messaging/         WhatsApp templates + triggers + daily reminders            │
│ storage/           documents (encrypted), recordings                          │
│ db/                SQLite: customers, requests, payments, documents, calls…   │
│ api/helper/*       data for the Portal Helper extension (later)               │
└────────────────────────────────────────────────────────────────────────────────┘
                    ▲
                    │ owner's browser
      Office app (phone + laptop)   ·   Portal Helper extension on Sarathi/Vahan (later)
```

## Call lifecycle (with platform)

1. Call arrives at the platform number (forwarded). Platform starts Ravi with the greeting and the prompt last pushed from Ravi's Brain. Caller number is passed as a variable.
2. Ravi calls `POST /api/agent/find_customer_requests` with the caller phone to recognise returning customers.
3. During the call Ravi uses the tool API (doc 04) to read status, create requests, fetch document checklists, hand off.
4. After the call the platform posts to `POST /webhooks/voice/call_ended` (or our adapter polls its API). We store transcript, summary, next step, recording URL; link to customer and request; create a handoff if a new need was not captured.
5. WhatsApp triggers fire (request received, owner alert, callback promise).

If the chosen platform cannot call external tools during a call, fall back to: post-call webhook → we parse the summary/fields → create request + alert owner; status answers then come from the prompt only ("owner will call back"). The adapter layer must support both modes.

## Platform adapter

`app/voice_platform/base.py` defines:

```python
class VoicePlatform(Protocol):
    def parse_tool_call(self, request) -> ToolCall: ...           # platform payload → our ToolCall
    def format_tool_result(self, result: dict) -> Response: ...    # our result → platform response
    def parse_call_ended(self, request) -> CallRecord: ...         # webhook payload → CallRecord
    async def push_agent_config(self, prompt: str, greeting: dict[str, str]) -> PushResult: ...
```

Adapters: `huskyvoice.py`, `sarvam.py`, `bolna.py`, `generic_json.py` (for testing). Payload formats are unknown until the platform is chosen: implement `generic_json` fully, stub the others with TODOs and clear `NotImplementedError` messages. `push_agent_config` may return `manual_required` with the text to copy if the platform has no API.

## Security

- Tool API and webhooks require a shared secret header; reject otherwise. Verify WhatsApp `X-Hub-Signature-256`.
- Office app: login (owner + builder accounts), bcrypt passwords, secure session cookies, HTTPS only, rate-limited login.
- Document scans encrypted at rest (Fernet key from env); served only to logged-in users; access logged.
- Never log secrets; mask phone numbers in logs (`98xxx xx552`).
- Per-customer data export and delete.

## Deployment

- Dev: local + cloudflared/ngrok tunnel for webhooks; `console` WhatsApp adapter; `generic_json` voice adapter.
- Prod: one VPS in an India region, Docker Compose (app + Caddy), daily backup of DB + files to off-server storage, `/healthz`, error alert to owner/builder WhatsApp.

## Configuration (.env)

```
APP_SECRET_KEY, SESSION_SECRET, FILE_ENCRYPTION_KEY
DATABASE_URL=sqlite:///data/vennela.db
STORAGE_DIR=./data/files
TIMEZONE=Asia/Kolkata
BUSINESS_NAME="Vennela Associates", OWNER_NAME, OWNER_PHONE, CITY=Hyderabad
VOICE_PLATFORM=generic_json|huskyvoice|sarvam|bolna
VOICE_TOOL_SECRET, VOICE_PLATFORM_API_KEY, VOICE_AGENT_ID
WHATSAPP_PROVIDER=console|meta|bsp
WA_PHONE_NUMBER_ID, WA_ACCESS_TOKEN, WA_VERIFY_TOKEN, WA_APP_SECRET
```
