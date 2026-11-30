"""Customers & documents: customer list/detail, stage tracker, document vault, history."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import exists, or_
from sqlalchemy.orm import Session

from app.db.models import RtoOffice, Activity, Call, Contact, ContactCustomer, Customer, Document, Request as Req, RequestParty, WhatsAppMessage
from app.db.base import get_db
from app.domain import activity, documents, register, services
from app.domain.business import get_biz
from app.domain.stages import StageError, allowed_stages, flow_for, has_card, next_stage, stage_label
from app.domain.validators import SERVICE_LABELS, normalize_phone
from app.messaging import service as wa
from app.messaging import triggers
from app.timeutil import local_to_utc
from app.web.auth import CurrentUser, require_login
from app.web.common import back, referer_path, render, small_int

router = APIRouter(tags=["office app"])
login_required = Depends(require_login)
ROLE_LABELS = {"applicant": "Applicant", "seller": "Seller", "buyer": "Buyer", "owner": "Owner"}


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
        phone_conds = []
        if p:
            phone_conds.append(Contact.phone == p)
        if len(digits) >= 4:
            phone_conds.append(Contact.phone.contains(digits))
        # Plate, application / LL / DL / challan number, tracking number — in columns or the request details
        id_match = or_(Req.vehicle_number.ilike(f"%{compact}%"), Req.application_number.ilike(f"%{compact}%"),
                       Req.tracking_number.ilike(f"%{compact}%"), Req.fields_json.ilike(f"%{term}%"),
                       Req.fields_json.ilike(f"%{compact}%"))
        conds = [Customer.name.ilike(f"%{term}%"),
                 exists().where((Req.customer_id == Customer.id) & id_match),
                 exists().where((RequestParty.customer_id == Customer.id) & (RequestParty.request_id == Req.id) & id_match)]
        if phone_conds:
            conds.append(exists().where((ContactCustomer.customer_id == Customer.id)
                                        & (ContactCustomer.contact_id == Contact.id) & or_(*phone_conds)))
        query = query.filter(or_(*conds))
    rows = query.order_by(Customer.updated_at.desc()).limit(200).all()
    if term and len(rows) == 1:
        return back(request, f"/customers/{rows[0].id}")
    reqs = {c.id: services.requests_for_customer(db, c) for c in rows}
    return render(request, "customers.html", user=user, page="customers", customers=rows, reqs=reqs, q=q,
                  is_open=services.is_open)


# ---------------------------------------------------------------- detail

def _history(db: Session, c: Customer, reqs: list[Req]) -> list[dict]:
    req_ids = [r.id for r in reqs] or [-1]
    contact_ids = [lk.contact_id for lk in c.links] or [-1]
    phones = [lk.contact.phone for lk in c.links] or ["-"]
    items = []
    for call in db.query(Call).filter(Call.contact_id.in_(contact_ids)).all():
        mins = f" · {round((call.duration_s or 0) / 60)} min" if call.duration_s else ""
        items.append({"at": call.started_at or call.created_at, "kind": f"Ravi call{mins}",
                      "text": call.summary or (call.intent or "Call").replace("_", " "), "link": f"/calls?sel={call.id}",
                      "link_text": "Listen" if call.recording_url or call.recording_path else "Open"})
    msgs = db.query(WhatsAppMessage).filter(or_(WhatsAppMessage.phone.in_(phones),
                                                WhatsAppMessage.related_request_id.in_(req_ids))).all()
    for m in msgs:
        if m.direction == "out" and m.phone not in phones:
            continue  # owner alerts
        label = {"request_received": "Request received + document list sent", "slot_confirmed": "Slot confirmation sent",
                 "slot_reminder": "Slot reminder sent", "status_update": "Status update sent",
                 "card_ready": "Card-ready message sent", "callback_promise": "Callback promise sent",
                 "payment_receipt": "Payment receipt sent", "balance_reminder": "Balance reminder sent"}.get(m.template, m.body)
        items.append({"at": m.created_at, "kind": f"WhatsApp {m.direction}" + (" · failed" if m.status == "failed" else ""),
                      "text": label if m.direction == "out" else (m.body or "Message")})
    acts = (db.query(Activity).filter(or_(Activity.customer_id == c.id, Activity.request_id.in_(req_ids)))
            .filter(Activity.actor.in_(["owner", "builder", "system"]))
            .filter(Activity.action.notin_(["document_viewed"])).all())
    for a in acts:
        text = describe_activity(a)
        if text:
            items.append({"at": a.created_at, "kind": "You" if a.actor in ("owner", "builder") else "System", "text": text})
    for r in reqs:
        if r.done_at and not services.is_open(r):
            items.append({"at": r.done_at, "kind": "Done", "text": f"{SERVICE_LABELS.get(r.service)} · {register.ref(r)}"})
    return sorted(items, key=lambda x: x["at"], reverse=True)


def describe_activity(a: Activity) -> str | None:
    d = a.after
    if d.get("redacted"):
        return a.action.replace("_", " ").capitalize()
    act = a.action
    if act == "stage_changed":
        text = f"Moved to “{stage_label(d.get('stage', ''))}”"
        if d.get("stage") == "slot_booked" and d.get("slot_place"):
            text += f" · slot at {d['slot_place']}"
        if d.get("tracking_number"):
            text += f" · tracking {d['tracking_number']}"
        return text + (f" — {d['note']}" if d.get("note") else "")
    if act == "request_confirmed":
        return "Confirmed the request from Ravi"
    if act == "document_status":
        return f"Marked {d.get('label')} as {documents.STATUS_LABELS.get(d.get('status'), d.get('status')).lower()}"
    if act == "document_uploaded":
        return f"Uploaded {d.get('label')}"
    if act == "document_auto_deleted":
        return f"Scan of {d.get('label')} deleted (retention period over)"
    if act == "note":
        return f"Note: {d.get('note')}"
    if act in ("payment_added", "payment_reversal", "payment_adjustment"):
        kind = {"payment_added": "Payment", "payment_reversal": "Payment reversed", "payment_adjustment": "Adjustment"}[act]
        return f"{kind} {register.inr(d.get('amount_inr'))}" + (f" — {d.get('note')}" if act != "payment_added" and d.get("note") else "")
    if act == "total_charge_set":
        return f"Charge set to {register.inr(d.get('total_charge_inr'))}"
    if act == "card_received":
        return "Card received at our office"
    if act == "card_handed_over":
        return "Card handed to customer"
    if act == "handover_exception":
        return f"Card handed over with {register.inr(d.get('balance_inr'))} due — {d.get('reason')}"
    if act == "handoff_resolved":
        return "Called back"
    if act == "request_created" and a.actor != "ravi":
        return f"New {SERVICE_LABELS.get(d.get('service'), 'request').lower()} entered at the office"
    if act == "fields_updated":
        return "Details updated"
    if act == "whatsapp_sent_manual":
        return f"Sent {str(d.get('template', '')).replace('_', ' ')} on WhatsApp"
    return None


@router.get("/customers/{customer_id}", response_class=HTMLResponse)
def customer_detail(request: Request, customer_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404)
    reqs = services.requests_for_customer(db, c)
    contact_ids = [lk.contact_id for lk in c.links] or [-1]
    calls = db.query(Call).filter(Call.contact_id.in_(contact_ids)).order_by(Call.id.desc()).all()
    calls_count = len(calls)
    open_reqs = [r for r in reqs if services.is_open(r) or r.card_status == "at_office"]
    stage_info = {}
    for r in reqs:
        flow = flow_for(db, r.service)
        current = flow.index(r.stage) if r.stage in flow else -1
        stage_info[r.id] = {"flow": flow, "current": current, "next": next_stage(db, r.service, r.stage),
                            "allowed": allowed_stages(db, r.service)}
    primary = c.primary_contact or (c.contacts[0] if c.links else None)
    past_reqs = [r for r in reqs if r not in open_reqs]
    return render(request, "customer_detail.html", user=user, page="customers", c=c, reqs=reqs, calls_count=calls_count,
                  calls=calls, past_reqs=past_reqs,
                  open_reqs=open_reqs, stage_info=stage_info, history=_history(db, c, reqs), biz=get_biz(db),
                  offices=register.offices(db), has_card=has_card, primary=primary, ROLE_LABELS=ROLE_LABELS,
                  wa_link=_wa_link(primary.phone) if primary else None)


def _wa_link(phone: str) -> str:
    return "https://wa.me/" + "".join(ch for ch in phone if ch.isdigit())


@router.post("/customers/{customer_id}/link")
def link_phone(request: Request, customer_id: int, phone: str = Form(...), relation: str = Form("family"),
               name: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    p = normalize_phone(phone)
    if c is None:
        raise HTTPException(404)
    if not p:
        return back(request, f"/customers/{customer_id}", "Enter a valid mobile number.", "warn")
    contact = services.upsert_contact(db, p, name or None)
    services.link(db, contact, c, relation)
    activity.log(db, actor=user.role, who=user.name, action="phone_linked", entity="customer", entity_id=c.id,
                 customer_id=c.id, contact_id=contact.id, after={"relation": relation})
    db.commit()
    return back(request, f"/customers/{customer_id}", "Phone number linked.")


@router.post("/customers/{customer_id}/edit")
def edit_customer(request: Request, customer_id: int, name: str = Form(""), language: str = Form(""),
                  notes: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404)
    try:
        changed = services.update_customer(db, c, name=name, language=language, notes=notes, actor=user.role, who=user.name)
    except StageError as e:
        db.rollback()
        return back(request, f"/customers/{customer_id}", str(e), "warn")
    return back(request, f"/customers/{customer_id}", "Customer saved." if changed else "Nothing changed.")


@router.post("/customers/{customer_id}/callback")
def customer_callback(request: Request, customer_id: int, note: str = Form(""), priority: str = Form("normal"),
                      user: CurrentUser = login_required, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404)
    if not c.phone:
        return back(request, f"/customers/{customer_id}", "This customer has no phone number.", "warn")
    try:
        services.create_callback(db, phone=c.phone, name=c.name or "", note=note, priority=priority,
                                 actor=user.role, who=user.name, customer_id=c.id)
    except StageError as e:
        db.rollback()
        return back(request, f"/customers/{customer_id}", str(e), "warn")
    return back(request, f"/customers/{customer_id}", "Callback added to Today.")


# ---------------------------------------------------------------- request actions

@router.post("/requests/{request_id}/confirm")
def confirm(request: Request, request_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    req = _req(db, request_id)
    services.confirm_request(db, req, actor=user.role, who=user.name)
    return back(request, referer_path(request, _customer_url(req)), "Request confirmed.")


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
    msg = f"Moved to “{stage_label(stage)}”."
    if stage in ("slot_booked", "posted"):
        msg += " WhatsApp sent to the customer."
    return back(request, _customer_url(req), msg)


@router.post("/requests/{request_id}/office")
def set_office(request: Request, request_id: int, office_id: str = Form(""), user: CurrentUser = login_required,
               db: Session = Depends(get_db)):
    req = _req(db, request_id)
    before = req.rto_office_id
    oid = small_int(office_id)
    req.rto_office_id = oid if oid and db.get(RtoOffice, oid) else None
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
        activity.log(db, actor=user.role, who=user.name, action="whatsapp_sent_manual", entity="request",
                     entity_id=req.id, request_id=req.id, customer_id=req.customer_id,
                     after={"template": "status_update", "text": text.strip()})
        db.commit()
    return back(request, _customer_url(req), "Update sent on WhatsApp.")


@router.post("/whatsapp/{message_id}/resend")
def resend(request: Request, message_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    msg = db.get(WhatsAppMessage, message_id)
    if msg is None or msg.direction != "out" or not msg.template:
        raise HTTPException(404)
    try:
        new = wa.resend(db, msg)
    except ValueError:
        db.rollback()
        return back(request, referer_path(request), "This old message can't be resent. Send a new update instead.", "warn")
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


@router.post("/requests/{request_id}/documents/add")
def add_document_requirement(request: Request, request_id: int, label: str = Form(""), user: CurrentUser = login_required,
                             db: Session = Depends(get_db)):
    req = _req(db, request_id)
    try:
        documents.add_requirement(db, req, label, actor=user.role, who=user.name)
    except documents.DocumentError as e:
        db.rollback()
        return back(request, _customer_url(req), str(e), "warn")
    return back(request, _customer_url(req), "Added to the document list.")


@router.post("/documents/{doc_id}/remove")
def remove_document_requirement(request: Request, doc_id: int, user: CurrentUser = login_required,
                                db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404)
    url = _customer_url(doc.request)
    try:
        documents.remove_requirement(db, doc, actor=user.role, who=user.name)
    except documents.DocumentError as e:
        db.rollback()
        return back(request, url, str(e), "warn")
    return back(request, url, "Removed from the document list.")


@router.post("/requests/{request_id}/documents")
async def upload_document(request: Request, request_id: int, file: UploadFile = File(...), document_id: str = Form(""),
                          label: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    req = _req(db, request_id)
    data = await file.read(documents.MAX_BYTES + 1)
    try:
        documents.store_file(db, req, data=data, mime=file.content_type or "", filename=file.filename,
                             source="upload", document_id=small_int(document_id),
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
