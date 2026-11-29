"""Ravi's Brain: what Ravi knows and says (doc 03 "Prompt assembly", doc 07 §2).

The owner edits a *draft* (stored in app_settings). "Update Ravi" validates it, builds the prompt,
saves a numbered version and pushes it to the voice platform (or hands back text to copy).
Ravi's tool API (document lists, timelines, stale thresholds) reads the latest *published* version."""
from __future__ import annotations

import copy
import difflib
import json
import re
from datetime import date

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.db.models import AppSetting, BrainVersion, Notice
from app.domain import activity
from app.domain.business import Biz, get_biz
from app.domain.stages import allowed_stages, documents_live, flow_for, stage_label
from app.domain.validators import REQUIRED_FIELDS, SERVICE_LABELS, SERVICES, describe_missing
from app.timeutil import local_today, utcnow

DRAFT_KEY = "brain_draft"
PLACEHOLDER_RE = re.compile(r"\[[^\]\n]{1,40}\]")
PROMPT_WARN_CHARS = 16000

LOCKED_RULES = [
    "Never ask for or accept an OTP, Aadhaar number, PAN number, password, or bank, card or UPI details. "
    "If a caller starts reading one, stop them: \"Please don't share that with me. {owner} will call you when it's needed.\"",
    "Never take payment, and never quote fees, charges, challan amounts or balances. {owner} tells the customer.",
    "Never promise a slot date unless get_request_status returned it.",
    "Never guess or invent a status, rule or timeline. If you don't know, say so and call handoff_to_owner.",
    "Never claim to be human. You are Ravi, an AI assistant.",
    "Never give legal advice.",
]
# Short versions shown (locked) on the Brain page.
LOCKED_RULES_SHORT = [
    "Never asks for OTP, Aadhaar, PAN, bank or UPI details",
    "Never takes payment or quotes fees",
    "Never promises a slot date you didn't enter",
    "Never guesses a status: calls you back instead",
    "Always says it is an AI and the call is recorded",
]

LANGUAGE_RULES = """- Start in Telugu. Reply in the language (or mix) of the caller's last full sentence.
- Vehicle numbers, application numbers and RTO words (RC, licence, slot, challan, insurance) are in English letters. Never switch language because of them.
- Read vehicle and application numbers back digit by digit.
- If you could not understand twice, ask: "Should I speak in Telugu, Hindi or English?\""""

TONE_RULES = """- Calm, warm, respectful: "garu" in Telugu, "ji" in Hindi, "sir/madam" in English. Male voice.
- Empathy before information ("I understand, waiting this long is worrying").
- Never blame the customer, the RTO or the government. Never argue.
- Be concrete: exact stage, date or next action. 1–3 sentences per reply, one question at a time.
- You may explain processes, documents and typical timelines from KNOWLEDGE in your own words, but never go beyond it."""

TOOLS_TEXT = """- find_customer_requests: at the start of every call with the caller's phone ({caller_phone}); later with vehicle number, application number or name if needed. Several requests → ask which one.
- get_request_status: before saying anything about a request's status. Use its say_hint. If should_handoff is true, call handoff_to_owner.
- create_request: after collecting and reading back all required fields. If it returns missing_fields, ask for them.
- get_document_checklist: when the caller asks what documents are needed.
- handoff_to_owner: whenever the HANDOFF rules apply."""

HANDOFF_TEXT = """Call handoff_to_owner and promise a callback from {owner} when: the caller asks for {owner} or a human; is still angry after one calming attempt; asks about money, fees, refunds, complaints, legal, police or accident matters; you failed to understand twice; the status is unknown, stale or on hold; or a factual question is not covered by KNOWLEDGE. Use urgent=true for anger, complaints, or a slot within 48 hours."""

