"""Business operations shared by the agent API, the office app and webhooks.

Agent-facing results carry a short English `say_hint` Ravi can speak (translated) and NEVER
contain money fields (golden rule 1 / doc 09 C12): no totals, payments, balances or amounts.

People model (doc 09 B7): a Contact is a phone number (who calls / who we message); a Customer
is the person the work is for; one phone can link to several customers; requests have parties
(applicant | seller | buyer | owner)."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import exists, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Activity, Call, Contact, ContactCustomer, Customer, Document, Handoff, Payment, Request, RequestParty,
    WebhookEvent, WhatsAppMessage,
)
from app.domain import activity, brain, documents
from app.domain.business import get_biz
from app.domain.stages import (
    StageError, check_stage_change, has_card, is_applied_stage, is_terminal, item_label, last_stage, slot_label,
    stage_label,
)
from app.domain.validators import (
    PROTECTED_KEYS, SERVICE_LABELS, SERVICES, describe_missing, mask_phone, normalize_language,
    normalize_phone, normalize_vehicle_number, parse_date, redact_payload, redact_sensitive,
    scan_fields_for_sensitive, speak_identifier,
    strip_sensitive, validate_request_fields,
)
from app.messaging import triggers
from app.timeutil import fmt_date, fmt_time, local_today, to_local, utcnow

log = logging.getLogger("rto.services")

SENSITIVE_HINT = ("Please do not share Aadhaar, PAN, OTP, passwords, bank, card or UPI details on the phone. "
                  "I have not saved them.")
NEW_SERVICE_INTENTS = set(SERVICES) | {"new_request", "new_service"}
DUPLICATE_WINDOW = timedelta(minutes=15)
RELATIONS = ("self", "family", "friend", "dealer", "other")
PRIORITIES = ("urgent", "normal", "low")
URGENT_REASONS = {"angry", "complaint", "abusive", "dispute", "refund"}


class NotFound(LookupError):
    pass


class MissingFields(ValueError):
    """create_request without all required fields → HTTP 400 (doc 04)."""

    def __init__(self, result: dict):
        super().__init__("missing fields")
        self.result = result


# ---------------------------------------------------------------- people

def _same_name(a: str | None, b: str | None) -> bool:
    norm = lambda s: re.sub(r"[\s.]+", " ", (s or "").strip().lower())  # noqa: E731
    return bool(a and b) and norm(a) == norm(b)


def upsert_contact(db: Session, phone: str, name: str | None = None, language: str | None = None) -> Contact:
    c = db.query(Contact).filter_by(phone=phone).one_or_none()
    if c is None:
        c = Contact(phone=phone)
        db.add(c)
    if name and name.strip() and not c.name:
        c.name = name.strip()
    language = normalize_language(language)
    if language:
        c.preferred_language = language
    db.flush()
    return c


def link(db: Session, contact: Contact, customer: Customer, relation: str = "other") -> ContactCustomer:
    existing = db.get(ContactCustomer, (contact.id, customer.id))
    if existing:
        return existing
    lk = ContactCustomer(contact_id=contact.id, customer_id=customer.id,
                         relation=relation if relation in RELATIONS else "other")
    db.add(lk)
    if customer.primary_contact_id is None:
        customer.primary_contact_id = contact.id
    db.flush()
    db.refresh(contact)
    return lk


def customer_for(db: Session, contact: Contact, name: str | None, relation: str | None = None) -> Customer:
    """Find the customer called `name` among this phone's customers, or create and link one."""
    name = (name or "").strip() or contact.name or "Unknown"
    for lk in contact.links:
        if _same_name(lk.customer.name, name):
            return lk.customer
    cust = Customer(name=name)
    db.add(cust)
    db.flush()
    if relation is None:
        relation = "self" if (_same_name(name, contact.name) or not contact.links) else "other"
    link(db, contact, cust, relation)
    return cust


def customer_ids_for_contact(contact: Contact) -> list[int]:
    return [lk.customer_id for lk in contact.links]


def requests_for_customer(db: Session, customer: Customer) -> list[Request]:
    """Requests where the customer is the main party or any party."""
    return (db.query(Request)
            .filter(or_(Request.customer_id == customer.id,
                        exists().where((RequestParty.request_id == Request.id) & (RequestParty.customer_id == customer.id))))
            .order_by(Request.id.desc()).all())


