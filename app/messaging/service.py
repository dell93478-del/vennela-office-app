"""Send WhatsApp templates and record every message in `whatsapp_messages`.

A failed send never breaks the caller's flow: the row is marked `failed` and shows in the app."""
from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from app.db.models import WhatsAppMessage
from app.domain.validators import normalize_phone
from app.messaging.providers import get_messaging
from app.messaging.templates import TEMPLATES

log = logging.getLogger("rto.whatsapp")


def send_template(db: Session, *, to: str | None, template: str, params: list, language: str = "en",
                  request_id: int | None = None, call_id: int | None = None) -> WhatsAppMessage:
    tpl = TEMPLATES[template]
    params = [str(p) if p not in (None, "") else "-" for p in params]
    if len(params) != len(tpl.params):
        raise ValueError(f"{template} needs {len(tpl.params)} params, got {len(params)}")
    phone = normalize_phone(to) if to else None
    msg = WhatsAppMessage(direction="out", phone=phone or to, template=template, language=language,
                          params_json=json.dumps(params, ensure_ascii=False), body=tpl.render(params),
                          status="queued", related_request_id=request_id, related_call_id=call_id)
    db.add(msg)
    db.flush()
    if not phone:
        msg.status = "failed"
        msg.error = ("Owner phone not set (Settings)" if tpl.to == "owner" else "No valid phone number")
    else:
        try:
            msg.provider_message_id = get_messaging().send_template(phone, template, language, params)
            msg.status = "sent"
        except Exception as e:  # provider down, not configured, ...
            msg.status, msg.error = "failed", str(e)[:500]
            log.warning("WhatsApp %s failed: %s", template, e)
    db.flush()
    return msg


def resend(db: Session, msg: WhatsAppMessage) -> WhatsAppMessage:
    return send_template(db, to=msg.phone, template=msg.template, params=msg.params, language=msg.language or "en",
                         request_id=msg.related_request_id, call_id=msg.related_call_id)