SEED: dict = {
    "greeting": {
        "te": "నమస్కారం, వెన్నెల అసోసియేట్స్ కి కాల్ చేసినందుకు ధన్యవాదాలు. నేను రవి, AI అసిస్టెంట్‌ని. ఈ కాల్ రికార్డ్ అవుతుంది. మీకు ఎలా సహాయం చేయగలను?",
        "hi": "नमस्ते, वेन्नेला एसोसिएट्स को कॉल करने के लिए धन्यवाद। मैं रवि हूँ, एक AI असिस्टेंट। यह कॉल रिकॉर्ड हो रही है। मैं आपकी कैसे मदद कर सकता हूँ?",
        "en": "Hello, thank you for calling Vennela Associates. I'm Ravi, an AI assistant. This call is recorded. How can I help you?",
    },
    "services": {
        "ll": {"documents": ["Form 2", "Age proof", "Address proof", "Passport size photos"],
               "process": "We apply online, book your learner licence test slot and send you the date on WhatsApp. Bring the original documents on the test day."},
        "dl": {"documents": ["Valid learner licence (30+ days old)", "Form 1", "Form 2", "Age proof", "Address proof"],
               "process": "Once your learner licence is 30 days old we book your driving test. After you pass, the card is printed and sent by speed post."},
        "rc_transfer": {"documents": ["Form 29 and Form 30 (signed)", "Original RC", "Valid insurance", "Valid PUC",
                                      "PAN of buyer and seller (or Form 60/61)", "Buyer address proof", "Bank NOC if there was a loan"],
                        "process": "Seller and buyer sign the forms. We apply online, book the slot and track it until the new RC is posted to the buyer."},
        "hypothecation_removal": {"documents": ["Form 35 (from the bank)", "Bank NOC", "Original RC", "Insurance", "ID proof"],
                                  "process": "After the loan is closed, the bank gives Form 35 and an NOC. We apply to remove the loan from the RC."},
        "duplicate_rc": {"documents": ["Form 26", "Police FIR copy", "PUC", "Financier attestation if financed"],
                         "process": "We apply for a duplicate RC with the FIR copy and track it until the new RC arrives."},
        "rc_address_change": {"documents": ["Form 33", "Original RC", "New address proof", "Financier NOC if financed"],
                              "process": "We apply to change the address on your RC and track it until the updated RC arrives."},
        "challan": {"documents": ["Vehicle number or challan number"],
                    "process": "We check the challan and {owner} will contact you with the details. {owner} handles the payment."},
        "insurance": {"documents": ["Old policy (if renewal)", "RC copy"],
                      "process": "We compare plans and send you the options on WhatsApp."},
        "other": {"documents": [], "process": ""},
    },
    "faq": [
        {"q": "Can I do RC transfer if there is a bank loan?",
         "a": "First the loan must be closed and the bank's NOC and Form 35 taken. Then we remove the loan from the RC and do the transfer."},
        {"q": "What are your charges?",
         "a": "Ravi does not quote fees. {owner} will tell you the exact charges on the callback."},
    ],
    "office": {"address": "Karmanghat, Hyderabad", "timings": "", "holidays": ""},
    "rules": {"dl_min_days_after_ll": 30, "stale_default_days": 7},
}
for _k, _svc in SEED["services"].items():
    _svc.pop("documents", None)  # documents + stages live in service_types (doc 09 B8); snapshotted on publish
    _svc.setdefault("typical_time", "")
    _svc.setdefault("stage_times", {})
    _svc.setdefault("stale_days", {})
    _svc["confirmed"] = False  # draft from public guides (doc 05) — owner to confirm


# ---------------------------------------------------------------- storage

def seed_content() -> dict:
    return copy.deepcopy(SEED)


def _normalise(content: dict) -> dict:
    """Fill keys missing from older drafts so templates and the builder never KeyError."""
    out = seed_content()
    out["greeting"].update(content.get("greeting") or {})
    for k in SERVICES:
        svc = (content.get("services") or {}).get(k)
        if svc:
            out["services"][k].update(svc)
    if "faq" in content:
        out["faq"] = content["faq"]
    out["office"].update(content.get("office") or {})
    out["rules"].update(content.get("rules") or {})
    return out


