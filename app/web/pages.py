"""Login, Today, Calls, Settings, recordings."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.base import get_db
from app.db.models import Activity, Call, Customer, Handoff, Request as Req
from app.domain import activity, services
from app.domain.business import get_biz, save_biz
from app.domain.documents import progress
from app.domain import register as register_mod
from app.domain.validators import LANGUAGES, SERVICE_LABELS, SERVICES, normalize_phone
from app.timeutil import local_now, local_to_utc, local_today, utcnow
from app.web.auth import CurrentUser, require_login, too_many_failures, verify_login
from app.web.common import back, referer_path, render, small_int

router = APIRouter(tags=["office app"])
login_required = Depends(require_login)


def _day_start_utc(days_from_today: int = 0) -> datetime:
    return local_to_utc(datetime.combine(local_today() + timedelta(days=days_from_today), datetime.min.time()))


# ---------------------------------------------------------------- login

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html", nav_status={}, demo=get_settings().demo_login)


@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "?"
    if too_many_failures(ip):
        return back(request, "/login", "Too many attempts. Try again in 15 minutes.", "warn")
    u = verify_login(db, email, password.strip(), ip)  # copied passwords often carry a space
    if u is None:
        return back(request, "/login", "Wrong email or password.", "warn")
    request.session.clear()
    request.session["uid"] = u.id
    return back(request, "/today")


@router.post("/login/demo")
def demo_login(request: Request, role: str = Form(...), db: Session = Depends(get_db)):
    """One-click login for local testing. Only works when DEMO_LOGIN=true in .env."""
    from app.db.models import User

    host = request.client.host if request.client else ""
    if not get_settings().demo_login or host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(404)
    u = db.query(User).filter_by(role=role if role in ("owner", "builder") else "owner").order_by(User.id).first()
    if u is None:
        return back(request, "/login", "No demo user yet — run scripts\\seed_demo.py first.", "warn")
    request.session.clear()
    request.session["uid"] = u.id
    return back(request, "/today")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return back(request, "/login")


@router.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/today")


# ---------------------------------------------------------------- today

@router.get("/today", response_class=HTMLResponse)
def today(request: Request, q: str = "", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    if q.strip():
        from urllib.parse import urlencode

        return RedirectResponse("/customers?" + urlencode({"q": q.strip()}), status_code=303)
    start, tomorrow, after = _day_start_utc(0), _day_start_utc(1), _day_start_utc(2)
    calls_today = db.query(Call).filter(Call.created_at >= start).all()
    prio = case((Handoff.priority == "urgent", 0), (Handoff.priority == "normal", 1), else_=2)
    handoffs = db.query(Handoff).filter_by(status="open").order_by(prio, Handoff.created_at.asc()).all()
    review = (db.query(Req).filter(Req.review_status == "pending_review").order_by(Req.created_at.desc()).all())
    new_reqs = (db.query(Req).filter(Req.stage == "received", Req.review_status == "confirmed",
                                     Req.created_at >= utcnow() - timedelta(days=14))
                .order_by(Req.created_at.desc()).all())
    waiting_docs = sum(1 for r in review + new_reqs if progress(r)[1] and progress(r)[0] < progress(r)[1])
    slots = (db.query(Req).filter(Req.stage == "slot_booked", Req.slot_datetime >= start, Req.slot_datetime < after)
             .order_by(Req.slot_datetime).all())
    hour = local_now().hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    return render(request, "today.html", user=user, page="today", calls_today=calls_today, handoffs=handoffs,
                  urgent_count=sum(1 for h in handoffs if h.urgent), new_reqs=new_reqs, review=review,
                  waiting_docs=waiting_docs, offices=register_mod.offices(db), services=SERVICES, SERVICE_LABELS=SERVICE_LABELS,
                  modes=register_mod.PAYMENT_MODES, docs_by_service=_docs_by_service(db),
                  slots=slots, slots_today=sum(1 for s in slots if s.slot_datetime < tomorrow),
                  slots_tomorrow=sum(1 for s in slots if s.slot_datetime >= tomorrow), tomorrow_start=tomorrow,
                  greeting=greeting, biz=get_biz(db), now=local_now())


def _docs_by_service(db: Session) -> dict:
    from app.domain.stages import documents_live

    return {s: documents_live(db, s) for s in SERVICES}


@router.post("/handoffs/new")
def handoff_new(request: Request, phone: str = Form(""), name: str = Form(""), note: str = Form(""),
                priority: str = Form("normal"), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    from app.domain.stages import StageError

    try:
        services.create_callback(db, phone=phone, name=name, note=note, priority=priority, actor=user.role, who=user.name)
    except StageError as e:
        db.rollback()
        return back(request, "/today", str(e), "warn")
    return back(request, "/today", "Callback added.")


@router.post("/handoffs/{handoff_id}/priority")
def handoff_priority(request: Request, handoff_id: int, priority: str = Form(...), user: CurrentUser = login_required,
                     db: Session = Depends(get_db)):
    services.set_handoff_priority(db, handoff_id, priority, actor=user.role, who=user.name)
    return back(request, referer_path(request), "Priority changed.")


@router.post("/handoffs/{handoff_id}/done")
def handoff_done(request: Request, handoff_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    services.resolve_handoff(db, handoff_id, actor=user.role, who=user.name)
    return back(request, referer_path(request), "Marked as called.")


# ---------------------------------------------------------------- calls

@router.get("/calls", response_class=HTMLResponse)
def calls(request: Request, sel: int | None = None, outcome: str = "", language: str = "", callback: str = "",
          day: str = "", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    q = db.query(Call)
    if outcome:
        q = q.filter(Call.outcome == outcome)
    if language:
        q = q.filter(Call.language == language)
    if callback == "1":
        open_calls = [h.call_id for h in db.query(Handoff).filter_by(status="open") if h.call_id]
        q = q.filter(Call.id.in_(open_calls or [-1]))
    if day:
        try:
            d = datetime.fromisoformat(day)
            start = local_to_utc(datetime.combine(d.date(), datetime.min.time()))
            q = q.filter(Call.created_at >= start, Call.created_at < start + timedelta(days=1))
        except ValueError:
            pass
    rows = q.order_by(Call.id.desc()).limit(200).all()
    selected = db.get(Call, sel) if sel else (rows[0] if rows else None)
    open_handoff_calls = {h.call_id for h in db.query(Handoff).filter_by(status="open") if h.call_id}
    actions, linked = [], []
    if selected:
        actions = (db.query(Activity).filter(Activity.call_id == selected.id, Activity.actor == "ravi",
                                             Activity.action != "call_recorded").order_by(Activity.id).all())
        linked = db.query(Req).filter(Req.source_call_id == selected.id).all()
    outcomes = [o for (o,) in db.query(Call.outcome).distinct() if o]
    return render(request, "calls.html", user=user, page="calls", calls=rows, sel=selected, actions=actions,
                  linked=linked, outcomes=outcomes, languages=LANGUAGES, f_outcome=outcome, f_language=language,
                  f_callback=callback, f_day=day, open_handoff_calls=open_handoff_calls,
                  detail_first=bool(sel))


@router.get("/recordings/{call_id}")
def recording(call_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    from fastapi.responses import FileResponse

    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(404)
    if call.recording_path:
        root = Path(get_settings().storage_dir).resolve()
        p = (root / call.recording_path).resolve()
        if p.is_file() and root in p.parents:
            return FileResponse(p)
    if call.recording_url and call.recording_url.startswith("https://"):
        return RedirectResponse(call.recording_url)
    raise HTTPException(404)


# ---------------------------------------------------------------- settings

@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    return render(request, "settings.html", user=user, page="settings", biz=get_biz(db), languages=LANGUAGES, now=local_now())


@router.post("/settings")
def settings_save(request: Request, business_name: str = Form(...), owner_name: str = Form(...),
                  owner_phone: str = Form(""), area: str = Form(""), city: str = Form(""),
                  working_hours: str = Form("10:00-19:00"), default_language: str = Form("te"),
                  card_ready_auto: str = Form("off"), document_retention_days: str = Form("180"),
                  recording_retention_days: str = Form("180"), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    phone = normalize_phone(owner_phone) if owner_phone.strip() else ""
    if owner_phone.strip() and not phone:
        return back(request, "/settings", "Owner phone is not a valid mobile number.", "warn")
    values = dict(business_name=business_name.strip(), owner_name=owner_name.strip(), owner_phone=phone,
                  area=area.strip(), city=city.strip(), working_hours=working_hours.strip(),
                  default_language=default_language if default_language in LANGUAGES else "te",
                  card_ready_auto="on" if card_ready_auto == "on" else "off",
                  document_retention_days=document_retention_days.strip(), recording_retention_days=recording_retention_days.strip())
    for k in ("document_retention_days", "recording_retention_days"):
        if small_int(values[k]) is None or not 30 <= int(values[k]) <= 3650:
            return back(request, "/settings", "Keep periods must be between 30 and 3650 days.", "warn")
    changed = save_biz(db, values)
    if changed:
        activity.log(db, actor=user.role, who=user.name, action="settings_changed", entity="settings",
                     before={k: v[0] for k, v in changed.items()}, after={k: v[1] for k, v in changed.items()})
    db.commit()
    return back(request, "/settings", "Settings saved.")


__all__ = ["router", "Customer", "func", "or_"]
