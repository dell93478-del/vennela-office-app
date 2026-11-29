"""Background jobs.

- every 2 minutes: retry WhatsApp messages whose backoff has passed (max 3 attempts, doc 09 A5)
- daily at REMINDER_HOUR (default 18:00 IST): slot reminders for tomorrow, scan auto-delete,
  recording clean-up (retention set in Settings, doc 09 E)"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from app.config import get_settings
from app.db.base import new_session
from app.domain import documents
from app.domain.business import get_biz
from app.messaging.service import retry_due
from app.messaging.triggers import send_slot_reminders, tomorrow_local
from app.timeutil import local_now

log = logging.getLogger("rto.scheduler")
RETRY_EVERY_S = 120


def _with_db(fn):
    db = new_session()
    try:
        return fn(db)
    finally:
        db.close()


def run_reminders_once() -> int:
    n = _with_db(lambda db: send_slot_reminders(db, get_biz(db), tomorrow_local()))
    log.info("Slot reminders sent: %d", n)
    return n


def run_retention_once() -> tuple[int, int]:
    scans = _with_db(documents.delete_expired)
    recs = _with_db(documents.delete_old_recordings)
    log.info("Retention: %d scans and %d recordings deleted", scans, recs)
    return scans, recs


def run_retries_once() -> int:
    return _with_db(retry_due)


def seconds_until_next_run(now: datetime, hour: int) -> float:
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def daily_loop() -> None:
    hour = get_settings().reminder_hour
    while True:
        await asyncio.sleep(seconds_until_next_run(local_now(), hour))
        for job in (run_reminders_once, run_retention_once):
            try:
                await asyncio.to_thread(job)
            except Exception:
                log.exception("Daily job %s failed", job.__name__)
        await asyncio.sleep(60)


async def retry_loop() -> None:
    while True:
        await asyncio.sleep(RETRY_EVERY_S)
        try:
            n = await asyncio.to_thread(run_retries_once)
            if n:
                log.info("WhatsApp retries attempted: %d", n)
        except Exception:
            log.exception("WhatsApp retry job failed")