def _strip_snapshot(content: dict) -> dict:
    for svc in content["services"].values():
        svc.pop("documents", None)
        svc.pop("stages", None)
    return content


def get_draft(db: Session) -> dict:
    """The owner's working copy (without documents/stages, which live in service_types)."""
    row = db.get(AppSetting, DRAFT_KEY)
    if row is None:
        latest = latest_version(db)
        return _strip_snapshot(_normalise(latest.content)) if latest else seed_content()
    return _strip_snapshot(_normalise(json.loads(row.value)))


def publishable(db: Session) -> dict:
    """Draft + a snapshot of every service's live stages and documents: what "Update Ravi" saves."""
    content = get_draft(db)
    for code, svc in content["services"].items():
        svc["documents"] = documents_live(db, code)
        svc["stages"] = flow_for(db, code)
    return content


def save_draft(db: Session, content: dict, *, actor: str, who: str | None, what: str) -> None:
    before = get_draft(db)
    row = db.get(AppSetting, DRAFT_KEY)
    value = json.dumps(_strip_snapshot(_normalise(content)), ensure_ascii=False)
    if row is None:
        db.add(AppSetting(key=DRAFT_KEY, value=value))
    else:
        row.value = value
    activity.log(db, actor=actor, who=who, action=f"brain_{what}", entity="brain",
                 before=_section(before, what), after=_section(content, what))
    db.commit()


def _section(content: dict, what: str):
    if what.startswith("service:"):
        return (content.get("services") or {}).get(what.split(":", 1)[1])
    return content.get(what) if what in content else None


def latest_version(db: Session) -> BrainVersion | None:
    return db.query(BrainVersion).order_by(BrainVersion.version.desc()).first()


def current(db: Session) -> dict:
    """What Ravi knows now: the latest published version, else the draft/seed."""
    v = latest_version(db)
    return _normalise(v.content) if v else get_draft(db)


def has_unpublished_changes(db: Session) -> bool:
    v = latest_version(db)
    return v is None or _normalise(v.content) != publishable(db)


# ---------------------------------------------------------------- lookups used by the agent API

def documents_for(db: Session, service: str) -> list[str]:
    """Documents Ravi tells callers: the published snapshot (office checklists use service_types live)."""
    v = latest_version(db)
    if v is not None:
        snap = (v.content.get("services") or {}).get(service, {})
        if "documents" in snap:
            return list(snap["documents"] or [])
    return documents_live(db, service)


def stage_time(db: Session, service: str, stage: str) -> str | None:
    value = (current(db)["services"].get(service, {}).get("stage_times") or {}).get(stage)
    return str(value).strip() or None if value else None


def stale_after_days(db: Session, service: str, stage: str) -> int | None:
    brain = current(db)
    value = (brain["services"].get(service, {}).get("stale_days") or {}).get(stage)
    if value in (None, ""):
        value = brain["rules"].get("stale_default_days")
    return int(value) if value not in (None, "") else None


def dl_min_days_after_ll(db: Session) -> int | None:
    v = current(db)["rules"].get("dl_min_days_after_ll")
    return int(v) if v not in (None, "") else None


def active_notices(db: Session, today: date | None = None) -> list[Notice]:
    today = today or local_today()
    return (db.query(Notice)
            .filter(or_(Notice.active_from.is_(None), Notice.active_from <= today))
            .filter(or_(Notice.active_until.is_(None), Notice.active_until >= today))
            .order_by(Notice.id).all())


# ---------------------------------------------------------------- validation + prompt

_AI_WORDS = ("AI",)
_RECORD_WORDS = ("record", "రికార్డ్", "रिकॉर्ड")


