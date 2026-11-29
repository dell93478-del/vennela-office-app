"""Register: replaces the paper notebooks (doc 07 §5) — offices, cards, charges, payments.

Money and the hold rule are enforced here, not only in the UI:
- only the owner records charges and payments (builder: view only);
- a card at the office with a balance due cannot be handed over (HoldError → HTTP 409)."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from app.db.models import Activity, Customer, Payment, Request, RtoOffice
from app.domain import activity, documents
from app.domain.stages import (
    CARD_STATUS_LABELS, HoldError, PermissionDenied, StageError, has_card, work_kind,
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
    return ("-" if n < 0 else "") + "₹" + s


def payment_status(req: Request) -> str:
    if not req.total_charge_inr:
        return "no_charge" if not req.paid_inr else "fully_paid"
    if req.paid_inr <= 0:
        return "not_paid"
    return "fully_paid" if req.paid_inr >= req.total_charge_inr else "part_paid"


def on_hold(req: Request) -> bool:
    return req.card_status == "at_office" and req.balance_inr > 0


def _require_owner(role: str, what: str) -> None:
    if role != "owner":
        raise PermissionDenied(f"Only the owner can {what}.")


def _office_role(role: str) -> None:
    if role not in ("owner", "builder"):
        raise PermissionDenied("Only the office can do this.")


def _log(db, req: Request, action: str, role: str, who: str | None, before=None, after=None):
    activity.log(db, actor=role, who=who, action=action, entity="request", entity_id=req.id,
                 request_id=req.id, customer_id=req.customer_id, before=before, after=after)


# ---------------------------------------------------------------- money

def set_total(db: Session, req: Request, amount: int, *, role: str, who: str | None) -> None:
    _require_owner(role, "set charges")
    if amount < 0:
        raise StageError("The charge cannot be negative.")
    before = req.total_charge_inr
    req.total_charge_inr = amount
    _log(db, req, "total_charge_set", role, who, {"total_charge_inr": before}, {"total_charge_inr": amount})
    db.commit()


def add_payment(db: Session, req: Request, amount: int, mode: str, *, role: str, who: str | None,
                note: str | None = None, paid_at: datetime | None = None) -> Payment:
    _require_owner(role, "record payments")
    if amount <= 0:
        raise StageError("Enter an amount above zero.")
    if mode not in PAYMENT_MODES:
        raise StageError("Choose cash, UPI, bank or other.")
    if req.total_charge_inr and amount > req.balance_inr:
        raise StageError(f"That is more than the balance ({inr(req.balance_inr)}).")
    before = {"paid_inr": req.paid_inr, "balance_inr": req.balance_inr}
    p = Payment(request_id=req.id, amount_inr=amount, mode=mode, note=(note or "").strip() or None,
                paid_at=paid_at or utcnow(), recorded_by=who)
    db.add(p)
    db.flush()
    db.refresh(req)
    activity.log(db, actor=role, who=who, action="payment_added", entity="payment", entity_id=p.id,
                 request_id=req.id, customer_id=req.customer_id, before=before,
                 after={"amount_inr": amount, "mode": mode, "paid_inr": req.paid_inr, "balance_inr": req.balance_inr})
    db.commit()
    return p


def pay_in_full(db: Session, req: Request, mode: str, *, role: str, who: str | None) -> Payment:
    if not req.total_charge_inr or req.balance_inr <= 0:
        raise StageError("There is no balance to collect.")
    return add_payment(db, req, req.balance_inr, mode, role=role, who=who, note="Balance paid in full")


# ---------------------------------------------------------------- cards

def card_received(db: Session, req: Request, *, role: str, who: str | None) -> list:
    """Card reached our office. Returns WhatsApp messages queued (card_ready) if enabled."""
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
    return []


def hand_over(db: Session, req: Request, *, role: str, who: str | None) -> None:
    _office_role(role)
    if req.card_status != "at_office":
        raise StageError("Mark the card as received at the office first.")
    if req.balance_inr > 0:
        raise HoldError(f"Keep the card — {inr(req.balance_inr)} balance must be collected before handing over.")
    before = {"card_status": req.card_status, "stage": req.stage}
    req.card_status, req.handed_over_at = "handed_over", utcnow()
    if req.stage != "delivered":
        req.stage, req.stage_updated_at = "delivered", utcnow()
    documents.maybe_mark_done(req)
    _log(db, req, "card_handed_over", role, who, before, {"card_status": "handed_over", "stage": req.stage})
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
    card: str = "all"         # all | none | applied | at_office | handed_over
    payment: str = "all"      # all | not_paid | part_paid | fully_paid | no_charge
    date_from: date | None = None
    date_to: date | None = None


def rows(db: Session, f: Filters) -> list[Request]:
    q = db.query(Request).filter(Request.stage != "cancelled")
    if f.office_id:
        q = q.filter(Request.rto_office_id == f.office_id)
    if f.card != "all":
        q = q.filter(Request.card_status == f.card)
    if f.date_from:
        q = q.filter(Request.created_at >= local_to_utc(datetime.combine(f.date_from, datetime.min.time())))
    if f.date_to:
        q = q.filter(Request.created_at < local_to_utc(datetime.combine(f.date_to + timedelta(days=1), datetime.min.time())))
    out = q.order_by(Request.created_at.desc()).all()
    if f.kind != "all":
        out = [r for r in out if work_kind(r.service) == f.kind]
    if f.payment != "all":
        out = [r for r in out if payment_status(r) == f.payment]
    return out


def summary(db: Session, office_id: int | None) -> dict:
    reqs = rows(db, Filters(office_id=office_id))
    at_office = [r for r in reqs if r.card_status == "at_office"]
    owing = [r for r in reqs if r.balance_inr > 0]
    return {
        "at_office": len(at_office),
        "at_office_rc": sum(1 for r in at_office if work_kind(r.service) == "rc"),
        "at_office_licence": sum(1 for r in at_office if work_kind(r.service) == "licence"),
        "ready": sum(1 for r in at_office if r.balance_inr == 0),
        "hold": sum(1 for r in at_office if r.balance_inr > 0),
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
    """Came in → applied → payments → card received → handed over (detail panel)."""
    events = [{"at": req.created_at, "title": "Came in", "note": f"· {SERVICE_LABELS.get(req.service)} registered"}]
    applied = (db.query(Activity).filter(Activity.request_id == req.id, Activity.action == "stage_changed")
               .order_by(Activity.id).all())
    for a in applied:
        if a.after.get("card_status") == "applied" or a.after.get("stage") == "slot_booked":
            office = req.office.name + " RTO" if req.office else "the RTO"
            events.append({"at": a.created_at, "title": "Applied", "note": f"at {office}"})
            break
    for p in req.payments:
        events.append({"at": p.paid_at, "title": f"Payment {inr(p.amount_inr)}", "note": f"· {p.mode.upper() if p.mode == 'upi' else p.mode.capitalize()}" + (f" · {p.note}" if p.note else "")})
    if req.card_received_at:
        events.append({"at": req.card_received_at, "title": "Card received at our office", "note": ""})
    if req.handed_over_at:
        events.append({"at": req.handed_over_at, "title": "Handed to customer", "note": ""})
    return sorted(events, key=lambda e: e["at"])


def export_csv(reqs: list[Request]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Came in", "Customer", "Phone", "Work", "Vehicle / App no.", "Office", "Card",
                "Total (INR)", "Paid (INR)", "Balance (INR)", "Payment"])
    for r in reqs:
        w.writerow([to_local(r.created_at).strftime("%Y-%m-%d"), r.customer.name or "", r.customer.phone,
                    SERVICE_LABELS.get(r.service), ref(r), r.office.name if r.office else "",
                    CARD_STATUS_LABELS.get(r.card_status), r.total_charge_inr or 0, r.paid_inr, r.balance_inr,
                    PAYMENT_STATUS_LABELS[payment_status(r)]])
    return buf.getvalue()


# ---------------------------------------------------------------- walk-in entry

def new_entry(db: Session, *, name: str, phone: str, service: str, office_id: int | None, vehicle_number: str | None,
              application_number: str | None, total_charge: int | None, first_payment: int | None, mode: str,
              note: str | None, role: str, who: str | None) -> Request:
    """Walk-in customer: creates customer + request without a call (no required-field check)."""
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
    customer = services.upsert_customer(db, p, name.strip() or None, None)
    req = Request(customer_id=customer.id, service=service, stage="received", stage_updated_at=utcnow(),
                  vehicle_number=vn, application_number=(application_number or "").strip().upper() or None,
                  rto_office_id=office_id, source="owner", total_charge_inr=total_charge or None,
                  card_status="none")
    req.fields = {k: v for k, v in {"full_name": name.strip(), "vehicle_number": vn, "note": (note or "").strip()}.items() if v}
    db.add(req)
    db.flush()
    documents.create_checklist(db, req)
    _log(db, req, "request_created", role, who, None,
         {"service": service, "source": "owner", "office_id": office_id, "total_charge_inr": total_charge})
    db.commit()
    if first_payment:
        add_payment(db, req, first_payment, mode, role=role, who=who, note="At registration")
    return req


__all__ = ["inr", "payment_status", "on_hold", "Filters", "rows", "summary", "timeline", "export_csv",
           "add_payment", "pay_in_full", "set_total", "card_received", "hand_over", "new_entry",
           "offices", "add_office", "update_office", "ref", "Customer"]
