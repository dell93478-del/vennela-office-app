"""Register page: per-office cards, charges, payments, hold rule, CSV export, walk-in entries."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import Request as Req
from app.db.models import RtoOffice
from app.domain import register
from app.domain.stages import HoldError, PermissionDenied, StageError
from app.domain.validators import SERVICE_LABELS, SERVICES
from app.timeutil import local_today
from app.web.auth import CurrentUser, require_login
from app.web.common import back, parse_day, render

router = APIRouter(tags=["office app"])
login_required = Depends(require_login)


def _filters(office: str, kind: str, card: str, payment: str, date_from: str, date_to: str) -> register.Filters:
    return register.Filters(office_id=int(office) if office.isdigit() else None,
                            kind=kind if kind in ("all", "rc", "licence", "other") else "all",
                            card=card if card in ("all", "none", "applied", "at_office", "handed_over") else "all",
                            payment=payment if payment in ("all", "not_paid", "part_paid", "fully_paid", "no_charge") else "all",
                            date_from=parse_day(date_from), date_to=parse_day(date_to))


def _page(request: Request, db: Session, user: CurrentUser, f: register.Filters, sel: int | None,
          status_code: int = 200, error: str | None = None):
    offices = register.offices(db)
    rows = register.rows(db, f)
    selected = db.get(Req, sel) if sel else None
    base = {k: v for k, v in request.query_params.items() if k != "sel"}
    if error:
        request.session["flash"], request.session["flash_kind"] = error, "warn"
    return render(request, "register.html", user=user, page="register", offices=offices, rows=rows,
                  sum=register.summary(db, f.office_id), f=f, sel=selected,
                  timeline=register.timeline(db, selected) if selected else [], base_qs=base,
                  qs=lambda **kw: "?" + urlencode({**base, **kw}), services=SERVICES, SERVICE_LABELS=SERVICE_LABELS,
                  modes=register.PAYMENT_MODES, today=local_today(), status_code=status_code)


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, office: str = "", kind: str = "all", card: str = "all", payment: str = "all",
                  date_from: str = "", date_to: str = "", sel: int | None = None,
                  user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return _page(request, db, user, _filters(office, kind, card, payment, date_from, date_to), sel)


@router.get("/register/export.csv")
def export(office: str = "", kind: str = "all", card: str = "all", payment: str = "all", date_from: str = "",
           date_to: str = "", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    f = _filters(office, kind, card, payment, date_from, date_to)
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


def _amount(text: str) -> int:
    clean = text.replace(",", "").replace("₹", "").strip()
    if not clean.isdigit():
        raise StageError("Enter the amount in whole rupees.")
    return int(clean)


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
def hand_over(request: Request, request_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return _act(request, db, user, request_id,
                lambda r: register.hand_over(db, r, role=user.role, who=user.name), "Card handed over to the customer.")


@router.post("/register/new")
def new_entry(request: Request, name: str = Form(""), phone: str = Form(...), service: str = Form(...),
              office_id: str = Form(""), vehicle_number: str = Form(""), application_number: str = Form(""),
              total_charge: str = Form(""), first_payment: str = Form(""), mode: str = Form("cash"),
              note: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    try:
        req = register.new_entry(
            db, name=name, phone=phone, service=service, office_id=int(office_id) if office_id.isdigit() else None,
            vehicle_number=vehicle_number, application_number=application_number,
            total_charge=_amount(total_charge) if total_charge.strip() else None,
            first_payment=_amount(first_payment) if first_payment.strip() else None,
            mode=mode, note=note, role=user.role, who=user.name)
    except (StageError, PermissionDenied) as e:
        db.rollback()
        return back(request, "/register?new=1", str(e), "warn")
    return back(request, f"/register?sel={req.id}", "New entry added.")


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
    o = db.get(RtoOffice, office_id)
    if o is None:
        raise HTTPException(404)
    register.update_office(db, o, name=name, code=code, active=active == "on", role=user.role, who=user.name)
    return back(request, "/register" if active != "on" else f"/register?office={o.id}", "Office saved.")