def greeting_warnings(greeting: dict) -> list[str]:
    out = []
    names = {"te": "Telugu", "hi": "Hindi", "en": "English"}
    for lang, name in names.items():
        text = (greeting.get(lang) or "").strip()
        if not text:
            out.append(f"{name} greeting is empty.")
            continue
        if not any(w in text for w in _AI_WORDS):
            out.append(f"{name} greeting must say Ravi is an AI assistant.")
        if not any(w.lower() in text.lower() for w in _RECORD_WORDS):
            out.append(f"{name} greeting must say the call is recorded.")
    return out


def find_placeholders(content: dict) -> list[str]:
    found = []

    def walk(path, v):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(f"{path}.{k}" if path else k, x)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(f"{path}[{i}]", x)
        elif isinstance(v, str):
            for m in PLACEHOLDER_RE.findall(v):
                found.append(f"{path}: {m}")

    walk("", content)
    return found


def publish_problems(content: dict) -> list[str]:
    """Problems that block "Update Ravi"."""
    problems = greeting_warnings(content.get("greeting") or {})
    for p in find_placeholders(content):
        problems.append(f"Fill in the placeholder {p} — Ravi would say it out loud.")
    return problems


def _owner(text: str, biz: Biz) -> str:
    return text.replace("{owner}", biz.owner_name)


def build_prompt(db: Session, content: dict, biz: Biz | None = None, today: date | None = None) -> str:
    biz = biz or get_biz(db)
    today = today or local_today()
    c = _normalise(content)

    services_lines = []
    knowledge_lines = []
    for key in SERVICES:
        svc = c["services"][key]
        label = SERVICE_LABELS[key]
        required = ["_or_".join(r) if isinstance(r, tuple) else r for r in REQUIRED_FIELDS[key]]
        services_lines.append(f"- {label} ({key}): required fields: {', '.join(required)} "
                              f"(ask for: {describe_missing(required)})")
        parts = [f"### {label}"]
        docs = svc["documents"] if "documents" in svc else documents_live(db, key)
        stages = svc["stages"] if "stages" in svc else flow_for(db, key)
        if docs:
            parts.append("Documents: " + "; ".join(docs))
        parts.append("Stages: " + " → ".join(stage_label(s) for s in stages))
        if svc.get("typical_time"):
            parts.append(f"Typical time: {svc['typical_time']}")
        stage_times = {s: t for s, t in (svc.get("stage_times") or {}).items() if t and s in stages}
        for s, t in stage_times.items():
            parts.append(f"After '{stage_label(s)}': usually {t}")
        if svc.get("process"):
            parts.append(f"How to explain it: {_owner(svc['process'], biz)}")
        if len(parts) > 1:
            knowledge_lines.append("\n".join(parts))

    office = c["office"]
    office_lines = [f"Address: {office.get('address') or biz.area + ', ' + biz.city}"]
    if office.get("timings"):
        office_lines.append(f"Timings: {office['timings']}")
    if office.get("holidays"):
        office_lines.append(f"Holidays: {office['holidays']}")

    notices = active_notices(db, today)
    notice_lines = []
    for n in notices:
        texts = " / ".join(t for t in (n.text_en, n.text_te, n.text_hi) if t)
        until = f" (until {n.active_until.strftime('%d %b')})" if n.active_until else ""
        notice_lines.append(f"- {texts}{until}")

    faq_lines = [f"Q: {f['q']}\nA: {_owner(f['a'], biz)}" for f in c["faq"] if f.get("q") and f.get("a")]

    rules = c["rules"]
    extra = []
    if rules.get("dl_min_days_after_ll"):
        extra.append(f"A driving test can be booked only {rules['dl_min_days_after_ll']} days after the learner licence is issued.")

    sections = [
        f"You are Ravi, the phone assistant for {biz.business_name}, an RTA works and insurance agency in "
        f"{biz.area}, {biz.city}, run by {biz.owner_name}. You are an AI assistant, not a human, and not a government office.",
        "GREETING (say first, in the caller's language; Telugu by default):\n"
        + "\n".join(f"- {lang}: {c['greeting'].get(lang, '')}" for lang in ("te", "hi", "en")),
        "LANGUAGE:\n" + LANGUAGE_RULES,
        "HOW YOU SPEAK:\n" + TONE_RULES,
        "WHAT YOU HELP WITH:\n" + "\n".join(services_lines),
        "TOOLS:\n" + TOOLS_TEXT,
        "STRICT RULES:\n" + "\n".join(f"- {_owner(r, biz)}" for r in LOCKED_RULES),
        "HANDOFF:\n" + _owner(HANDOFF_TEXT, biz),
        "OFFICE:\n" + "\n".join(office_lines),
        "NOTICES (active today):\n" + ("\n".join(notice_lines) if notice_lines else "- none"),
        "KNOWLEDGE — SERVICES:\n" + ("\n\n".join(knowledge_lines) if knowledge_lines else "- none") +
        ("\n" + "\n".join(extra) if extra else ""),
        "KNOWLEDGE — FAQ:\n" + ("\n\n".join(faq_lines) if faq_lines else "- none"),
        f"CLOSING: tell the caller what happens next, who does it and when. Thank the caller.",
    ]
    return "\n\n".join(sections)