def requests_for_contact(db: Session, contact: Contact):
    ids = customer_ids_for_contact(contact) or [-1]
    return db.query(Request).filter(or_(
        Request.contact_id == contact.id, Request.customer_id.in_(ids),
        exists().where((RequestParty.request_id == Request.id) & (RequestParty.customer_id.in_(ids)))))


def is_open(req: Request) -> bool:
    return req.done_at is None and req.stage != "cancelled"


# ---------------------------------------------------------------- helpers

def get_or_create_call(db: Session, platform_call_id: str | None, phone: str | None, platform: str | None = None) -> Call | None:
    if not platform_call_id:
        return None
    call = db.query(Call).filter_by(platform_call_id=str(platform_call_id)).one_or_none()
    if call is None:
        call = Call(platform_call_id=str(platform_call_id), platform=platform, from_phone=phone, started_at=utcnow())
        if phone:
            call.contact_id = upsert_contact(db, phone).id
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
                     request_id=req.id if req else None, customer_id=req.customer_id if req else None,
                     contact_id=call.contact_id, call_id=call.id, after=after)


# ---------------------------------------------------------------- agent tools

def find_customer_requests(db: Session, *, phone: str | None = None, vehicle_number: str | None = None,
                           application_number: str | None = None, name: str | None = None,
                           call_id: str | None = None) -> dict:
    q = db.query(Request).filter(Request.stage != "cancelled")
    used = None
    contact = None
    vn = normalize_vehicle_number(vehicle_number) if vehicle_number else None
    p = normalize_phone(phone) if phone else None
    if p:
        contact = db.query(Contact).filter_by(phone=p).one_or_none()
    if vn:
        q, used = q.filter(Request.vehicle_number == vn), "vehicle_number"
    elif application_number:
        q, used = q.filter(Request.application_number == str(application_number).strip().upper()), "application_number"
    elif name and name.strip():
        pattern = f"%{name.strip()}%"
        q, used = q.join(Customer, Request.customer_id == Customer.id).filter(Customer.name.ilike(pattern)), "name"
    elif p:
        q, used = (requests_for_contact(db, contact).filter(Request.stage != "cancelled") if contact
                   else q.filter(Request.id == -1)), "phone"
    else:
        return {"ok": False, "customer": None, "customers": [], "requests": [],
                "say_hint": "May I have your vehicle number or application number?"}
    reqs = q.order_by(Request.created_at.desc()).limit(10).all()
    reqs.sort(key=lambda r: (not is_open(r), -r.id))
    items = [{
        "request_id": r.id, "service": r.service, "service_label": SERVICE_LABELS.get(r.service),
        "for": r.customer.name, "stage": r.stage, "stage_label": stage_label(r.stage),
        "stage_updated_at": fmt_date(r.stage_updated_at), "vehicle_number": r.vehicle_number,
        "application_number": r.application_number,
    } for r in reqs]
    open_reqs = [r for r in reqs if is_open(r)]
    if not items:
        say = ("I could not find a request with this number. May I have your vehicle number or application number?"
               if used == "phone" else "I could not find a request with those details.")
    elif len(open_reqs) > 1:
        options = "; ".join(f"{SERVICE_LABELS.get(r.service).lower()} for {r.customer.name}"
                            + (f", {_ref(r)}" if r.vehicle_number or r.application_number else "") for r in open_reqs)
        say = f"I see {len(open_reqs)} requests: {options}. Which one are you asking about?"
    else:
        r = open_reqs[0] if open_reqs else reqs[0]
        who = (contact.name if contact and contact.name else r.customer.name)
        greet = f"{who} garu, " if who else ""
        say = f"{greet}are you calling about the {SERVICE_LABELS.get(r.service).lower()} for {r.customer.name}, {_ref(r)}?"
    call = get_or_create_call(db, call_id, p) if call_id else None
    _lookup_log(db, "ravi_found_requests", None, call, {"matched_by": used, "count": len(items)})
    db.commit()
    customers = ([{"name": lk.customer.name, "relation": lk.relation} for lk in contact.links] if contact else [])
    caller = None
    if contact:
        caller = {"name": contact.name or (contact.links[0].customer.name if len(contact.links) == 1 else None),
                  "language": contact.preferred_language}
    elif reqs and used != "name":
        caller = {"name": reqs[0].customer.name, "language": reqs[0].language}
    return {"ok": True, "matched_by": used, "customer": caller, "customers": customers, "requests": items, "say_hint": say}


