"""Business operations shared by the agent API, the office app and webhooks.

Agent-facing results carry a short English `say_hint` Ravi can speak (translated) and NEVER
contain money fields (golden rule 1): no totals, payments, balances or challan amounts."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.db.models import Activity, Call, Customer, Document, Handoff, Payment, Request, WhatsAppMessage
from app.domain import activity, brain, documents
from app.domain.business import get_biz
from app.domain.stages import (
    TERMINAL_STAGES, StageError, check_stage_change, has_card, item_label, slot_label, stage_label,
)
from app.domain.validators import (
    PROTECTED_KEYS, SERVICE_LABELS, SERVICES, describe_missing, mask_phone, normalize_language,
    normalize_phone, normalize_vehicle_number, parse_date, scan_fields_for_sensitive, speak_identifier,
    strip_sensitive, validate_request_fields,
)
from app.messaging import triggers
from app.timeutil import fmt_date, fmt_time, local_today, to_local, utcnow

log = logging.getLogger("rto.services")

SENSITIVE_HINT = ("Please do not share Aadhaar, PAN, OTP, passwords, bank, card or UPI details on the phone. "
                  "I have not saved them.")
NEW_SERVICE_INTENTS = set(SERVICES) | {"new_request", "new_service"}
DUPLICATE_WINDOW = timedelta(minutes=15)


class NotFound(LookupError):
    pass


class MissingFields(ValueError):
    """create_request without all required fields → HTTP 400 (doc 04)."""

    def __init__(self, result: dict):
        super().__init__("missing fields")
        self.result = result


# ---------------------------------------------------------------- helpers

def upsert_customer(db: Session, phone: str, name: str | None = None, language: str | None = None) -> Customer:
    c = db.query(Customer).filter_by(phone=phone).one_or_none()
    if c is None:
        c = Customer(phone=phone)
        db.add(c)
    if name and not c.name:
        c.name = name.strip()
    language = normalize_language(language)
    if language:
        c.preferred_language = language
    db.flush()
    return c


def get_or_create_call(db: Session, platform_call_id: str | None, phone: str | None, platform: str | None = None) -> Call | None:
    if not platform_call_id:
        return None
    call = db.query(Call).filter_by(platform_call_id=str(platform_call_id)).one_or_none()
    if call is None:
        call = Call(platform_call_id=str(platform_call_id), platform=platform, from_phone=phone, started_at=utcnow())
        if phone:
            c = db.query(Customer).filter_by(phone=phone).one_or_none()
            call.customer_id = c.id if c else None
        db.add(call)
        db.flush()
    return call


def get_request(db: Session, request_id: int) -> Request:
    req = db.get(Request, request_id)
    if req is None:
        raise NotFound(f"request {request_id} not found")
    return req


def stage_dates(db: Session, req: Request) -> dict[str, datetime]:
    dates: dict[str, datetime] = {"received": req.created_at}
    for a in db.query(Activity).filter(Activity.request_id == req.id, Activity.action == "stage_changed").order_by(Activity.id):
        dates[a.after.get("stage")] = a.created_at
    return dates


def _ref(req: Request) -> str:
    if req.vehicle_number:
        return f"vehicle {speak_identifier(req.vehicle_number)}"
    if req.application_number:
        return f"application {speak_identifier(req.application_number)}"
    return f"request number {req.id}"


def _lookup_log(db: Session, action: str, req: Request | None, call: Call | None, after: dict | None = None):
    if call is not None:
        activity.log(db, actor="ravi", action=action, entity="request", entity_id=req.id if req else None,
                     request_id=req.id if req else None, customer_id=req.customer_id if req else call.customer_id,
                     call_id=call.id, after=after)


# ---------------------------------------------------------------- agent tools

def find_customer_requests(db: Session, *, phone: str | None = None, vehicle_number: str | None = None,
                           application_number: str | None = None, name: str | None = None,
                           call_id: str | None = None) -> dict:
    q = db.query(Request).join(Customer).filter(Request.stage != "cancelled")
    used = None
    customer = None
    vn = normalize_vehicle_number(vehicle_number) if vehicle_number else None
    p = normalize_phone(phone) if phone else None
    if vn:
        q, used = q.filter(Request.vehicle_number == vn), "vehicle_number"
    elif application_number:
        q, used = q.filter(Request.application_number == str(application_number).strip().upper()), "application_number"
    elif name and name.strip():
        q, used = q.filter(Customer.name.ilike(f"%{name.strip()}%")), "name"
    elif p:
        q, used = q.filter(Customer.phone == p), "phone"
    else:
        return {"ok": False, "customer": None, "requests": [],
                "say_hint": "May I have your vehicle number or application number?"}
    if p:
        customer = db.query(Customer).filter_by(phone=p).one_or_none()
    reqs = q.order_by(Request.created_at.desc()).limit(10).all()
    reqs.sort(key=lambda r: (r.stage in TERMINAL_STAGES, -r.id))
    if customer is None and reqs and used != "name":
        customer = reqs[0].customer
    items = [{
        "request_id": r.id, "service": r.service, "service_label": SERVICE_LABELS.get(r.service),
        "stage": r.stage, "stage_label": stage_label(r.service, r.stage),
        "stage_updated_at": fmt_date(r.stage_updated_at), "vehicle_number": r.vehicle_number,
        "application_number": r.application_number,
    } for r in reqs]
    open_reqs = [r for r in reqs if r.stage not in TERMINAL_STAGES]
    if not items:
        say = ("I could not find a request with this number. May I have your vehicle number or application number?"
               if used == "phone" else "I could not find a request with those details.")
    elif len(open_reqs) > 1:
        options = "; ".join(f"{SERVICE_LABELS.get(r.service)} for {_ref(r)}" for r in open_reqs)
        say = f"I see {len(open_reqs)} requests: {options}. Which one are you asking about?"
    else:
        r = open_reqs[0] if open_reqs else reqs[0]
        greet = f"{customer.name} garu, " if customer and customer.name else ""
        say = f"{greet}are you calling about your {SERVICE_LABELS.get(r.service)} for {_ref(r)}?"
    call = get_or_create_call(db, call_id, p) if call_id else None
    _lookup_log(db, "ravi_found_requests", None, call, {"matched_by": used, "count": len(items)})
    db.commit()
    return {"ok": True, "matched_by": used,
            "customer": {"name": customer.name, "language": customer.preferred_language} if customer else None,
            "requests": items, "say_hint": say}


def get_request_status(db: Session, request_id: int, call_id: str | None = None) -> dict:
    """The only source for status answers. Never guesses, never returns money."""
    req = get_request(db, request_id)
    owner = get_biz(db).owner_name
    dates = stage_dates(db, req)
    since = req.stage_updated_at or req.created_at
    days_in_stage = (local_today() - to_local(since).date()).days
    hint = brain.stage_time(db, req.service, req.stage)
    stale_days = brain.stale_after_days(db, req.service, req.stage)
    is_stale = (req.stage not in TERMINAL_STAGES and req.card_status != "at_office"
                and stale_days is not None and days_in_stage > stale_days)
    item = item_label(req.service)

    result: dict[str, Any] = {
        "ok": True, "request_id": req.id, "service": req.service, "stage": req.stage,
        "stage_label": stage_label(req.service, req.stage), "stage_date": fmt_date(since),
        "days_in_stage": days_in_stage, "slot": None, "tracking_last4": None,
        "card_status": req.card_status, "timeline_hint": hint, "is_stale": is_stale,
    }

    say = None
    need_owner = False
    s = req.stage
    if req.card_status == "at_office":
        say = f"Your {item} card has arrived at our office. Please contact {owner} to collect it."
    elif req.card_status == "handed_over":
        say = f"Our records show you received it on {fmt_date(req.handed_over_at)}."
    elif s == "received":
        if req.service == "challan":
            say = f"{owner} will check the challan and contact you."
        else:
            say = "We have your request, and we're waiting for your documents on WhatsApp."
    elif s == "documents_received":
        say = f"We have your documents. {owner} is preparing your application."
    elif s == "slot_booked":
        if req.slot_datetime and req.slot_place:
            result["slot"] = {"date": fmt_date(req.slot_datetime), "time": fmt_time(req.slot_datetime), "place": req.slot_place}
            say = f"Your {slot_label(req.service)} is on {fmt_date(req.slot_datetime)} at {fmt_time(req.slot_datetime)}, {req.slot_place}."
        else:
            need_owner = True
    elif s == "test_done":
        what = "inspection" if "inspection" in slot_label(req.service) else "test"
        say = f"Your {what} was done on {fmt_date(dates.get('test_done', since))}."
        say += f" Next the RTO approves it, usually {hint}." if hint else ""
    elif s == "approved":
        say = f"Your {item} was approved on {fmt_date(dates.get('approved', since))}."
        say += f" Printing and dispatch usually take {hint}." if hint else ""
    elif s == "dispatched":
        if req.tracking_number:
            last4 = req.tracking_number[-4:]
            result["tracking_last4"] = last4
            say = (f"It was sent by speed post on {fmt_date(dates.get('dispatched', since))}, "
                   f"tracking number ending {speak_identifier(last4)}.")
            say += f" It usually arrives in {hint}." if hint else ""
        else:
            need_owner = True
    elif s == "delivered":
        say = f"Our records show you received it on {fmt_date(dates.get('delivered', since))}."
    elif s == "amount_checked":
        say = f"{owner} has checked the challan and will contact you with the details."
    elif s == "paid_by_owner":
        say = f"{owner} has paid the challan."
    elif s == "closed":
        say = "This request is complete."
    elif s == "cancelled":
        say = "This request was cancelled."
    elif s == "on_hold":
        say = f"There is something {owner} needs to discuss with you. {owner} will call you."
        need_owner = True

    if is_stale or need_owner or say is None:
        if s != "on_hold":
            say = f"I don't have the latest update on this one. I'll ask {owner} to check personally and call you back."
        result["handoff_reason"] = "on_hold" if s == "on_hold" else "status_unknown"
        need_owner = True

    result["should_handoff"] = need_owner
    result["say_hint"] = say
    call = get_or_create_call(db, call_id, req.customer.phone) if call_id else None
    _lookup_log(db, "ravi_checked_status", req, call, {"stage": req.stage, "should_handoff": need_owner})
    db.commit()
    return result


def create_request(db: Session, *, phone: str, service: str, fields: dict | None, customer_name: str | None = None,
                   language: str | None = None, call_id: str | None = None) -> dict:
    """Ravi creates a request (stage `received`). Raises MissingFields (→ 400) if incomplete."""
    fields = dict(fields or {})
    if service not in SERVICES:
        raise MissingFields({"ok": False, "missing_fields": ["service"], "say_hint":
                             "Is this for a licence, RC work, a challan, insurance or something else?"})
    p = normalize_phone(phone)
    if not p:
        raise MissingFields({"ok": False, "missing_fields": ["phone"], "say_hint": "May I have your mobile number?"})

    fields, removed = strip_sensitive(fields)
    if customer_name and scan_fields_for_sensitive({"customer_name": customer_name}):
        customer_name, removed = None, removed + ["customer_name"]
    if removed:
        log.warning("create_request: removed sensitive fields %s for %s", removed, mask_phone(p))

    if customer_name and not fields.get("full_name") and service in ("ll", "dl"):
        fields["full_name"] = customer_name
    clean, missing, errors = validate_request_fields(service, fields, local_today())
    if errors or missing:
        say = errors[0]["message"] if errors else f"I still need the {describe_missing(missing)}."
        result = {"ok": False, "request_id": None, "missing_fields": missing, "errors": errors, "say_hint": say}
        if removed:
            result["removed_fields"] = removed
        raise MissingFields(result)

    customer = upsert_customer(db, p, customer_name or clean.get("full_name") or clean.get("owner_name")
                               or clean.get("seller_name"), language)
    vehicle = clean.get("vehicle_number")
    app_no = clean.get("ll_application_number") or clean.get("application_number")
    app_no = str(app_no).strip().upper() if app_no else None

    # Platforms may retry a tool call; don't create the same request twice.
    for r in (db.query(Request).filter(Request.customer_id == customer.id, Request.service == service,
                                       Request.created_at >= utcnow() - DUPLICATE_WINDOW).all()):
        if r.vehicle_number == vehicle and r.application_number == app_no:
            db.commit()
            return {"ok": True, "request_id": r.id, "missing_fields": [], "duplicate": True,
                    "say_hint": "I have already registered this request."}

    call = get_or_create_call(db, call_id, p)
    req = Request(customer_id=customer.id, service=service, stage="received", stage_updated_at=utcnow(),
                  vehicle_number=vehicle, application_number=app_no, source="ravi",
                  card_status="none", source_call_id=call.id if call else None)
    req.fields = clean
    db.add(req)
    db.flush()
    documents.create_checklist(db, req)
    activity.log(db, actor="ravi", action="request_created", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=customer.id, call_id=call.id if call else None,
                 after={"service": service, "fields": clean, "removed_fields": removed})
    db.flush()
    biz = get_biz(db)
    triggers.on_request_created(db, req, biz)
    db.commit()

    say = f"Thank you. I have noted your {SERVICE_LABELS[service].lower()} request. {biz.owner_name} will check this and contact you on this number."
    if brain.documents_for(db, service):
        say += " I've sent the document list on WhatsApp."
    result = {"ok": True, "request_id": req.id, "missing_fields": [], "documents": brain.documents_for(db, service),
              "say_hint": say}
    if removed:
        result["removed_fields"] = removed
        result["say_hint"] = SENSITIVE_HINT + " " + say

    if service == "dl" and clean.get("ll_issue_date"):
        min_days = brain.dl_min_days_after_ll(db)
        ll_date = parse_date(clean["ll_issue_date"])
        if min_days and ll_date:
            earliest = ll_date + timedelta(days=min_days)
            if earliest > local_today():
                result["dl_wait"] = {"min_days_after_ll": min_days, "earliest_test_date": fmt_date(earliest)}
                result["say_hint"] = (f"The driving test can be taken only {min_days} days after the learner licence "
                                      f"is issued, so the earliest date is {fmt_date(earliest)}. " + result["say_hint"])
    return result


def update_request_fields(db: Session, request_id: int, fields: dict, *, actor: str = "ravi", who: str | None = None) -> dict:
    req = get_request(db, request_id)
    blocked = sorted(k for k in fields if k in PROTECTED_KEYS)
    if blocked and actor == "ravi":
        return {"ok": False, "say_hint": f"Only {get_biz(db).owner_name} can change that.", "rejected_fields": blocked}
    fields, removed = strip_sensitive(dict(fields))
    clean, _missing, errors = validate_request_fields(req.service, fields, local_today())
    if errors:
        return {"ok": False, "errors": errors, "say_hint": errors[0]["message"]}
    before = {k: req.fields.get(k) for k in clean}
    req.fields = {**req.fields, **clean}
    if clean.get("vehicle_number"):
        req.vehicle_number = clean["vehicle_number"]
    activity.log(db, actor=actor, who=who, action="fields_updated", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before=before, after=clean)
    db.commit()
    out = {"ok": True, "say_hint": "I have updated the details."}
    if removed:
        out["removed_fields"] = removed
        out["say_hint"] = SENSITIVE_HINT + " " + out["say_hint"]
    return out


def get_document_checklist(db: Session, service: str) -> dict:
    docs = brain.documents_for(db, service)
    if not docs:
        return {"ok": True, "documents": [], "say_hint": f"{get_biz(db).owner_name} will confirm the exact documents needed."}
    return {"ok": True, "documents": docs, "say_hint": "Please keep these documents ready: " + ", ".join(docs) + "."}


def handoff_to_owner(db: Session, *, phone: str | None, reason: str, urgent: bool = False, note: str | None = None,
                     request_id: int | None = None, call_id: str | None = None, actor: str = "ravi") -> dict:
    p = normalize_phone(phone) if phone else None
    customer = upsert_customer(db, p) if p else None
    req = db.get(Request, request_id) if request_id else None
    if req and customer is None:
        customer = req.customer
    if reason in ("angry", "complaint", "abusive", "dispute", "refund"):
        urgent = True
    if req and req.stage == "slot_booked" and req.slot_datetime and req.slot_datetime - utcnow() < timedelta(hours=48):
        urgent = True
    if note and scan_fields_for_sensitive({"note": note}):
        note = "[removed: caller tried to share sensitive data]"
    call = get_or_create_call(db, call_id, p)
    h = Handoff(call_id=call.id if call else None, customer_id=customer.id if customer else None,
                request_id=req.id if req else None, reason=reason, urgent=bool(urgent), note=note, status="open")
    db.add(h)
    if call:
        call.handoff = True
    if req and urgent:
        req.urgent = True
    db.flush()
    activity.log(db, actor=actor, action="handoff_created", entity="handoff", entity_id=h.id,
                 customer_id=h.customer_id, request_id=h.request_id, call_id=h.call_id,
                 after={"reason": reason, "urgent": h.urgent, "note": note})
    biz = get_biz(db)
    when = triggers.on_handoff(db, h, biz, call_id=call.id if call else None)
    db.commit()
    return {"ok": True, "handoff_id": h.id, "urgent": h.urgent, "callback_promise": when,
            "say_hint": f"I have informed {biz.owner_name}. {biz.owner_name} will call you back {when}."}


# ---------------------------------------------------------------- office actions

def change_stage(db: Session, req: Request, new_stage: str, *, actor: str = "owner", who: str | None = None,
                 slot_datetime: datetime | None = None, slot_place: str | None = None,
                 tracking_number: str | None = None, note: str | None = None) -> Request:
    """Office moves a request to a stage. `slot_datetime` is naive UTC."""
    inputs = {"slot_datetime": slot_datetime, "slot_place": (slot_place or "").strip() or None,
              "tracking_number": (tracking_number or "").strip() or None}
    check_stage_change(req.service, new_stage, actor, inputs)
    if new_stage == "slot_booked" and slot_datetime <= utcnow():
        raise StageError("The slot date must be in the future.")
    if new_stage == "delivered" and req.card_status == "at_office":
        raise StageError("The card is at our office — use “Hand over card” in the Register instead.")
    before = {"stage": req.stage, "card_status": req.card_status, "slot_datetime": req.slot_datetime,
              "slot_place": req.slot_place, "tracking_number": req.tracking_number}
    if new_stage == "slot_booked":
        req.slot_datetime, req.slot_place = slot_datetime, inputs["slot_place"]
    if new_stage == "dispatched":
        req.tracking_number = inputs["tracking_number"]
    applied_stages = {"slot_booked", "test_done", "approved", "dispatched"}
    if has_card(req.service) and req.card_status == "none" and new_stage in applied_stages:
        req.card_status = "applied"
    req.stage = new_stage
    req.stage_updated_at = utcnow()
    documents.maybe_mark_done(req)
    after = {"stage": new_stage, "card_status": req.card_status, "slot_datetime": req.slot_datetime,
             "slot_place": req.slot_place, "tracking_number": req.tracking_number, "note": note}
    activity.log(db, actor=actor, who=who, action="stage_changed", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before=before, after=after)
    db.flush()
    biz = get_biz(db)
    if new_stage == "slot_booked":
        triggers.on_slot_booked(db, req, biz)
    elif new_stage == "dispatched":
        triggers.on_dispatched(db, req, biz)
    db.commit()
    return req


def add_note(db: Session, req: Request, text: str, *, actor: str, who: str | None) -> None:
    activity.log(db, actor=actor, who=who, action="note", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, after={"note": text.strip()})
    db.commit()


def resolve_handoff(db: Session, handoff_id: int, *, actor: str, who: str | None) -> None:
    h = db.get(Handoff, handoff_id)
    if h and h.status != "done":
        h.status, h.resolved_at, h.resolved_by = "done", utcnow(), who
        activity.log(db, actor=actor, who=who, action="handoff_resolved", entity="handoff", entity_id=h.id,
                     customer_id=h.customer_id, request_id=h.request_id, call_id=h.call_id,
                     before={"status": "open"}, after={"status": "done"})
        db.commit()


def delete_customer_data(db: Session, customer_id: int, *, actor: str, who: str | None) -> None:
    """Remove a customer's personal data (DPDP request). Audit rows stay, scrubbed of PII (scenario 22)."""
    from app.config import get_settings

    if actor != "owner":
        raise StageError("Only the owner can delete a customer.")
    c = db.get(Customer, customer_id)
    if c is None:
        raise NotFound("customer not found")
    req_ids = [r.id for r in db.query(Request.id).filter_by(customer_id=c.id)] or [-1]
    calls = db.query(Call).filter(or_(Call.customer_id == c.id, Call.from_phone == c.phone)).all()
    call_ids = [x.id for x in calls] or [-1]
    storage = Path(get_settings().storage_dir)
    for d in db.query(Document).filter(Document.request_id.in_(req_ids)).all():
        if d.file_path and (storage / d.file_path).is_file():
            (storage / d.file_path).unlink()
    for call in calls:
        if call.recording_path and (storage / call.recording_path).is_file():
            (storage / call.recording_path).unlink()
    db.query(WhatsAppMessage).filter(or_(
        WhatsAppMessage.phone == c.phone, WhatsAppMessage.related_request_id.in_(req_ids),
        WhatsAppMessage.related_call_id.in_(call_ids))).delete(synchronize_session=False)
    db.query(Handoff).filter(or_(Handoff.customer_id == c.id, Handoff.request_id.in_(req_ids),
                                 Handoff.call_id.in_(call_ids))).delete(synchronize_session=False)
    db.query(Document).filter(Document.request_id.in_(req_ids)).delete(synchronize_session=False)
    db.query(Payment).filter(Payment.request_id.in_(req_ids)).delete(synchronize_session=False)
    db.query(Request).filter(Request.id.in_(req_ids)).delete(synchronize_session=False)
    db.query(Call).filter(Call.id.in_(call_ids)).delete(synchronize_session=False)
    # Keep the audit trail, but without personal data.
    for a in db.query(Activity).filter(or_(Activity.customer_id == c.id, Activity.request_id.in_(req_ids),
                                           Activity.call_id.in_(call_ids))).all():
        a.before_json = json.dumps({"redacted": True}) if a.before_json else None
        a.after_json = json.dumps({"redacted": True}) if a.after_json else None
    db.delete(c)
    activity.log(db, actor=actor, who=who, action="customer_deleted", entity="customer", entity_id=customer_id,
                 after={"requests": len([r for r in req_ids if r > 0]), "calls": len(calls)})
    db.commit()
    log.info("Deleted all personal data for customer %s", customer_id)