# ---------------------------------------------------------------- versions

class PublishBlocked(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def publish(db: Session, *, who: str, actor: str, note: str | None) -> BrainVersion:
    from app.voice_platform import get_platform

    content = publishable(db)
    problems = publish_problems(content)
    if get_biz(db).owner_name == "Owner":
        problems.append("Set your name in Settings first — Ravi tells callers who will call them back.")
    if problems:
        raise PublishBlocked(problems)
    prompt = build_prompt(db, content)
    latest = latest_version(db)
    v = BrainVersion(version=(latest.version + 1) if latest else 1, content_json=json.dumps(content, ensure_ascii=False),
                     prompt_text=prompt, note=(note or "").strip() or None, author=who)
    db.add(v)
    db.flush()
    result = get_platform().push_agent_config(prompt, content["greeting"])
    v.push_result = result.status
    if result.status == "pushed":
        v.pushed_at = utcnow()
    activity.log(db, actor=actor, who=who, action="brain_published", entity="brain_version", entity_id=v.id,
                 after={"version": v.version, "note": v.note, "push": result.status})
    db.commit()
    return v


def restore(db: Session, version: BrainVersion, *, who: str, actor: str) -> list[str]:
    """Restore a version as the draft, including its documents and (if still safe) its stage lists.
    Returns warnings for stage lists that could not be restored because requests are using them."""
    from app.domain.stages import service_type, validate_stage_list

    warnings = []
    for code, svc in (version.content.get("services") or {}).items():
        st = service_type(db, code)
        if st is None:
            continue
        if "documents" in svc:
            st.documents_json = json.dumps(svc["documents"], ensure_ascii=False)
        if "stages" in svc and svc["stages"] != st.stages:
            codes, problems = validate_stage_list(db, code, [stage_label(s) for s in svc["stages"]])
            if problems:
                warnings.append(f"{SERVICE_LABELS.get(code, code)}: stages kept as they are ({problems[0]})")
            else:
                st.stages_json = json.dumps(codes)
    save_draft(db, version.content, actor=actor, who=who, what="restore")
    activity.log(db, actor=actor, who=who, action="brain_restored", entity="brain_version", entity_id=version.id,
                 after={"version": version.version})
    db.commit()
    return warnings


def diff(old: BrainVersion | None, new: BrainVersion) -> str:
    a = (old.prompt_text if old else "").splitlines()
    b = new.prompt_text.splitlines()
    return "\n".join(difflib.unified_diff(a, b, fromfile=f"v{old.version}" if old else "empty",
                                          tofile=f"v{new.version}", lineterm=""))


def prompt_too_long(prompt: str) -> bool:
    return len(prompt) > PROMPT_WARN_CHARS