def get_request_status(db: Session, request_id: int, call_id: str | None = None) -> dict:
    """The only source for status answers. Never guesses, never returns money."""
    req = get_request(db, request_id)
    owner = get_biz(db).owner_name
    dates = stage_dates(db, req)
    since = req.stage_updated_at or req.created_at
    days_in_stage = (local_today() - to_local(since).date()).days
    hint = brain.stage_time(db, req.service, req.stage)
    stale_days = brain.stale_after_days(db, req.service, req.stage)
    done = is_terminal(db, req.service, req.stage)
    is_stale = (not done and req.card_status != "at_office" and stale_days is not None and days_in_stage > stale_days)
    item = item_label(req.service)

    result: dict[str, Any] = {
        "ok": True, "request_id": req.id, "service": req.service, "for": req.customer.name, "stage": req.stage,
        "stage_label": stage_label(req.stage), "stage_date": fmt_date(since), "days_in_stage": days_in_stage,
        "slot": None, "tracking_last4": None, "card_status": req.card_status, "timeline_hint": hint, "is_stale": is_stale,
    }

    def on(stage):
        return fmt_date(dates.get(stage, since))

    say = None
    need_owner = False
    s = req.stage
    then = f" Next step usually takes {hint}." if hint else ""
    if req.card_status == "at_office":
        say = f"Your card has arrived at our office. Please contact {owner} to collect it."
    elif req.card_status == "handed_over":
        say = f"Our records show you received it on {fmt_date(req.handed_over_at)}."
    elif s == "received":
        say = (f"{owner} will check the challan and contact you." if req.service == "challan"
               else "We have your request; we're waiting for your documents on WhatsApp.")
    elif s == "documents_in":
        say = f"We have your documents. {owner} is preparing your application."
    elif s == "slot_booked":
        if req.slot_datetime and req.slot_place:
            result["slot"] = {"date": fmt_date(req.slot_datetime), "time": fmt_time(req.slot_datetime), "place": req.slot_place}
            say = f"Your {slot_label(req.service)} is on {fmt_date(req.slot_datetime)} at {fmt_time(req.slot_datetime)}, {req.slot_place}."
        else:
            need_owner = True
    elif s == "test_done":
        say = f"Your test was done on {on('test_done')}."
        say += f" Next the RTO approves it, usually {hint}." if hint else ""
    elif s == "inspection_done":
        say = f"Your vehicle inspection was done on {on('inspection_done')}."
        say += f" Next the RTO approves it, usually {hint}." if hint else ""
    elif s == "applied":
        say = f"We applied at the RTO on {on('applied')}." + then
    elif s == "approved":
        say = f"Your {item} was approved on {on('approved')}."
        say += f" Printing and dispatch usually take {hint}." if hint else ""
    elif s == "posted":
        if req.tracking_number:
            last4 = req.tracking_number[-4:]
            result["tracking_last4"] = last4
            say = f"It was sent by speed post on {on('posted')}, tracking number ending {speak_identifier(last4)}."
            say += f" It usually arrives in {hint}." if hint else ""
        else:
            need_owner = True
    elif s == "delivered":
        say = f"Our records show you received it on {on('delivered')}."
    elif s == "issued":
        say = (f"Your learner licence was issued on {on('issued')}." if req.service == "ll"
               else f"Your policy was issued on {on('issued')}.")
    elif s == "amount_checked":
        say = f"{owner} has checked the challan and will contact you with the details."
    elif s == "paid":
        say = "The challan has been cleared."
    elif s == "quote_sent":
        say = f"We sent you the insurance options on WhatsApp on {on('quote_sent')}. {owner} will help you choose."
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
    call = get_or_create_call(db, call_id, req.phone) if call_id else None
    _lookup_log(db, "ravi_checked_status", req, call, {"stage": req.stage, "should_handoff": need_owner})
    db.commit()
    return result


