"""Register page: per-office cards, charges, payments, hold rule, CSV export, walk-in entries."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import Payment, Request as Req, RtoOffice
from app.domain.business import get_biz
from app.messaging import triggers
from app.domain import register
from app.domain.stages import HoldError, PermissionDenied, StageError, documents_live
from app.domain.validators import SERVICE_LABELS, SERVICES
from app.timeutil import local_today
from app.web.auth import CurrentUser, require_login
from app.web.common import back, parse_day, render, small_int

router = APIRouter(tags=["office app"])
login_required = Depends(require_login)


def _filters(office: str, kind: str, card: str, payment: str, date_from: str, date_to: str, q: str = "") -> register.Filters:
    return register.Filters(office_id=small_int(office),
                            kind=kind if kind in ("all", "rc", "licence", "other") else "all",
                            card=card if card in ("all", "none", "applied", "at_office", "handed_over", "ready", "hold") else "all",
                            payment=payment if payment in ("all", "not_paid", "part_paid", "fully_paid", "no_charge", "owing") else "all",
                            date_from=parse_day(date_from), date_to=parse_day(date_to), q=q.strip()[:100])


def _page(request: Request, db: Session, user: CurrentUser, f: register.Filters, sel: int | None,
          status_code: int = 200, error: str | None = None):
    offices = register.offices(db)
    rows = register.rows(db, f)
    selected = db.get(Req, sel) if sel else None
    base = {k: v for k, v in request.query_params.items() if k != "sel"}
    if error:
        request.session["flash"], request.session["flash_kind"] = error, "warn"
    inactive = [o for o in register.offices(db, include_inactive=True) if not o.active]
    current = db.get(RtoOffice, f.office_id) if f.office_id else None
    return render(request, "register.html", user=user, page="register", offices=offices, rows=rows,
                  inactive_offices=inactive, current_office=current,
                  sum=register.summary(db, f.office_id), f=f, sel=selected,
                  timeline=register.timeline(db, selected) if selected else [], base_qs=base,
                  qs=lambda **kw: "?" + urlencode({**base, **kw}), services=SERVICES, SERVICE_LABELS=SERVICE_LABELS,
                  modes=register.PAYMENT_MODES, today=local_today(), status_code=status_code,
                  docs_by_service={s: documents_live(db, s) for s in SERVICES}, ready=register.ready_for_handover)


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, office: str = "", kind: str = "all", card: str = "all", payment: str = "all",
                  date_from: str = "", date_to: str = "", q: str = "", sel: int | None = None,
                  user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return _page(request, db, user, _filters(office, kind, card, payment, date_from, date_to, q), sel)


@router.get("/register/export.csv")
def export(office: str = "", kind: str = "all", card: str = "all", payment: str = "all", date_from: str = "",
           date_to: str = "", q: str = "", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    f = _filters(office, kind, card, payment, date_from, date_to, q)
    office_name = db.get(RtoOffice, f.office_id).name if f.office_id else "all-offices"
    name = f"register-{office_name.lower().replace(' ', '-')}-{local_today().isoformat()}.csv"
    return Response(register.export_csv(register.rows(db, f)), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _back_to(request: Request, req_id: int) -> str:
    from app.web.common import referer_path

    path = referer_path(request, "/register")
    if not path.startswith("/register"):
        return path
    base = path.split("?", 1)
    params = dict(p.split("=", 1) for p in base[1].split("&") if "=" in p) if len(base) > 1 else {}
    params["sel"] = str(req_id)
    return base[0] + "?" + urlencode(params)


def _act(request: Request, db: Session, user: CurrentUser, request_id: int, fn, ok: str):
    req = db.get(Req, request_id)
    if req is None:
        raise HTTPException(404)
    try:
        fn(req)
    except HoldError as e:
        db.rollback()
        f = _filters(**{k: request.query_params.get(k, d) for k, d in
                        (("office", ""), ("kind", "all"), ("card", "all"), ("payment", "all"), ("date_from", ""), ("date_to", ""))})
        return _page(request, db, user, f, req.id, status_code=409, error=str(e))
    except (StageError, PermissionDenied) as e:
        db.rollback()
        return back(request, _back_to(request, req.id), str(e), "warn")
    return back(request, _back_to(request, req.id), ok)


MAX_RUPEES = 1_00_00_000  # ₹1 crore — anything bigger is a typing mistake


def _amount(text: str, allow_minus: bool = False) -> int:
    clean = text.replace(",", "").replace("₹", "").replace(" ", "").replace("−", "-").strip()
    digits = clean[1:] if allow_minus and clean.startswith("-") else clean
    if not (digits.isascii() and digits.isdigit()):
        raise StageError("Enter the amount in whole rupees" + (" (use minus for less)." if allow_minus else "."))
    value = int(clean)
    if abs(value) > MAX_RUPEES:
        raise StageError("That amount is too large. Please check it.")
    return value


@router.post("/register/{request_id}/total")
def set_total(request: Request, request_id: int, amount: str = Form(...), user: CurrentUser = login_required,
              db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.set_total(db, r, _amount(amount), role=user.role, who=user.name), "Charge saved.")


@router.post("/register/{request_id}/payment")
def add_payment(request: Request, request_id: int, amount: str = Form(...), mode: str = Form("cash"),
                note: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.add_payment(db, r, _amount(amount), mode, role=user.role, who=user.name, note=note),
                "Payment recorded.")


@router.post("/register/{request_id}/pay_full")
def pay_full(request: Request, request_id: int, mode: str = Form("cash"), user: CurrentUser = login_required,
             db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.pay_in_full(db, r, mode, role=user.role, who=user.name), "Balance paid in full.")


@router.post("/register/{request_id}/card_received")
def card_received(request: Request, request_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.card_received(db, r, role=user.role, who=user.name), "Card marked as at our office.")


@router.post("/register/{request_id}/hand_over")
def hand_over(request: Request, request_id: int, reason: str = Form(""), user: CurrentUser = login_required,
              db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.hand_over(db, r, role=user.role, who=user.name, exception_reason=reason),
                "Card handed over to the customer.")


@router.post("/register/{request_id}/adjust")
def adjust(request: Request, request_id: int, amount: str = Form(...), note: str = Form(""),
           user: CurrentUser = login_required, db: Session = Depends(get_db)):
    def run(r):
        register.adjust(db, r, _amount(amount, allow_minus=True), note=note, role=user.role, who=user.name)
    return _act(request, db, user, request_id, run, "Adjustment recorded.")


@router.post("/payments/{payment_id}/reverse")
def reverse(request: Request, payment_id: int, note: str = Form(""), user: CurrentUser = login_required,
            db: Session = Depends(get_db)):
    p = db.get(Payment, payment_id)
    if p is None:
        raise HTTPException(404)
    return _act(request, db, user, p.request_id,
                lambda r: register.reverse_payment(db, p, note=note, role=user.role, who=user.name), "Payment reversed.")


def _manual_send(request, db, user, request_id, fn, ok):
    from app.domain import activity

    def run(r):
        if not user.is_owner:
            raise PermissionDenied("Only the owner sends payment messages.")
        msg = fn(r)
        activity.log(db, actor=user.role, who=user.name, action="whatsapp_sent_manual", entity="request",
                     entity_id=r.id, request_id=r.id, customer_id=r.customer_id,
                     after={"template": msg.template, "status": msg.status})
        db.commit()
    return _act(request, db, user, request_id, run, ok)


@router.post("/register/{request_id}/send_receipt")
def send_receipt(request: Request, request_id: int, payment_id: int = Form(...), user: CurrentUser = login_required,
                 db: Session = Depends(get_db)):
    def fn(r):
        p = db.get(Payment, payment_id) if 0 < payment_id < 2**62 else None
        if p is None or p.request_id != r.id:
            raise StageError("Payment not found.")
        return triggers.send_payment_receipt(db, r, p, get_biz(db))
    return _manual_send(request, db, user, request_id, fn, "Payment receipt sent on WhatsApp.")


@router.post("/register/{request_id}/send_reminder")
def send_reminder(request: Request, request_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    def fn(r):
        if r.balance_inr <= 0:
            raise StageError("There is no balance due.")
        return triggers.send_balance_reminder(db, r, get_biz(db))
    return _manual_send(request, db, user, request_id, fn, "Balance reminder sent on WhatsApp.")


@router.post("/register/new")
async def new_entry(request: Request, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    form = await request.form()
    g = lambda k: str(form.get(k, "") or "")  # noqa: E731
    back_to = g("back_to") if g("back_to") in ("/today", "/register") else "/register"
    try:
        req = register.new_entry(
            db, phone=g("phone"), contact_name=g("contact_name"), customer_name=g("customer_name"),
            relation=g("relation") or "self", service=g("service"),
            office_id=small_int(g("office_id")),
            vehicle_number=g("vehicle_number"), application_number=g("application_number"),
            seller_name=g("seller_name"), buyer_name=g("buyer_name"), buyer_phone=g("buyer_phone"),
            total_charge=_amount(g("total_charge")) if g("total_charge").strip() else None,
            first_payment=_amount(g("first_payment")) if g("first_payment").strip() else None,
            mode=g("mode") or "cash", docs_received=[str(x) for x in form.getlist("docs_received")],
            note=g("note"), role=user.role, who=user.name)
    except (StageError, PermissionDenied) as e:
        db.rollback()
        return back(request, f"{back_to}?new=1#new-entry", str(e), "warn")
    return back(request, f"/register?sel={req.id}#detail", "New entry added.")


@router.post("/offices")
def add_office(request: Request, name: str = Form(...), code: str = Form(""), user: CurrentUser = login_required,
               db: Session = Depends(get_db)):
    try:
        o = register.add_office(db, name, code, role=user.role, who=user.name)
    except StageError as e:
        return back(request, "/register", str(e), "warn")
    return back(request, f"/register?office={o.id}", f"{o.name} added.")


@router.post("/offices/{office_id}")
def update_office(request: Request, office_id: int, name: str = Form(...), code: str = Form(""),
                  active: str = Form("on"), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    if active not in ("on", "off"):
        active = "on"
    o = db.get(RtoOffice, office_id)
    if o is None:
        raise HTTPException(404)
    register.update_office(db, o, name=name, code=code, active=active == "on", role=user.role, who=user.name)
    return back(request, "/register" if active != "on" else f"/register?office={o.id}", "Office saved.")
