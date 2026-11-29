"""WhatsApp messages (doc 04 "Triggers", doc 09 D18).

Automatic: request received (+ owner alert), slot confirmed, slot reminder, posted (status update),
card ready (if enabled), callback promise (+ owner alert).
Only when the owner presses Send: payment receipt, balance reminder (never automatic).
Customer messages go to the request's contact (the phone), never guessed from a customer."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.db.models import Handoff, Payment, Request, WhatsAppMessage
from app.domain import brain
from app.domain.business import Biz, callback_when
from app.domain.stages import item_label, slot_label
from app.domain.validators import SERVICE_LABELS
from app.messaging.service import send_template
from app.timeutil import fmt_date, fmt_time, local_now, local_to_utc


def _lang(req: Request | None, biz: Biz, contact=None) -> str:
    lang = (contact.preferred_language if contact else None) or (req.language if req else None)
    return lang or biz.default_language or "te"


def _name(req: Request) -> str:
    if req.contact and req.contact.name:
        return req.contact.name
    return req.customer.name if req.customer and req.customer.name else "Sir/Madam"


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
    service = SERVICE_LABELS.get(req.service, req.service).lower()
    send_template(db, to=req.phone, template="request_received", language=_lang(req, biz), request_id=req.id,
                  params=[_name(req), service, _docs_text(db, req.service, biz)])
    send_template(db, to=biz.owner_phone, template="owner_new_request", language="en", request_id=req.id,
                  params=[service, req.customer.name or "-", req.phone or "-", _short_details(req),
                          "Yes" if req.urgent else "No"])


def on_slot_booked(db: Session, req: Request, biz: Biz) -> None:
    send_template(db, to=req.phone, template="slot_confirmed", language=_lang(req, biz), request_id=req.id, params=[
        _name(req), slot_label(req.service), fmt_date(req.slot_datetime), fmt_time(req.slot_datetime),
        req.slot_place, _docs_text(db, req.service, biz),
    ])


def on_posted(db: Session, req: Request, biz: Biz) -> None:
    update = f"sent by speed post on {fmt_date(req.stage_updated_at)}, tracking number {req.tracking_number}"
    send_template(db, to=req.phone, template="status_update", language=_lang(req, biz), request_id=req.id,
                  params=[_name(req), item_label(req.service), update])


def on_card_ready(db: Session, req: Request, biz: Biz) -> None:
    send_template(db, to=req.phone, template="card_ready", language=_lang(req, biz), request_id=req.id,
                  params=[_name(req), item_label(req.service)])


def on_status_update(db: Session, req: Request, biz: Biz, update_text: str) -> None:
    send_template(db, to=req.phone, template="status_update", language=_lang(req, biz), request_id=req.id,
                  params=[_name(req), SERVICE_LABELS.get(req.service, req.service).lower(), update_text])


def send_payment_receipt(db: Session, req: Request, payment: Payment, biz: Biz) -> WhatsAppMessage:
    """Owner pressed Send (never automatic)."""
    from app.domain.register import inr, mode_label

    return send_template(db, to=req.phone, template="payment_receipt", language=_lang(req, biz), request_id=req.id,
                         params=[_name(req), inr(payment.amount_inr), mode_label(payment.mode), fmt_date(payment.paid_at),
                                 SERVICE_LABELS.get(req.service, req.service).lower(), inr(req.balance_inr)])


def send_balance_reminder(db: Session, req: Request, biz: Biz) -> WhatsAppMessage:
    """Owner pressed Send (never automatic)."""
    from app.domain.register import inr

    return send_template(db, to=req.phone, template="balance_reminder", language=_lang(req, biz), request_id=req.id,
                         params=[_name(req), inr(req.balance_inr), SERVICE_LABELS.get(req.service, req.service).lower()])


def on_handoff(db: Session, h: Handoff, biz: Biz, call_id: int | None = None) -> str:
    when = callback_when(biz, local_now())
    summary = h.note or "-"
    if h.request:
        summary = f"[{SERVICE_LABELS.get(h.request.service)} #{h.request.id}, {h.request.stage}] {summary}"
    contact = h.contact
    name = (contact.name if contact and contact.name else None) or (h.customer.name if h.customer else None)
    send_template(db, to=biz.owner_phone, template="owner_handoff", language="en", request_id=h.request_id,
                  call_id=call_id, params=[name or "Caller", contact.phone if contact else "-",
                                           h.reason, "Yes" if h.urgent else "No", summary[:900]])
    if contact:
        send_template(db, to=contact.phone, template="callback_promise", language=_lang(h.request, biz, contact),
                      request_id=h.request_id, call_id=call_id, params=[name or "Sir/Madam", biz.owner_name, when])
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
        send_template(db, to=req.phone, template="slot_reminder", language=_lang(req, biz), request_id=req.id, params=[
            slot_label(req.service), day_key, fmt_time(req.slot_datetime), req.slot_place,
        ])
        sent += 1
    db.commit()
    return sent


def tomorrow_local() -> date:
    return (local_now() + timedelta(days=1)).date()