def _parties(service: str, clean: dict, caller_name: str | None) -> list[dict]:
    """Who the work is for, by role. `phone` only when the party has their own number (RC buyer)."""
    if service in ("ll", "dl"):
        return [{"role": "applicant", "name": clean.get("full_name") or caller_name}]
    if service == "rc_transfer":
        return [{"role": "seller", "name": clean.get("seller_name")},
                {"role": "buyer", "name": clean.get("buyer_name"), "phone": clean.get("buyer_phone")}]
    if service in ("duplicate_rc", "hypothecation_removal", "rc_address_change"):
        return [{"role": "owner", "name": clean.get("owner_name") or caller_name}]
    return [{"role": "applicant", "name": caller_name}]


def resolve_parties(db: Session, contact: Contact, parties: list[dict], caller_name: str | None
                    ) -> tuple[Customer, list[tuple[str, Customer]]]:
    """Find/create a customer per party. A party with their own phone (RC buyer) is linked to that
    phone; everyone else to the calling phone. Main customer = the caller's own party, else the first."""
    resolved = []
    for party in parties:
        own_phone = normalize_phone(party.get("phone")) if party.get("phone") else None
        if own_phone and own_phone != contact.phone:
            cust = customer_for(db, upsert_contact(db, own_phone, party.get("name")), party.get("name"), "self")
        else:
            cust = customer_for(db, contact, party.get("name"))
        resolved.append((party["role"], cust))
    main = next((c for _, c in resolved if _same_name(c.name, caller_name)), resolved[0][1])
    return main, resolved


def add_parties(db: Session, req: Request, resolved: list[tuple[str, Customer]]) -> None:
    for role, cust in resolved:
        if not db.get(RequestParty, (req.id, cust.id, role)):
            db.add(RequestParty(request_id=req.id, customer_id=cust.id, role=role))
    db.flush()


def create_request(db: Session, *, phone: str, service: str, fields: dict | None, customer_name: str | None = None,
                   language: str | None = None, call_id: str | None = None) -> dict:
    """Ravi creates a request (stage `received`, review pending). Raises MissingFields (→ 400) if incomplete."""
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

    contact = upsert_contact(db, p, customer_name, language)
    vehicle = clean.get("vehicle_number")
    app_no = clean.get("ll_application_number") or clean.get("application_number")
    app_no = str(app_no).strip().upper() if app_no else None

    # Platforms may retry a tool call; don't create the same request twice.
    for r in (db.query(Request).filter(Request.contact_id == contact.id, Request.service == service,
                                       Request.created_at >= utcnow() - DUPLICATE_WINDOW).all()):
        if r.vehicle_number == vehicle and r.application_number == app_no and r.fields == clean:
            db.commit()
            return {"ok": True, "request_id": r.id, "missing_fields": [], "duplicate": True,
                    "say_hint": "I have already noted this request."}

    call = get_or_create_call(db, call_id, p)
    caller = customer_name or contact.name
    main, resolved = resolve_parties(db, contact, _parties(service, clean, caller), caller)
    req = Request(customer_id=main.id, contact_id=contact.id, service=service, stage="received",
                  stage_updated_at=utcnow(), vehicle_number=vehicle, application_number=app_no, source="ravi",
                  review_status="pending_review", card_status="none", source_call_id=call.id if call else None)
    req.fields = clean
    db.add(req)
    db.flush()
    add_parties(db, req, resolved)
    documents.create_checklist(db, req)
    activity.log(db, actor="ravi", action="request_created", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=main.id, contact_id=contact.id, call_id=call.id if call else None,
                 after={"service": service, "fields": clean, "removed_fields": removed, "review_status": "pending_review"})
    db.flush()
    biz = get_biz(db)
    triggers.on_request_created(db, req, biz)
    db.commit()

    docs = brain.documents_for(db, service)
    say = f"Thank you. I have noted your {SERVICE_LABELS[service].lower()} request. {biz.owner_name} will check this and contact you on this number."
    if docs:
        say += " I've sent the document list on WhatsApp."
    result = {"ok": True, "request_id": req.id, "missing_fields": [], "documents": docs, "say_hint": say}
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
    blocked = sorted(k for k in fields if k in PROTECTED_KEYS or re.search(r"amount|charge|paid|balance|total", k))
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
                     request_id: int | None = None, call_id: str | None = None, actor: str = "ravi",
                     priority: str | None = None) -> dict:
    p = normalize_phone(phone) if phone else None
    req = db.get(Request, request_id) if request_id else None
    contact = upsert_contact(db, p) if p else (req.contact if req else None)
    if priority not in PRIORITIES:
        priority = "urgent" if urgent else "normal"
    if reason in URGENT_REASONS:
        priority = "urgent"
    if req and req.stage == "slot_booked" and req.slot_datetime and req.slot_datetime - utcnow() < timedelta(hours=48):
        priority = "urgent"
    if scan_fields_for_sensitive({"reason": reason}):
        reason = "sensitive_data_removed"
    reason = reason.strip()[:50] or "other"  # column is String(50)
    if note and scan_fields_for_sensitive({"note": note}):
        note = "[removed: caller tried to share sensitive data]"
    call = get_or_create_call(db, call_id, p)
    customer_id = req.customer_id if req else (contact.links[0].customer_id if contact and len(contact.links) == 1 else None)
    h = Handoff(call_id=call.id if call else None, contact_id=contact.id if contact else None, customer_id=customer_id,
                request_id=req.id if req else None, reason=reason, priority=priority, note=note, status="open")
    db.add(h)
    if call:
        call.handoff = True
    if req and priority == "urgent":
        req.urgent = True
    db.flush()
    activity.log(db, actor=actor, action="handoff_created", entity="handoff", entity_id=h.id,
                 contact_id=h.contact_id, customer_id=h.customer_id, request_id=h.request_id, call_id=h.call_id,
                 after={"reason": reason, "priority": priority, "note": note})
    biz = get_biz(db)
    when = triggers.on_handoff(db, h, biz, call_id=call.id if call else None)
    db.commit()
    return {"ok": True, "handoff_id": h.id, "urgent": h.urgent, "priority": h.priority, "callback_promise": when,
            "say_hint": f"I have informed {biz.owner_name}. {biz.owner_name} will call you back {when}."}


