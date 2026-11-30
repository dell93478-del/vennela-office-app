"""Business settings: .env defaults, overridden by what the owner saves on the Settings page."""
from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, time

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import AppSetting


@dataclass
class Biz:
    business_name: str
    business_tagline: str
    owner_name: str
    owner_phone: str
    area: str
    city: str
    working_hours: str
    default_language: str
    card_ready_auto: str  # "on" | "off": send card_ready WhatsApp when a card reaches the office
    document_retention_days: str
    recording_retention_days: str


SETTING_KEYS = [f.name for f in fields(Biz)]


def get_biz(db: Session) -> Biz:
    s = get_settings()
    values = {k: str(getattr(s, k, "")) for k in SETTING_KEYS}
    values["card_ready_auto"] = "on"
    for row in db.query(AppSetting).filter(AppSetting.key.in_(SETTING_KEYS)).all():
        values[row.key] = row.value
    if not values["owner_name"].strip():
        values["owner_name"] = "Owner"  # placeholder until set in Settings (Today shows a reminder)
    return Biz(**values)


def save_biz(db: Session, values: dict) -> dict:
    """Save settings; returns {key: (old, new)} for what changed."""
    old = get_biz(db)
    changed = {}
    for k in SETTING_KEYS:
        if k in values and str(values[k]) != getattr(old, k):
            changed[k] = (getattr(old, k), str(values[k]))
            row = db.get(AppSetting, k)
            if row is None:
                db.add(AppSetting(key=k, value=str(values[k])))
            else:
                row.value = str(values[k])
    return changed


def retention_days(db: Session, kind: str) -> int:
    """kind: 'document' | 'recording'. Owner can change these in Settings (doc 09 E)."""
    raw = getattr(get_biz(db), f"{kind}_retention_days", "") or ""
    return int(raw) if str(raw).isascii() and str(raw).isdigit() and 0 < int(raw) < 100000 else 180


def parse_working_hours(text: str) -> tuple[time, time]:
    try:
        start_s, end_s = text.replace(" ", "").split("-")
        return time.fromisoformat(start_s), time.fromisoformat(end_s)
    except ValueError:
        return time(10, 0), time(19, 0)


def callback_when(biz: Biz, now_local: datetime) -> str:
    """When the owner will call back, in words: 'today', 'this morning' or 'tomorrow morning'."""
    start, end = parse_working_hours(biz.working_hours)
    t = now_local.time()
    if t < start:
        return "this morning"
    # Promise "today" only if at least an hour of working time is left.
    if t.hour * 60 + t.minute < end.hour * 60 + end.minute - 60:
        return "today"
    return "tomorrow morning"