# ---------------------------------------------------------------- voice platform webhook

def record_call(db: Session, rec) -> dict:
    """Store a finished call (a CallRecord from the platform adapter)."""
    phone = normalize_phone(rec.phone) if rec.phone else None
    call = get_or_create_call(db, rec.platform_call_id, phone, rec.platform) if rec.platform_call_id else None
    if call is None:
        call = Call(from_phone=phone, platform=rec.platform)
        db.add(call)
        db.flush()
    customer = db.query(Customer).filter_by(phone=phone).one_or_none() if phone else None
    if customer and not call.customer_id:
        call.customer_id = customer.id
    call.platform = call.platform or rec.platform
    call.from_phone = call.from_phone or phone
    ended = rec.ended_at or utcnow()
    if rec.started_at:
        call.started_at = rec.started_at
    elif rec.duration_s and not call.started_at:
        call.started_at = ended - timedelta(seconds=rec.duration_s)
    call.ended_at, call.duration_s = ended, rec.duration_s
    call.language = normalize_language(rec.language) or call.language
    for attr in ("intent", "outcome", "summary", "next_step", "sentiment", "recording_url"):
        val = getattr(rec, attr)
        if val:
            setattr(call, attr, val)
    if rec.transcript:
        call.transcript_json = json.dumps(rec.transcript, ensure_ascii=False)
    call.raw_payload_json = json.dumps(rec.raw, ensure_ascii=False, default=str)
    db.flush()

    # Doc 04: a new need that was not captured as a request → hand off so nothing is lost.
    handoff_created = False
    if (call.intent or "").lower() in NEW_SERVICE_INTENTS:
        created = db.query(Request).filter(Request.source_call_id == call.id).count()
        if not created and customer:
            window_start = (call.started_at or ended - timedelta(minutes=30)) - timedelta(minutes=2)
            created = db.query(Request).filter(Request.customer_id == customer.id, Request.created_at >= window_start).count()
        if not created and not db.query(Handoff).filter_by(call_id=call.id, status="open").count():
            note = call.summary or "Caller asked for new work but no request was created on the call."
            res = handoff_to_owner(db, phone=phone, reason="request_not_captured", note=note,
                                   call_id=call.platform_call_id, actor="system")
            h = db.get(Handoff, res["handoff_id"])
            h.call_id, call.handoff = call.id, True
            handoff_created = True
    activity.log(db, actor="ravi", action="call_recorded", entity="call", entity_id=call.id,
                 customer_id=call.customer_id, call_id=call.id,
                 after={"intent": call.intent, "outcome": call.outcome, "duration_s": call.duration_s})
    db.commit()
    return {"ok": True, "call_id": call.id, "handoff_created": handoff_created}