# ---------------------------------------------------------------- office actions

def change_stage(db: Session, req: Request, new_stage: str, *, actor: str = "owner", who: str | None = None,
                 slot_datetime: datetime | None = None, slot_place: str | None = None,
                 tracking_number: str | None = None, note: str | None = None) -> Request:
    """Office moves a request to a stage of its service (doc 09 B8). `slot_datetime` is naive UTC."""
    inputs = {"slot_datetime": slot_datetime, "slot_place": (slot_place or "").strip() or None,
              "tracking_number": (tracking_number or "").strip() or None}
    check_stage_change(db, req.service, new_stage, actor, inputs)
    if new_stage == "slot_booked" and slot_datetime <= utcnow():
        raise StageError("The slot date must be in the future.")
    if req.card_status == "at_office" and new_stage == last_stage(db, req.service):
        raise StageError("The card is at our office — use “Hand over card” in the Register instead.")
    before = {"stage": req.stage, "card_status": req.card_status, "slot_datetime": req.slot_datetime,
              "slot_place": req.slot_place, "tracking_number": req.tracking_number}
    if new_stage == "slot_booked":
        req.slot_datetime, req.slot_place = slot_datetime, inputs["slot_place"]
    if new_stage == "posted":
        req.tracking_number = inputs["tracking_number"]
    if has_card(req.service) and req.card_status == "none" and is_applied_stage(db, req.service, new_stage):
        req.card_status = "applied"
    req.stage = new_stage
    req.stage_updated_at = utcnow()
    if req.review_status == "pending_review":
        req.review_status = "confirmed"  # acting on it counts as reviewing it
    if is_terminal(db, req.service, new_stage):
        documents.mark_job_done(req)
    else:
        req.done_at = None
    after = {"stage": new_stage, "card_status": req.card_status, "slot_datetime": req.slot_datetime,
             "slot_place": req.slot_place, "tracking_number": req.tracking_number, "note": note}
    activity.log(db, actor=actor, who=who, action="stage_changed", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before=before, after=after)
    db.flush()
    biz = get_biz(db)
    if new_stage == "slot_booked":
        triggers.on_slot_booked(db, req, biz)
    elif new_stage == "posted":
        triggers.on_posted(db, req, biz)
    db.commit()
    return req


