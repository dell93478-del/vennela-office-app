# 06 — Decision: use an existing voice platform (28–29 Nov 2026)

## Decision

Use proven existing tools wherever possible, even if they cost more, so the agent helps the business quickly and reliably. We do **not** build telephony, speech-to-text, text-to-speech or interruption handling.

## Platform trials so far

| Platform | Result |
|---|---|
| **HuskyVoice** | Preferred. Kept Telugu flow; spoke only the English words in English. Voice slightly choppy. Has inbound number setting, callback scheduling, call analysis sent to email/WhatsApp (+91 supported), appointments, workflows. Trial plan locks some editing. Still to confirm: Indian +91 inbound number, mid-call external tools/webhooks, prompt API, price. |
| Sarvam Voice Agents | Switched from Telugu to English whenever a vehicle number was spoken. Not chosen unless that is fixed. |
| Bolna | Not yet tested. Fallback. |

## What we build

1. Business backend + tool API for the platform (docs 02, 04).
2. Office app (doc 07).
3. WhatsApp automation (doc 04).
4. Ravi's Brain → prompt builder → push/copy to platform (docs 03, 07).
5. Later: Portal Helper (doc 08).

## If the platform cannot call our tools mid-call

Ravi runs on the prompt alone (takes requests, promises callbacks); our backend ingests post-call summaries via webhook, email parsing or API polling and creates requests/handoffs. The office app still works fully. Keep the adapter layer so tool calling can be switched on when available.
