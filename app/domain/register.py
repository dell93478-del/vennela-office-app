"""Register: replaces the paper notebooks (doc 07 §5, doc 09) — offices, cards, charges, payments.

Enforced here, not only in the UI:
- only the owner records charges and payments (builder: view only);
- payments are never edited or deleted: corrections are new reversal/adjustment rows with a note;
- a card at the office with a balance due cannot be handed over (HoldError → HTTP 409), unless
  the owner types a reason (handover exception, audited)."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.db.models import Activity, Payment, Request, RtoOffice
from app.domain import activity, documents
from app.domain.stages import (
    CARD_STATUS_LABELS, HoldError, PermissionDenied, StageError, has_card, last_stage, work_kind,
)
from app.domain.validators import SERVICE_LABELS, SERVICES, normalize_phone, normalize_vehicle_number
from app.timeutil import local_to_utc, to_local, utcnow

PAYMENT_MODES = ("cash", "upi", "bank", "other")
PAYMENT_STATUS_LABELS = {"no_charge": "No charge set", "not_paid": "Not paid", "part_paid": "Part paid", "fully_paid": "Fully paid"}


def inr(n: int | None) -> str:
    """Indian digit grouping: 123456 -> '₹1,23,456'."""
    if n is None:
        return "—"
    s = str(abs(int(n)))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("−" if n < 0 else "") + "₹" + s


def mode_label(mode: str | None) -> str:
    return "UPI" if mode == "upi" else (mode or "").capitalize()


def payment_status(req: Request) -> str:
    if not req.total_charge_inr:
        return "no_charge" if req.paid_inr <= 0 else "fully_paid"
    if req.paid_inr <= 0:
        return "not_paid"
    return "fully_paid" if req.paid_inr >= req.total_charge_inr else "part_paid"


def on_hold(req: Request) -> bool:
    return req.card_status == "at_office" and req.balance_inr > 0


def ready_for_handover(req: Request) -> bool:
    """Computed, never stored (doc 09 B9)."""
    return req.card_status == "at_office" and req.balance_inr == 0


def _require_owner(role: str, what: str) -> None:
    if role != "owner":
        raise PermissionDenied(f"Only the owner can {what}.")


def _office_role(role: str) -> None:
    if role not in ("owner", "builder"):
        raise PermissionDenied("Only the office can do this.")


def _log(db, req: Request, action: str, role: str, who: str | None, before=None, after=None):
    activity.log(db, actor=role, who=who, action=action, entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before=before, after=after)


def _money(req: Request) -> dict:
    return {"total_charge_inr": req.total_charge_inr, "paid_inr": req.paid_inr, "balance_inr": req.balance_inr}


# ---------------------------------------------------------------- money

def set_total(db: Session, req: Request, amount: int, *, role: str, who: str | None) -> None:
    _require_owner(role, "set charges")
    if amount < 0:
        raise StageError("The charge cannot be negative.")
    before = req.total_charge_inr
    req.total_charge_inr = amount
    _log(db, req, "total_charge_set", role, who, {"total_charge_inr": before}, {"total_charge_inr": amount})
    db.commit()


def _add(db: Session, req: Request, *, kind: str, amount: int, mode: str, note: str | None, role: str,
         who: str | None, reverses: Payment | None = None, paid_at: datetime | None = None) -> Payment:
    before = _money(req)
    p = Payment(request_id=req.id, kind=kind, amount_inr=amount, mode=mode, note=(note or "").strip() or None,
                paid_at=paid_at or utcnow(), recorded_by=who, reverses_payment_id=reverses.id if reverses else None)
    db.add(p)
    db.flush()
    db.refresh(req)
    activity.log(db, actor=role, who=who, action=f"payment_{kind}" if kind != "payment" else "payment_added",
                 entity="payment", entity_id=p.id, request_id=req.id, customer_id=req.customer_id, before=before,
                 after={"kind": kind, "amount_inr": amount, "mode": mode, "note": p.note, **_money(req)})
    db.commit()
    return p


def add_payment(db: Session, req: Request, amount: int, mode: str, *, role: str, who: str | None,
                note: str | None = None, paid_at: datetime | None = None) -> Payment:
    _require_owner(role, "record payments")
    if amount <= 0:
        raise StageError("Enter an amount above zero.")
    if mode not in PAYMENT_MODES:
        raise StageError("Choose cash, UPI, bank or other.")
    if req.total_charge_inr and amount > req.balance_inr:
        raise StageError(f"That is more than the balance ({inr(req.balance_inr)}).")
    return _add(db, req, kind="payment", amount=amount, mode=mode, note=note, role=role, who=who, paid_at=paid_at)


def pay_in_full(db: Session, req: Request, mode: str, *, role: str, who: str | None) -> Payment:
    if not req.total_charge_inr or req.balance_inr <= 0:
        raise StageError("There is no balance to collect.")
    return add_payment(db, req, req.balance_inr, mode, role=role, who=who, note="Balance paid in full")


def reverse_payment(db: Session, payment: Payment, *, note: str, role: str, who: str | None) -> Payment:
    """Cancel a wrong payment by adding its negative (doc 09 A4). The original row stays."""
    _require_owner(role, "correct payments")
    if payment.kind != "payment":
        raise StageError("Only a payment can be reversed.")
    if not (note or "").strip():
        raise StageError("Write why this payment is being reversed.")
    if db.query(Payment).filter_by(reverses_payment_id=payment.id).count():
        raise StageError("This payment was already reversed.")
    return _add(db, payment.request, kind="reversal", amount=-payment.amount_inr, mode=payment.mode, note=note,
                role=role, who=who, reverses=payment)


def adjust(db: Session, req: Request, amount: int, *, note: str, role: str, who: str | None) -> Payment:
    """A correction that is not a reversal of one payment (e.g. ₹100 counted twice) — plus or minus."""
    _require_owner(role, "correct payments")
    if amount == 0:
        raise StageError("Enter a non-zero amount (minus for less).")
    if not (note or "").strip():
        raise StageError("Write why this adjustment is needed.")
    return _add(db, req, kind="adjustment", amount=amount, mode="other", note=note, role=role, who=who)


# ---------------------------------------------------------------- cards

def card_received(db: Session, req: Request, *, role: str, who: str | None) -> None:
    """Card reached our office. Sends card_ready WhatsApp if enabled in Settings."""
    from app.domain.business import get_biz
    from app.messaging import triggers

    _office_role(role)
    if not has_card(req.service):
        raise StageError("This work has no card.")
    if req.card_status == "handed_over":
        raise StageError("The card was already handed over.")
    before = {"card_status": req.card_status}
    req.card_status, req.card_received_at = "at_office", utcnow()
    _log(db, req, "card_received", role, who, before, {"card_status": "at_office"})
    db.flush()
    biz = get_biz(db)
    if biz.card_ready_auto == "on":
        triggers.on_card_ready(db, req, biz)
    db.commit()


def hand_over(db: Session, req: Request, *, role: str, who: str | None, exception_reason: str | None = None) -> None:
    _office_role(role)
    if req.card_status != "at_office":
        raise StageError("Mark the card as received at the office first.")
    reason = (exception_reason or "").strip()
    exception = req.balance_inr > 0
    if exception and not (role == "owner" and reason):
        raise HoldError(f"Keep the card — {inr(req.balance_inr)} balance must be collected before handing over.")
    before = {"card_status": req.card_status, "stage": req.stage, "balance_inr": req.balance_inr}
    final = last_stage(db, req.service)
    req.card_status, req.handed_over_at = "handed_over", utcnow()
    req.stage, req.stage_updated_at = final, utcnow()
    documents.mark_job_done(req)
    if exception:
        _log(db, req, "handover_exception", role, who, before,
             {"card_status": "handed_over", "stage": final, "balance_inr": req.balance_inr, "reason": reason})
    else:
        _log(db, req, "card_handed_over", role, who, before, {"card_status": "handed_over", "stage": final})
    db.commit()


# ---------------------------------------------------------------- offices

def offices(db: Session, include_inactive: bool = False) -> list[RtoOffice]:
    q = db.query(RtoOffice)
    if not include_inactive:
        q = q.filter_by(active=True)
    return q.order_by(RtoOffice.name).all()


def add_office(db: Session, name: str, code: str | None, *, role: str, who: str | None) -> RtoOffice:
    _office_role(role)
    name = name.strip()
    if not name:
        raise StageError("Enter the office name.")
    o = RtoOffice(name=name, code=(code or "").strip().upper() or None, active=True)
    db.add(o)
    db.flush()
    activity.log(db, actor=role, who=who, action="office_added", entity="rto_office", entity_id=o.id,
                 after={"name": o.name, "code": o.code})
    db.commit()
    return o


def update_office(db: Session, office: RtoOffice, *, name: str, code: str | None, active: bool, role: str, who: str | None):
    _office_role(role)
    before = {"name": office.name, "code": office.code, "active": office.active}
    office.name, office.code, office.active = name.strip() or office.name, (code or "").strip().upper() or None, active
    activity.log(db, actor=role, who=who, action="office_updated", entity="rto_office", entity_id=office.id,
                 before=before, after={"name": office.name, "code": office.code, "active": office.active})
    db.commit()


# ---------------------------------------------------------------- listing

@dataclass
class Filters:
    office_id: int | None = None
    kind: str = "all"         # all | rc | licence | other
    card: str = "all"         # all | none | applied | at_office | handed_over | ready
    payment: str = "all"      # all | not_paid | part_paid | fully_paid | no_charge
    date_from: date | None = None
    date_to: date | None = None
    q: str = ""               # name, phone, vehicle no., application / LL / DL no.


def _matches(r: Request, term: str) -> bool:
    t = term.lower()
    compact = t.replace(" ", "").replace("-", "")
    digits = "".join(ch for ch in t if ch.isdigit())
    hay = " ".join(filter(None, [r.customer.name if r.customer else "", r.vehicle_number, r.application_number,
                                 r.tracking_number, r.fields_json])).lower()
    if t in hay or (compact and compact in hay.replace(" ", "")):
        return True
    if len(digits) >= 4:
        phones = [r.contact.phone if r.contact else ""] + [lk.contact.phone for lk in (r.customer.links if r.customer else [])]
        return any(digits[-10:] in (p or "") for p in phones)
    return False


def rows(db: Session, f: Filters) -> list[Request]:
    q = db.query(Request).filter(Request.stage != "cancelled")
    if f.office_id:
        q = q.filter(Request.rto_office_id == f.office_id)
    if f.card not in ("all", "ready", "hold"):
        q = q.filter(Request.card_status == f.card)
    if f.date_from:
        q = q.filter(Request.created_at >= local_to_utc(datetime.combine(f.date_from, datetime.min.time())))
    if f.date_to:
        q = q.filter(Request.created_at < local_to_utc(datetime.combine(f.date_to + timedelta(days=1), datetime.min.time())))
    out = q.order_by(Request.created_at.desc()).all()
    if f.card == "ready":
        out = [r for r in out if ready_for_handover(r)]
    if f.card == "hold":
        out = [r for r in out if r.card_status == "at_office" and on_hold(r)]
    if f.kind != "all":
        out = [r for r in out if work_kind(r.service) == f.kind]
    if f.payment == "owing":
        out = [r for r in out if r.balance_inr > 0]
    elif f.payment != "all":
        out = [r for r in out if payment_status(r) == f.payment]
    if f.q.strip():
        out = [r for r in out if _matches(r, f.q.strip())]
    return out


def summary(db: Session, office_id: int | None) -> dict:
    reqs = rows(db, Filters(office_id=office_id))
    at_office = [r for r in reqs if r.card_status == "at_office"]
    owing = [r for r in reqs if r.balance_inr > 0]
    return {
        "at_office": len(at_office),
        "at_office_rc": sum(1 for r in at_office if work_kind(r.service) == "rc"),
        "at_office_licence": sum(1 for r in at_office if work_kind(r.service) == "licence"),
        "ready": sum(1 for r in at_office if ready_for_handover(r)),
        "hold": sum(1 for r in at_office if on_hold(r)),
        "balance_total": sum(r.balance_inr for r in owing),
        "owing_customers": len({r.customer_id for r in owing}),
    }


def ref(req: Request) -> str:
    if req.vehicle_number:
        v = req.vehicle_number
        return f"{v[:2]}{v[2:4]} {v[4:-4]} {v[-4:]}".replace("  ", " ") if len(v) > 8 else v
    if req.application_number:
        return f"App {req.application_number}"
    return "—"


def timeline(db: Session, req: Request) -> list[dict]:
    """Came in → applied → payments/corrections → card received → handed over (detail panel)."""
    events = [{"at": req.created_at, "title": "Came in", "note": f"· {SERVICE_LABELS.get(req.service)} registered"}]
    for a in (db.query(Activity).filter(Activity.request_id == req.id, Activity.action == "stage_changed")
              .order_by(Activity.id)):
        if a.after.get("card_status") == "applied" and a.before.get("card_status") != "applied":
            office = req.office.name + " RTO" if req.office else "the RTO"
            events.append({"at": a.created_at, "title": "Applied", "note": f"at {office}"})
            break
    for p in req.payments:
        title = {"payment": "Payment", "reversal": "Reversed", "adjustment": "Adjustment"}[p.kind]
        events.append({"at": p.paid_at, "title": f"{title} {inr(p.amount_inr)}", "payment": p,
                       "note": f"· {mode_label(p.mode)}" + (f" · {p.note}" if p.note else "")})
    if req.card_received_at:
        events.append({"at": req.card_received_at, "title": "Card received at our office", "note": ""})
    if req.handed_over_at:
        exc = db.query(Activity).filter_by(request_id=req.id, action="handover_exception").first()
        note = f"· with {inr(exc.after.get('balance_inr'))} due — {exc.after.get('reason')}" if exc and not exc.after.get("redacted") else ""
        events.append({"at": req.handed_over_at, "title": "Handed to customer", "note": note})
    return sorted(events, key=lambda e: e["at"])


def export_csv(reqs: list[Request]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Came in", "Customer", "Phone", "Work", "Vehicle / App no.", "Office", "Card",
                "Total (INR)", "Paid (INR)", "Balance (INR)", "Payment"])
    for r in reqs:
        w.writerow([to_local(r.created_at).strftime("%Y-%m-%d"), r.customer.name or "", r.phone or "",
                    SERVICE_LABELS.get(r.service), ref(r), r.office.name if r.office else "",
                    CARD_STATUS_LABELS.get(r.card_status), r.total_charge_inr or 0, r.paid_inr, r.balance_inr,
                    PAYMENT_STATUS_LABELS[payment_status(r)]])
    return buf.getvalue()


# ---------------------------------------------------------------- walk-in entry (doc 09 D16)

def new_entry(db: Session, *, phone: str, contact_name: str, customer_name: str, relation: str, service: str,
              office_id: int | None, vehicle_number: str | None, application_number: str | None,
              seller_name: str = "", buyer_name: str = "", buyer_phone: str = "",
              total_charge: int | None, first_payment: int | None, mode: str, docs_received: list[str] | None = None,
              note: str | None, role: str, who: str | None) -> Request:
    """Walk-in: find/create the contact by phone, the customer(s), the request, charge, first payment
    and documents already received — in one step. No required-field check (the owner knows best)."""
    from app.domain import services

    _office_role(role)
    p = normalize_phone(phone)
    if not p:
        raise StageError("Enter a valid mobile number.")
    if service not in SERVICES:
        raise StageError("Choose the work.")
    vn = None
    if vehicle_number and vehicle_number.strip():
        vn = normalize_vehicle_number(vehicle_number)
        if not vn:
            raise StageError("The vehicle number does not look right.")
    if (total_charge or first_payment) and role != "owner":
        raise PermissionDenied("Only the owner can record charges and payments.")
    if first_payment and total_charge and first_payment > total_charge:
        raise StageError("The first payment is more than the total charge.")
    contact = services.upsert_contact(db, p, (contact_name or customer_name).strip() or None)
    for_name = (customer_name or contact_name).strip() or contact.name or "Unknown"
    if service == "rc_transfer" and (seller_name.strip() or buyer_name.strip()):
        parties = [{"role": "seller", "name": seller_name.strip() or for_name},
                   {"role": "buyer", "name": buyer_name.strip() or for_name, "phone": buyer_phone or None}]
    else:
        role_name = "owner" if service in ("duplicate_rc", "hypothecation_removal", "rc_address_change") else "applicant"
        parties = [{"role": role_name, "name": for_name}]
    # Relation applies to the person the work is for, when it isn't the caller themself.
    main, resolved = services.resolve_parties(db, contact, parties, for_name)
    if relation in services.RELATIONS:
        from app.db.models import ContactCustomer
        lk = db.get(ContactCustomer, (contact.id, main.id))
        if lk:
            lk.relation = relation
    fields = {"vehicle_number": vn, "seller_name": seller_name.strip(), "buyer_name": buyer_name.strip(),
              "buyer_phone": normalize_phone(buyer_phone) if buyer_phone.strip() else "", "note": (note or "").strip()}
    req = Request(customer_id=main.id, contact_id=contact.id, service=service, stage="received",
                  stage_updated_at=utcnow(), vehicle_number=vn,
                  application_number=(application_number or "").strip().upper() or None, rto_office_id=office_id,
                  source="owner", review_status="confirmed", total_charge_inr=total_charge or None, card_status="none")
    req.fields = {"full_name": main.name, **{k: v for k, v in fields.items() if v}}
    db.add(req)
    db.flush()
    services.add_parties(db, req, resolved)
    documents.create_checklist(db, req)
    _log(db, req, "request_created", role, who, None,
         {"service": service, "source": "owner", "office_id": office_id, "total_charge_inr": total_charge})
    db.flush()
    for d in req.documents:
        if d.label in (docs_received or []):
            d.status, d.source, d.received_at = "received", "office", utcnow()
    db.commit()
    if first_payment:
        add_payment(db, req, first_payment, mode, role=role, who=who, note="At registration")
    return req