def confirm_request(db: Session, req: Request, *, actor: str, who: str | None) -> None:
    """Owner reviewed a Ravi-created request (doc 09 C14)."""
    if req.review_status != "confirmed":
        req.review_status = "confirmed"
        activity.log(db, actor=actor, who=who, action="request_confirmed", entity="request", entity_id=req.id,
                     request_id=req.id, customer_id=req.customer_id, before={"review_status": "pending_review"},
                     after={"review_status": "confirmed"})
        db.commit()


def add_note(db: Session, req: Request, text: str, *, actor: str, who: str | None) -> None:
    activity.log(db, actor=actor, who=who, action="note", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, after={"note": text.strip()})
    db.commit()


def resolve_handoff(db: Session, handoff_id: int, *, actor: str, who: str | None) -> None:
    h = db.get(Handoff, handoff_id)
    if h and h.status != "done":
        h.status, h.resolved_at, h.resolved_by = "done", utcnow(), who
        activity.log(db, actor=actor, who=who, action="handoff_resolved", entity="handoff", entity_id=h.id,
                     contact_id=h.contact_id, customer_id=h.customer_id, request_id=h.request_id, call_id=h.call_id,
                     before={"status": "open"}, after={"status": "done"})
        db.commit()


def set_handoff_priority(db: Session, handoff_id: int, priority: str, *, actor: str, who: str | None) -> None:
    h = db.get(Handoff, handoff_id)
    if h and priority in PRIORITIES and h.priority != priority:
        activity.log(db, actor=actor, who=who, action="handoff_priority", entity="handoff", entity_id=h.id,
                     contact_id=h.contact_id, before={"priority": h.priority}, after={"priority": priority})
        h.priority = priority
        db.commit()


def delete_customer_data(db: Session, customer_id: int, *, actor: str, who: str | None) -> None:
    """Remove a customer's personal data (DPDP request). Audit rows stay, scrubbed of PII (scenario 22).
    A phone number is removed only if no other customer is linked to it."""
    from app.config import get_settings

    if actor != "owner":
        raise StageError("Only the owner can delete a customer.")
    c = db.get(Customer, customer_id)
    if c is None:
        raise NotFound("customer not found")
    name = c.name
    own_reqs = db.query(Request).filter_by(customer_id=c.id).all()
    req_ids = [r.id for r in own_reqs] or [-1]
    other_reqs = (db.query(Request).join(RequestParty, RequestParty.request_id == Request.id)
                  .filter(RequestParty.customer_id == c.id, Request.customer_id != c.id).all())
    orphan_contacts = [lk.contact for lk in c.links if len(lk.contact.links) == 1]
    orphan_ids = [x.id for x in orphan_contacts] or [-1]
    orphan_phones = [x.phone for x in orphan_contacts] or ["-"]
    calls = db.query(Call).filter(or_(Call.contact_id.in_(orphan_ids), Call.from_phone.in_(orphan_phones))).all()
    call_ids = [x.id for x in calls] or [-1]
    storage = Path(get_settings().storage_dir)
    for d in db.query(Document).filter(Document.request_id.in_(req_ids)).all():
        if d.file_path and (storage / d.file_path).is_file():
            (storage / d.file_path).unlink()
    for call in calls:
        if call.recording_path and (storage / call.recording_path).is_file():
            (storage / call.recording_path).unlink()
    db.query(WhatsAppMessage).filter(or_(
        WhatsAppMessage.phone.in_(orphan_phones), WhatsAppMessage.related_request_id.in_(req_ids),
        WhatsAppMessage.related_call_id.in_(call_ids))).delete(synchronize_session=False)
    db.query(Handoff).filter(or_(Handoff.customer_id == c.id, Handoff.request_id.in_(req_ids),
                                 Handoff.contact_id.in_(orphan_ids), Handoff.call_id.in_(call_ids))).delete(synchronize_session=False)
    db.query(Document).filter(Document.request_id.in_(req_ids)).delete(synchronize_session=False)
    db.query(Payment).filter(Payment.request_id.in_(req_ids)).update({Payment.reverses_payment_id: None}, synchronize_session=False)
    db.query(Payment).filter(Payment.request_id.in_(req_ids)).delete(synchronize_session=False)
    db.query(RequestParty).filter(or_(RequestParty.request_id.in_(req_ids), RequestParty.customer_id == c.id)).delete(synchronize_session=False)
    # Other people's requests that mention this customer (e.g. as RC buyer): remove their name and
    # phone numbers from those requests' details and from those requests' audit rows.
    pii_phones = {lk.contact.phone for lk in c.links}

    def scrub(v):
        if isinstance(v, dict):
            return {k: scrub(x) for k, x in v.items()}
        if isinstance(v, list):
            return [scrub(x) for x in v]
        if isinstance(v, str) and ((name and _same_name(v, name)) or normalize_phone(v) in pii_phones):
            return "[deleted]"
        return v

    other_ids = [r.id for r in other_reqs] or [-1]
    for r in other_reqs:
        r.fields = scrub(r.fields)
    needles = ([name] if name else []) + sorted(pii_phones) + [p[3:] for p in pii_phones if p.startswith("+91")]
    for m in db.query(WhatsAppMessage).filter(WhatsAppMessage.related_request_id.in_(other_ids)).all():
        for attr in ("body", "params_json"):
            text = getattr(m, attr) or ""
            for needle in needles:
                text = re.sub(re.escape(needle), "[deleted]", text, flags=re.I)
            setattr(m, attr, text)
    for a in db.query(Activity).filter(Activity.request_id.in_(other_ids)).all():
        if a.before_json:
            a.before_json = json.dumps(scrub(a.before), ensure_ascii=False, default=str)
        if a.after_json:
            a.after_json = json.dumps(scrub(a.after), ensure_ascii=False, default=str)
    db.query(Request).filter(Request.contact_id.in_(orphan_ids), Request.id.notin_(req_ids)).update(
        {Request.contact_id: None}, synchronize_session=False)
    db.query(Request).filter(Request.id.in_(req_ids)).delete(synchronize_session=False)
    db.query(Call).filter(Call.id.in_(call_ids)).delete(synchronize_session=False)
    for a in db.query(Activity).filter(or_(Activity.customer_id == c.id, Activity.request_id.in_(req_ids),
                                           Activity.contact_id.in_(orphan_ids), Activity.call_id.in_(call_ids))).all():
        a.before_json = json.dumps({"redacted": True}) if a.before_json else None
        a.after_json = json.dumps({"redacted": True}) if a.after_json else None
    c.primary_contact_id = None
    db.delete(c)  # its contact links go with it (cascade)
    db.flush()
    for x in orphan_contacts:
        db.expire(x, ["links"])
        db.delete(x)
    activity.log(db, actor=actor, who=who, action="customer_deleted", entity="customer", entity_id=customer_id,
                 after={"requests": len(own_reqs), "calls": len(calls), "phones_removed": len(orphan_contacts)})
    db.commit()
    log.info("Deleted personal data for customer %s", customer_id)


