"""Shared helpers for the office app pages: templates, filters, flash messages."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.domain import documents as docs_mod
from app.domain import register
from app.domain.stages import CARD_STATUS_LABELS, stage_label
from app.domain.validators import SERVICE_LABELS, mask_phone
from app.timeutil import fmt_date, fmt_datetime, fmt_time, local_today, to_local

WEB_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
LANGUAGE_NAMES = {"te": "Telugu", "hi": "Hindi", "en": "English"}


def static_version() -> str:
    return str(int((WEB_DIR / "static" / "app.css").stat().st_mtime))


def humanize(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(humanize(v) for v in value)
    return str(value).replace("_", " ")


def short_when(dt: datetime | None) -> str:
    """'Today 9:12 AM', 'Yesterday 6:02 PM', '27 Nov', 'Mar 2026'."""
    if dt is None:
        return ""
    local = to_local(dt)
    today = local_today()
    if local.date() == today:
        return f"Today {fmt_time(dt)}"
    if local.date() == today - timedelta(days=1):
        return f"Yesterday {fmt_time(dt)}"
    if local.year == today.year:
        return f"{local.day} {local.strftime('%b')}"
    return local.strftime("%b %Y")


def day_month(dt) -> str:
    if dt is None:
        return ""
    if isinstance(dt, datetime):
        dt = to_local(dt)
    return f"{dt.day} {dt.strftime('%b')}"


def duration(seconds: int | None) -> str:
    if not seconds:
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


def pretty_ref(req) -> str:
    return register.ref(req)


templates.env.globals.update(
    static_version=static_version, fmt_date=fmt_date, fmt_time=fmt_time, fmt_datetime=fmt_datetime,
    short_when=short_when, day_month=day_month, duration=duration, humanize=humanize, inr=register.inr,
    mask=mask_phone, SERVICE_LABELS=SERVICE_LABELS, LANGUAGE_NAMES=LANGUAGE_NAMES, stage_label=stage_label,
    CARD_STATUS_LABELS=CARD_STATUS_LABELS, PAYMENT_STATUS_LABELS=register.PAYMENT_STATUS_LABELS,
    payment_status=register.payment_status, on_hold=register.on_hold, ref=pretty_ref,
    DOC_STATUS_LABELS=docs_mod.STATUS_LABELS, doc_progress=docs_mod.progress,
)


def render(request: Request, template_name: str, *, user=None, status_code: int = 200, **ctx) -> HTMLResponse:
    from app.db.base import new_session
    from app.domain import brain

    ctx["flash"] = request.session.pop("flash", None)
    ctx["flash_kind"] = request.session.pop("flash_kind", "info")
    ctx["user"] = user
    if "nav_status" not in ctx:
        db = new_session()
        try:
            v = brain.latest_version(db)
            ctx["nav_status"] = {"version": v.version if v else None, "when": short_when(v.created_at) if v else None,
                                 "unpublished": brain.has_unpublished_changes(db)}
        finally:
            db.close()
    return templates.TemplateResponse(request, template_name, ctx, status_code=status_code)


def back(request: Request, url: str, flash: str | None = None, kind: str = "info") -> RedirectResponse:
    if flash:
        request.session["flash"] = flash
        request.session["flash_kind"] = kind
    return RedirectResponse(url, status_code=303)


def referer_path(request: Request, default: str = "/today") -> str:
    """Same-site path (+query) from the Referer header — never an external URL."""
    u = urlparse(request.headers.get("referer") or "")
    path = u.path + (f"?{u.query}" if u.query else "")
    return path if u.path.startswith("/") and not u.path.startswith("//") and u.path not in ("/login",) else default


def small_int(value: str | None, limit: int = 1_000_000_000) -> int | None:
    """Plain 0-9 digits only (not ², ٣ or 20-digit numbers) -> int, else None."""
    v = (value or "").strip()
    if v.isascii() and v.isdigit() and len(v) <= 10 and int(v) < limit:
        return int(v)
    return None


def parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None
