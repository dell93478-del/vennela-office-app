"""Webhooks from the voice platform (through its adapter)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.agent import require_webhook_secret
from app.db.base import get_db
from app.domain import services
from app.voice_platform import get_platform

router = APIRouter(prefix="/webhooks", tags=["webhooks"], dependencies=[Depends(require_webhook_secret)])


@router.post("/voice/call_ended")
async def call_ended(request: Request, db: Session = Depends(get_db)):
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="body must be JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    return services.record_call(db, get_platform().parse_call_ended(payload), event_id=services.event_id_for(payload))