# ---------------------------------------------------------------- webhooks

def seen_event(db: Session, source: str, event_id: str) -> bool:
    """Record a provider event id; True if it was already processed (doc 09 A5)."""
    try:
        with db.begin_nested():
            db.add(WebhookEvent(source=source, event_id=event_id[:200]))
            db.flush()
        return False
    except IntegrityError:
        return True


def event_id_for(payload: dict) -> str:
    """The provider's own event id if present, else a hash of the body (a later call_ended for the
    same call with new data — e.g. the recording URL — is a different event and is processed)."""
    for key in ("event_id", "webhook_id", "message_id", "delivery_id"):
        if payload.get(key):
            return str(payload[key])
    return "sha256:" + hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def record_call(db: Session, rec, event_id: str | None = None) -> dict:
    """Store a finished call (a CallRecord from the platform adapter). Duplicate events are ignored."""
    if event_id and seen_event(db, f"voice:{rec.platform}", event_id):
        db.commit()
        return {"ok": True, "duplicate": True}
    phone = normalize_phone(rec.phone) if rec.phone else None
    contact = upsert_contact(db, phone) if phone else None
    call = get_or_create_call(db, rec.platform_call_id, phone, rec.platform) if rec.platform_call_id else None
    if call is None:
        call = Call(from_phone=phone, platform=rec.platform)
        db.add(call)
        db.flush()
    if contact and not call.contact_id:
        call.contact_id = contact.id
    if contact and rec.language:
        contact.preferred_language = normalize_language(rec.language) or contact.preferred_language
    call.platform = call.platform or rec.platform
    call.from_phone = call.from_phone or phone
    ended = rec.ended_at or utcnow()
    if rec.started_at:
        call.started_at = rec.started_at
    elif rec.duration_s and not call.started_at:
        call.started_at = ended - timedelta(seconds=rec.duration_s)
    call.ended_at = ended
    call.duration_s = rec.duration_s or call.duration_s
    call.language = normalize_language(rec.language) or call.language
    for attr in ("intent", "outcome", "summary", "next_step", "sentiment", "recording_url"):
        val = getattr(rec, attr)
        if val and attr != "recording_url" and isinstance(val, str):
            val = redact_sensitive(val)
        if val:
            setattr(call, attr, val)
    if rec.transcript:
        call.transcript_json = json.dumps(redact_payload(rec.transcript), ensure_ascii=False)
    call.raw_payload_json = json.dumps(redact_payload(rec.raw), ensure_ascii=False, default=str)
    db.flush()

    # Doc 04: a new need that was not captured as a request → hand off so nothing is lost.
    handoff_created = False
    if (call.intent or "").lower() in NEW_SERVICE_INTENTS:
        created = db.query(Request).filter(Request.source_call_id == call.id).count()
        if not created and contact:
            window_start = (call.started_at or ended - timedelta(minutes=30)) - timedelta(minutes=2)
            created = db.query(Request).filter(Request.contact_id == contact.id, Request.created_at >= window_start).count()
        if not created and not db.query(Handoff).filter_by(call_id=call.id).count():
            note = call.summary or "Caller asked for new work but no request was created on the call."
            res = handoff_to_owner(db, phone=phone, reason="request_not_captured", note=note,
                                   call_id=call.platform_call_id, actor="system")
            h = db.get(Handoff, res["handoff_id"])
            h.call_id, call.handoff = call.id, True
            handoff_created = True
    activity.log(db, actor="ravi", action="call_recorded", entity="call", entity_id=call.id,
                 contact_id=call.contact_id, call_id=call.id,
                 after={"intent": call.intent, "outcome": call.outcome, "duration_s": call.duration_s})
    db.commit()
    return {"ok": True, "call_id": call.id, "handoff_created": handoff_created}


