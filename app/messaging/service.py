"""Send WhatsApp templates and record every message in `whatsapp_messages`.

A failed send never breaks the caller's flow. Temporary failures are retried by the scheduler
with backoff, at most 3 attempts in total (doc 09 A5); permanent ones (no phone, provider not
implemented) are not retried. Nothing ever sleeps in the request path."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.db.models import WhatsAppMessage
from app.domain.validators import normalize_phone
from app.messaging.providers import get_messaging
from app.messaging.templates import TEMPLATES
from app.timeutil import utcnow

log = logging.getLogger("rto.whatsapp")

MAX_ATTEMPTS = 3
BACKOFF = [timedelta(minutes=1), timedelta(minutes=5)]  # wait before attempt 2 and attempt 3
PERMANENT_ERRORS = (NotImplementedError, ValueError, KeyError)


def _attempt(msg: WhatsAppMessage) -> None:
    """One send attempt on an existing row; updates status/attempts/next_retry_at."""
    msg.attempts = (msg.attempts or 0) + 1
    try:
        msg.provider_message_id = get_messaging().send_template(msg.phone, msg.template, msg.language or "en", msg.params)
        msg.status, msg.error, msg.next_retry_at = "sent", None, None
    except PERMANENT_ERRORS as e:
        msg.status, msg.error, msg.next_retry_at = "failed", str(e)[:500], None
        log.warning("WhatsApp %s failed permanently: %s", msg.template, e)
    except Exception as e:  # provider down, timeout, rate limit …
        msg.status, msg.error = "failed", str(e)[:500]
        if msg.attempts < MAX_ATTEMPTS:
            msg.next_retry_at = utcnow() + BACKOFF[min(msg.attempts - 1, len(BACKOFF) - 1)]
            log.warning("WhatsApp %s failed (attempt %d), will retry: %s", msg.template, msg.attempts, e)
        else:
            msg.next_retry_at = None
            log.warning("WhatsApp %s failed after %d attempts: %s", msg.template, msg.attempts, e)


def send_template(db: Session, *, to: str | None, template: str, params: list, language: str = "en",
                  request_id: int | None = None, call_id: int | None = None) -> WhatsAppMessage:
    tpl = TEMPLATES[template]
    params = [str(p) if p not in (None, "") else "-" for p in params]
    if len(params) != len(tpl.params):
        raise ValueError(f"{template} needs {len(tpl.params)} params, got {len(params)}")
    phone = normalize_phone(to) if to else None
    msg = WhatsAppMessage(direction="out", phone=phone or to, template=template, language=language,
                          params_json=json.dumps(params, ensure_ascii=False), body=tpl.render(params),
                          status="queued", attempts=0, related_request_id=request_id, related_call_id=call_id)
    db.add(msg)
    db.flush()
    if not phone:
        msg.status = "failed"
        msg.error = "Owner phone not set (Settings)" if tpl.to == "owner" else "No valid phone number"
    else:
        _attempt(msg)
    db.flush()
    return msg


def retry_due(db: Session, now: datetime | None = None) -> int:
    """Retry failed messages whose backoff has passed. Returns how many were retried."""
    now = now or utcnow()
    due = (db.query(WhatsAppMessage)
           .filter(WhatsAppMessage.status == "failed", WhatsAppMessage.next_retry_at.isnot(None),
                   WhatsAppMessage.next_retry_at <= now, WhatsAppMessage.attempts < MAX_ATTEMPTS).all())
    for msg in due:
        _attempt(msg)
    db.commit()
    return len(due)


def resend(db: Session, msg: WhatsAppMessage) -> WhatsAppMessage:
    """Owner pressed Resend: a new message row (the old one stays as history)."""
    return send_template(db, to=msg.phone, template=msg.template, params=msg.params, language=msg.language or "en",
                         request_id=msg.related_request_id, call_id=msg.related_call_id)
