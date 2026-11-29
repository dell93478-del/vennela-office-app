"""Audit log helper: every mutation writes one `activity` row with before/after."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Activity

# Actor as written in the log; `who` is the logged-in user's name (or None for ravi/system).
ACTORS = {"ravi", "owner", "builder", "whatsapp", "system"}


def log(db: Session, *, actor: str, action: str, entity: str, entity_id: int | None = None,
        before: dict | None = None, after: dict | None = None, who: str | None = None,
        customer_id: int | None = None, request_id: int | None = None, call_id: int | None = None,
        contact_id: int | None = None) -> Activity:
    if actor not in ACTORS:
        actor = "system"
    row = Activity(
        actor=actor, actor_name=who, action=action, entity=entity, entity_id=entity_id,
        contact_id=contact_id, customer_id=customer_id, request_id=request_id, call_id=call_id,
        before_json=_dump(before), after_json=_dump(after),
    )
    db.add(row)
    return row


def _dump(data: Any) -> str | None:
    if data is None:
        return None
    return json.dumps(data, ensure_ascii=False, default=str)


def snapshot(obj, *names: str) -> dict:
    return {n: getattr(obj, n) for n in names}