def update_customer(db: Session, c: Customer, *, name: str, language: str, notes: str, actor: str,
                    who: str | None) -> bool:
    """Owner edits a customer's name, preferred language and notes (SRS phase 3). Returns True if anything changed."""
    from app.domain.validators import LANGUAGES

    contact = c.primary_contact or (c.contacts[0] if c.links else None)
    before = {"name": c.name, "notes": c.notes, "preferred_language": contact.preferred_language if contact else None}
    after = {"name": " ".join(name.split())[:200] or None, "notes": notes.strip()[:2000] or None,
             "preferred_language": language if language in LANGUAGES else before["preferred_language"]}
    if not after["name"]:
        raise StageError("Name cannot be empty.")
    changed = {k: v for k, v in after.items() if v != before[k]}
    if not changed:
        return False
    c.name, c.notes = after["name"], after["notes"]
    if contact is not None:
        contact.preferred_language = after["preferred_language"]
        if not contact.name or contact.name == before["name"]:
            contact.name = after["name"]
    activity.log(db, actor=actor, who=who, action="customer_updated", entity="customer", entity_id=c.id,
                 customer_id=c.id, before={k: before[k] for k in changed}, after=changed)
    db.commit()
    return True


def create_callback(db: Session, *, phone: str, name: str, note: str, priority: str, actor: str,
                    who: str | None, customer_id: int | None = None) -> Handoff:
    """Owner adds a callback by hand (SRS 19: create and resolve callbacks)."""
    from app.domain.validators import normalize_phone

    p = normalize_phone(phone)
    if not p:
        raise StageError("Enter a valid mobile number.")
    if not note.strip():
        raise StageError("Write why to call back.")
    contact = upsert_contact(db, p, name.strip() or None)
    if customer_id is None and contact.links:
        customer_id = contact.links[0].customer_id
    h = Handoff(contact_id=contact.id, customer_id=customer_id, reason="owner_added", note=note.strip()[:1000],
                priority=priority if priority in PRIORITIES else "normal")
    db.add(h)
    db.flush()
    activity.log(db, actor=actor, who=who, action="handoff_created", entity="handoff", entity_id=h.id,
                 contact_id=contact.id, customer_id=customer_id, after={"priority": h.priority, "note": h.note})
    db.commit()
    return h
