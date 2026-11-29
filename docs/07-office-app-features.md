# 07 — Office App Features (owner dashboard)

UI reference: `../design/mockup/` (open the live clickable version at https://claude.ai/artifact/7D749N5hgKdW3DwxxjJsYn). Match its information layout, colours (deep teal #0B6B64 / dark nav #10302D / urgent orange #8A3108 on #FDEDE4 / ground #F4F6F5) and mobile behaviour; build it with Jinja2 + HTMX, not by copying the `.dc.html` runtime syntax.

Menu: **Today · Ravi's Brain · Customers & documents · Calls · Register**. Mobile-first: menu stacks on phone; tables scroll horizontally; touch targets ≥ 44 px. All UI text in English for v1, with customer-facing content (greetings, FAQ) in te/hi/en.

## 1. Today
- Summary: calls today (answered by Ravi), callbacks due (urgent count), new requests (waiting for documents), RTO slots today/tomorrow.
- Callbacks list, urgent first; "Mark called" (resolves handoff, logs activity).
- New requests from Ravi (link to customer page), document progress ("3 of 6 documents").
- Slots today/tomorrow; note that reminders go out at 18:00.
- Global search: name, phone, vehicle number, application number.

## 2. Ravi's Brain (owner controls what Ravi says)
- Greeting in Telugu / Hindi / English (must mention AI + recording; validator warns if missing).
- Services tabs (LL, DL, RC transfer, Challan, Insurance, Duplicate RC, Loan removal, …): documents list (add/remove/reorder), typical time, process explanation, stale threshold per stage.
- FAQ: question → owner's answer; add/edit/delete.
- Notices for callers with start/end date (e.g. "RTO server slow this week").
- Office info: address, timings, holidays.
- Safety rules shown read-only (locked; from doc 03 "Never").
- **Update Ravi**: builds prompt (doc 03 assembly), saves a version, pushes via platform adapter or shows "Copy prompt" + "Copy greeting" if manual.
- Versions list with author, note, date; view diff; restore.

## 3. Customers & documents
- Customer header: name, phone, language, counts; Call (tel:) and WhatsApp buttons.
- Each request: 7-stage tracker; slot date/time + office inputs; "Move to next stage" (owner-only stages enforced; triggers WhatsApp).
- **Document vault per request**: checklist generated from the service's documents in Ravi's Brain; each item status **Missing → Received → Verified → Sent to RTO → Original returned**; source (WhatsApp / upload / office); upload; preview (logged-in only); auto-delete date shown.
- History timeline: calls (link to recording), WhatsApp in/out, owner actions, document changes, past requests.

## 4. Calls
- List: caller, time, topic, outcome (colour), language, duration; filters (date, outcome, language, needs callback).
- Detail: recording player, summary, "next step for you", transcript (speaker-labelled; English translation shown under te/hi lines when available), actions Ravi took (tool calls), link to customer/request.

## 5. Register (replaces the paper notebooks)
- **Office tabs**: All offices + one per RTO office (owner adds/renames/deactivates offices). Each office keeps its own counts.
- **Table, one row per job**: came-in date, customer (opens detail), work, vehicle no./application no., office, card status, total, paid, balance, payment status. Right-aligned tabular money columns. Horizontal scroll on phone.
- **Card status**: Applied · waiting → **At our office** (card_received_at) → **Handed to customer** (handed_over_at).
- **Payments**: total charge (owner), any number of payments (date, amount, cash/UPI/bank, note); balance = total − paid; status Not paid / Part paid / Fully paid.
- **Hold rule**: card at office and balance > 0 → red "Keep the card — ₹X balance must be collected before handing over"; hand-over action disabled (also enforced in API: 409).
- **Summary per selected office**: cards at our office (RC vs licence), ready to hand over (fully paid), on hold (balance due), total balance to collect (and number of customers).
- Filters: work type (All / RC / Licence), card status, payment status, date range. Export CSV per office/month.
- Detail panel: timeline (came in, applied, each payment, card received, handed over) + actions: Card received at office, Add payment (amount + mode), Balance paid in full, Hand over card.
- "+ New entry" for walk-in customers (creates customer + request without a call).

## Data kept
| Data | Retention |
|---|---|
| Customers, requests, register entries, payments, audit log | Permanent (until customer asks to delete) |
| Document scans | Job done + 6 months, then auto-delete (row kept, status `deleted`) |
| Call recordings | 6 months; transcripts/summaries kept |
| Ravi's Brain versions | All |
| Backups | Daily, off-server |

## Additional tables
```sql
rto_offices (id PK, name, code, active, created_at)
payments (id PK, request_id FK, amount_inr INTEGER > 0, mode /*cash|upi|bank|other*/,
          paid_at, note, recorded_by, created_at)
documents (id PK, request_id FK, kind, label, status /*missing|received|verified|sent_to_rto|
           original_returned|deleted*/, file_path NULL, mime, source /*whatsapp|upload|office*/,
           received_at, verified_at, sent_at, returned_at, delete_after, created_at)
brain_versions (id PK, version INTEGER, content_json, prompt_text, note, author,
                created_at, pushed_at, push_result)
notices (id PK, text_te, text_hi, text_en, active_from, active_until, created_at)
activity (id PK, actor /*ravi|owner|builder|whatsapp|system*/, action, entity, entity_id,
          before_json, after_json, created_at)   -- every mutation writes one row
users (id PK, name, email, password_hash, role /*owner|builder*/, created_at)
```

## Roles
- **owner**: everything.
- **builder** (Dell): everything except deleting customers and editing payments (view only).
