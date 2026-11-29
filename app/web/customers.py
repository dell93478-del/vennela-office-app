"""Customers & documents: customer list/detail, stage tracker, document vault, history."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import Activity, Call, Customer, Document, Request as Req, WhatsAppMessage
from app.domain import documents, register, services
from app.domain.business import get_biz
from app.domain.stages import (
    TERMINAL_STAGES, StageError, allowed_stages, flow_for, has_card, next_stage, stage_label,
)
from app.domain.validators import normalize_phone
from app.messaging import service as wa
from app.messaging import triggers
from app.timeutil import local_to_utc
from app.web.auth import CurrentUser, require_login
from app.web.common import back, referer_path, render, short_when

router = APIRouter(tags=["office app"])
login_required = Depends(require_login)


def _req(db: Session, request_id: int) -> Req:
    req = db.get(Req, request_id)
    if req is None:
        raise HTTPException(404)
    return req


def _customer_url(req: Req) -> str:
    return f"/customers/{req.customer_id}#req-{req.id}"


# ---------------------------------------------------------------- list

@router.get("/customers", response_class=HTMLResponse)
def customer_list(request: Request, q: str = "", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    query = db.query(Customer)
    term = q.strip()
    if term:
        p = normalize_phone(term)
        digits = "".join(ch for ch in term if ch.isdigit())
        compact = term.upper().replace(" ", "").replace("-", "")
        conds = [Customer.name.ilike(f"%{term}%"), Req.vehicle_number.contains(compact),
                 Req.application_number.contains(compact)]
        if p:
            conds.append(Customer.phone == p)
        if len(digits) >= 4:
            conds.append(Customer.phone.contains(digits))
        query = query.outerjoin(Req, Req.customer_id == Customer.id).filter(or_(*conds)).distinct()
    rows = query.order_by(Customer.updated_at.desc()).limit(200).all()
    if term and len(rows) == 1:
        return back(request, f"/customers/{rows[0].id}")
    return render(request, "customers.html", user=user, page="customers", customers=rows, q=q)


# ---------------------------------------------------------------- detail

def _history(db: Session, c: Customer) -> list[dict]:
    req_ids = [r.id for r in c.requests] or [-1]
    items = []
    calls = db.query(Call).filter(or_(Call.customer_id == c.id, Call.from_phone == c.phone)).all()
    for call in calls:
        mins = f" · {round((call.duration_s or 0) / 60)} min" if call.duration_s else ""
        items.append({"at": call.started_at or call.created_at, "kind": f"Ravi call{mins}",
                      "text": call.summary or (call.intent or "Call").replace("_", " "), "link": f"/calls?sel={call.id}",
                      "link_text": "Listen" if call.recording_url or call.recording_path else "Open"})
    msgs = db.query(WhatsAppMessage).filter(or_(WhatsAppMessage.phone == c.phone,
                                                WhatsAppMessage.related_request_id.in_(req_ids))).all()
    for m in msgs:
        if m.direction == "out" and m.phone != c.phone:
            continue  # owner alerts
        label = {"request_received": "Request received + document list sent", "slot_confirmed": "Slot confirmation sent",
                 "slot_reminder": "Slot reminder sent", "status_update": "Status update sent",
                 "card_ready": "Card-ready message sent", "callback_promise": "Callback promise sent"}.get(m.template, m.body)
        items.append({"at": m.created_at, "kind": f"WhatsApp {m.direction}" + (" · failed" if m.status == "failed" else ""),
                      "text": label if m.direction == "out" else (m.body or "Message")})
    acts = (db.query(Activity).filter(or_(Activity.customer_id == c.id, Activity.request_id.in_(req_ids)))
            .filter(Activity.actor.in_(["owner", "builder", "system"]))
            .filter(Activity.action.notin_(["document_viewed"])).all())
    for a in acts:
        text = describe_activity(a)
        if text:
            items.append({"at": a.created_at, "kind": "You" if a.actor in ("owner", "builder") else "System", "text": text})
    for r in c.requests:
        if r.stage in TERMINAL_STAGES and r.done_at:
            items.append({"at": r.done_at, "kind": "Done", "text": f"{SERVICE(r)} · {register.ref(r)}"})
    return sorted(items, key=lambda x: x["at"], reverse=True)


def SERVICE(r: Req) -> str:
    from app.domain.validators import SERVICE_LABELS
    return SERVICE_LABELS.get(r.service, r.service)


def describe_activity(a: Activity) -> str | None:
    d, b = a.after, a.before
    if d.get("redacted"):
        return a.action.replace("_", " ").capitalize()
    act = a.action
    if act == "stage_changed":
        text = f"Moved to “{d.get('stage', '').replace('_', ' ')}”"
        if d.get("stage") == "slot_booked" and d.get("slot_place"):
            text += f" · slot at {d['slot_place']}"
        if d.get("tracking_number"):
            text += f" · tracking {d['tracking_number']}"
        return text + (f" — {d['note']}" if d.get("note") else "")
    if act == "document_status":
        return f"Marked {d.get('label')} as {documents.STATUS_LABELS.get(d.get('status'), d.get('status')).lower()}"
    if act == "document_uploaded":
        return f"Uploaded {d.get('label')}"
    if act == "document_auto_deleted":
        return f"Scan of {d.get('label')} deleted (retention period over)"
    if act == "note":
        return f"Note: {d.get('note')}"
    if act == "payment_added":
        return f"Payment {register.inr(d.get('amount_inr'))} · {str(d.get('mode', '')).upper() if d.get('mode') == 'upi' else str(d.get('mode', '')).capitalize()}"
    if act == "total_charge_set":
        return f"Charge set to {register.inr(d.get('total_charge_inr'))}"
    if act == "card_received":
        return "Card received at our office"
    if act == "card_handed_over":
        return "Card handed to customer"
    if act == "handoff_resolved":
        return "Called back"
    if act == "request_created":
        return f"New {SERVICE_LABELS_LOWER.get(d.get('service'), 'request')} entered at the office" if a.actor != "ravi" else None
    if act == "fields_updated":
        return "Details updated"
    return None


from app.domain.validators import SERVICE_LABELS as _SL  # noqa: E402
SERVICE_LABELS_LOWER = {k: v.lower() for k, v in _SL.items()}


@router.get("/customers/{customer_id}", response_class=HTMLResponse)
def customer_detail(request: Request, customer_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404)
    calls_count = db.query(Call).filter(or_(Call.customer_id == c.id, Call.from_phone == c.phone)).count()
    open_reqs = [r for r in c.requests if r.stage not in TERMINAL_STAGES or r.card_status == "at_office"]
    stage_info = {}
    for r in c.requests:
        flow = flow_for(r.service)
        current = flow.index(r.stage) if r.stage in flow else -1
        stage_info[r.id] = {"flow": flow, "current": current, "next": next_stage(r.service, r.stage),
                            "allowed": allowed_stages(r.service)}
    return render(request, "customer_detail.html", user=user, page="customers", c=c, calls_count=calls_count,
                  open_reqs=open_reqs, stage_info=stage_info, history=_history(db, c), biz=get_biz(db),
                  offices=register.offices(db), has_card=has_card, wa_link=_wa_link(c.phone))


def _wa_link(phone: str) -> str:
    return "https://wa.me/" + "".join(ch for ch in phone if ch.isdigit())


# ---------------------------------------------------------------- request actions

@router.post("/requests/{request_id}/stage")
def change_stage(request: Request, request_id: int, stage: str = Form(...), slot_datetime: str = Form(""),
                 slot_place: str = Form(""), tracking_number: str = Form(""), note: str = Form(""),
                 user: CurrentUser = login_required, db: Session = Depends(get_db)):
    req = _req(db, request_id)
    try:
        slot_utc = local_to_utc(datetime.fromisoformat(slot_datetime)) if slot_datetime else None
    except ValueError:
        return back(request, _customer_url(req), "Please check the slot date and time.", "warn")
    try:
        services.change_stage(db, req, stage, actor=user.role, who=user.name, slot_datetime=slot_utc,
                              slot_place=slot_place, tracking_number=tracking_number, note=note or None)
    except StageError as e:
        db.rollback()
        return back(request, _customer_url(req), str(e), "warn")
    msg = f"Moved to “{stage_label(req.service, stage)}”."
    if stage in ("slot_booked", "dispatched"):
        msg += " WhatsApp sent to the customer."
    return back(request, _customer_url(req), msg)


@router.post("/requests/{request_id}/office")
def set_office(request: Request, request_id: int, office_id: str = Form(""), user: CurrentUser = login_required,
               db: Session = Depends(get_db)):
    from app.domain import activity

    req = _req(db, request_id)
    before = req.rto_office_id
    req.rto_office_id = int(office_id) if office_id.isdigit() else None
    activity.log(db, actor=user.role, who=user.name, action="office_set", entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before={"rto_office_id": before},
                 after={"rto_office_id": req.rto_office_id})
    db.commit()
    return back(request, referer_path(request, _customer_url(req)), "RTO office saved.")


@router.post("/requests/{request_id}/note")
def add_note(request: Request, request_id: int, text: str = Form(...), user: CurrentUser = login_required,
             db: Session = Depends(get_db)):
    req = _req(db, request_id)
    if text.strip():
        services.add_note(db, req, text, actor=user.role, who=user.name)
    return back(request, _customer_url(req), "Note added.")


@router.post("/requests/{request_id}/status_update")
def status_update(request: Request, request_id: int, text: str = Form(...), user: CurrentUser = login_required,
                  db: Session = Depends(get_db)):
    req = _req(db, request_id)
    if text.strip():
        triggers.on_status_update(db, req, get_biz(db), text.strip())
        from app.domain import activity
        activity.log(db, actor=user.role, who=user.name, action="whatsapp_status_update", entity="request",
                     entity_id=req.id, request_id=req.id, customer_id=req.customer_id, after={"text": text.strip()})
        db.commit()
    return back(request, _customer_url(req), "Update sent on WhatsApp.")


@router.post("/whatsapp/{message_id}/resend")
def resend(request: Request, message_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    msg = db.get(WhatsAppMessage, message_id)
    if msg is None or msg.direction != "out" or not msg.template:
        raise HTTPException(404)
    new = wa.resend(db, msg)
    db.commit()
    return back(request, referer_path(request), f"Resent ({new.status}).")


# ---------------------------------------------------------------- documents

@router.post("/documents/{doc_id}/next")
def document_next(request: Request, doc_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404)
    try:
        documents.set_status(db, doc, documents.next_status(doc), actor=user.role, who=user.name)
    except documents.DocumentError as e:
        return back(request, _customer_url(doc.request), str(e), "warn")
    return back(request, _customer_url(doc.request))


@router.post("/requests/{request_id}/documents")
async def upload_document(request: Request, request_id: int, file: UploadFile = File(...), document_id: str = Form(""),
                          label: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    req = _req(db, request_id)
    data = await file.read(documents.MAX_BYTES + 1)
    try:
        documents.store_file(db, req, data=data, mime=file.content_type or "", filename=file.filename,
                             source="upload", document_id=int(document_id) if document_id.isdigit() else None,
                             label=label or None, actor=user.role, who=user.name)
    except documents.DocumentError as e:
        db.rollback()
        return back(request, _customer_url(req), str(e), "warn")
    return back(request, _customer_url(req), "Document uploaded (stored encrypted).")


@router.get("/documents/{doc_id}/file")
def document_file(doc_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404)
    try:
        data = documents.read_file(db, doc, actor=user.role, who=user.name)
    except documents.DocumentError as e:
        raise HTTPException(404, str(e))
    safe = "".join(ch for ch in (doc.original_name or doc.label) if ch.isalnum() or ch in "._- ")[:80] or "document"
    return Response(data, media_type=doc.mime or "application/octet-stream", headers={
        "Content-Disposition": f'inline; filename="{safe}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- delete customer

@router.post("/customers/{customer_id}/delete")
def delete_customer(request: Request, customer_id: int, confirm: str = Form(""), user: CurrentUser = login_required,
                    db: Session = Depends(get_db)):
    if not user.is_owner:
        return back(request, f"/customers/{customer_id}", "Only the owner can delete a customer.", "warn")
    if confirm.strip().upper() != "DELETE":
        return back(request, f"/customers/{customer_id}", "Type DELETE to confirm.", "warn")
    try:
        services.delete_customer_data(db, customer_id, actor=user.role, who=user.name)
    except services.NotFound:
        raise HTTPException(404)
    return back(request, "/customers", "All personal data for this customer was deleted.")


__all__ = ["router", "short_when"]
