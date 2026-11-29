"""Daily jobs: slot reminders at REMINDER_HOUR (default 18:00 IST) and scan auto-delete."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from app.config import get_settings
from app.db.base import new_session
from app.domain import documents
from app.domain.business import get_biz
from app.messaging.triggers import send_slot_reminders, tomorrow_local
from app.timeutil import local_now

log = logging.getLogger("rto.scheduler")


def run_reminders_once() -> int:
    db = new_session()
    try:
        n = send_slot_reminders(db, get_biz(db), tomorrow_local())
        log.info("Slot reminders sent: %d", n)
        return n
    finally:
        db.close()


def run_retention_once() -> int:
    db = new_session()
    try:
        n = documents.delete_expired(db)
        log.info("Expired document scans deleted: %d", n)
        return n
    finally:
        db.close()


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
