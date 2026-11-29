"""Automatic WhatsApp messages (doc 04 "Triggers")."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.db.models import Customer, Handoff, Request, WhatsAppMessage
from app.domain import brain
from app.domain.business import Biz, callback_when
from app.domain.stages import item_label, slot_label
from app.domain.validators import SERVICE_LABELS
from app.messaging.service import send_template
from app.timeutil import fmt_date, fmt_time, local_now, local_to_utc


def _lang(customer: Customer | None, biz: Biz) -> str:
    return (customer.preferred_language if customer else None) or biz.default_language or "te"


def _name(customer: Customer | None) -> str:
    return customer.name if customer and customer.name else "Sir/Madam"


def _docs_text(db: Session, service: str, biz: Biz) -> str:
    docs = brain.documents_for(db, service)
    return ", ".join(docs) if docs else f"{biz.owner_name} will tell you the documents needed"


def _short_details(req: Request) -> str:
    parts = []
    for k, v in req.fields.items():
        if isinstance(v, list):
            v = " / ".join(str(x) for x in v)
        parts.append(f"{k.replace('_', ' ')}: {v}")
    return "; ".join(parts)[:900]


def on_request_created(db: Session, req: Request, biz: Biz) -> None:
    c = req.customer
    service = SERVICE_LABELS.get(req.service, req.service).lower()
    send_template(db, to=c.phone, template="request_received", language=_lang(c, biz), request_id=req.id,
                  params=[_name(c), service, _docs_text(db, req.service, biz)])
    send_template(db, to=biz.owner_phone, template="owner_new_request", language="en", request_id=req.id,
                  params=[service, c.name or "-", c.phone, _short_details(req), "Yes" if req.urgent else "No"])


def on_slot_booked(db: Session, req: Request, biz: Biz) -> None:
    c = req.customer
    send_template(db, to=c.phone, template="slot_confirmed", language=_lang(c, biz), request_id=req.id, params=[
        _name(c), slot_label(req.service), fmt_date(req.slot_datetime), fmt_time(req.slot_datetime),
        req.slot_place, _docs_text(db, req.service, biz),
    ])


def on_dispatched(db: Session, req: Request, biz: Biz) -> None:
    c = req.customer
    update = f"sent by speed post on {fmt_date(req.stage_updated_at)}, tracking number {req.tracking_number}"
    send_template(db, to=c.phone, template="status_update", language=_lang(c, biz), request_id=req.id,
                  params=[_name(c), item_label(req.service), update])


def on_card_ready(db: Session, req: Request, biz: Biz) -> None:
    c = req.customer
    send_template(db, to=c.phone, template="card_ready", language=_lang(c, biz), request_id=req.id,
                  params=[_name(c), item_label(req.service)])


def on_status_update(db: Session, req: Request, biz: Biz, update_text: str) -> None:
    c = req.customer
    send_template(db, to=c.phone, template="status_update", language=_lang(c, biz), request_id=req.id,
                  params=[_name(c), SERVICE_LABELS.get(req.service, req.service).lower(), update_text])


def on_handoff(db: Session, h: Handoff, biz: Biz, call_id: int | None = None) -> str:
    c = h.customer
    when = callback_when(biz, local_now())
    summary = h.note or "-"
    if h.request:
        summary = f"[{SERVICE_LABELS.get(h.request.service)} #{h.request.id}, {h.request.stage}] {summary}"
    send_template(db, to=biz.owner_phone, template="owner_handoff", language="en", request_id=h.request_id,
                  call_id=call_id, params=[c.name if c and c.name else "Caller", c.phone if c else "-",
                                           h.reason, "Yes" if h.urgent else "No", summary[:900]])
    if c:
        send_template(db, to=c.phone, template="callback_promise", language=_lang(c, biz), request_id=h.request_id,
                      call_id=call_id, params=[_name(c), biz.owner_name, when])
    return when


def send_slot_reminders(db: Session, biz: Biz, for_day: date) -> int:
    """Send `slot_reminder` for every slot on `for_day` (local date). Safe to run twice."""
    start = local_to_utc(datetime.combine(for_day, datetime.min.time()))
    end = start + timedelta(days=1)
    reqs = (db.query(Request)
            .filter(Request.stage == "slot_booked", Request.slot_datetime >= start, Request.slot_datetime < end).all())
    sent = 0
    for req in reqs:
        day_key = fmt_date(req.slot_datetime)
        already = (db.query(WhatsAppMessage)
                   .filter(WhatsAppMessage.related_request_id == req.id, WhatsAppMessage.template == "slot_reminder",
                           WhatsAppMessage.status != "failed").all())
        if any(day_key in m.params for m in already):
            continue
        c = req.customer
        send_template(db, to=c.phone, template="slot_reminder", language=_lang(c, biz), request_id=req.id, params=[
            slot_label(req.service), day_key, fmt_time(req.slot_datetime), req.slot_place,
        ])
        sent += 1
    db.commit()
    return sent


def tomorrow_local() -> date:
    return (local_now() + timedelta(days=1)).date()
