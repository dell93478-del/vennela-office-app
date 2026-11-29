"""Tool API Ravi calls during a call (doc 04), through the voice-platform adapter.

All endpoints need the shared secret in `X-Tool-Secret` (alias `X-Agent-Secret`, or
`Authorization: Bearer …`). Responses are short and speakable (`say_hint`) and never contain
money fields. create_request with missing fields answers 400 with `missing_fields`."""
from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.base import get_db
from app.domain import services
from app.voice_platform import get_platform


def check_secret(provided: str | None) -> bool:
    expected = get_settings().voice_tool_secret
    return bool(expected) and provided is not None and hmac.compare_digest(provided.encode(), expected.encode())


def _header_token(x_tool_secret, x_agent_secret, authorization) -> str | None:
    if x_tool_secret is not None:
        return x_tool_secret
    if x_agent_secret is not None:
        return x_agent_secret
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def require_tool_secret(x_tool_secret: str | None = Header(default=None),
                        x_agent_secret: str | None = Header(default=None),
                        authorization: str | None = Header(default=None)) -> None:
    if not check_secret(_header_token(x_tool_secret, x_agent_secret, authorization)):
        raise HTTPException(status_code=401, detail="invalid or missing tool secret")


def require_webhook_secret(x_tool_secret: str | None = Header(default=None),
                           x_agent_secret: str | None = Header(default=None),
                           authorization: str | None = Header(default=None),
                           secret: str | None = Query(default=None, include_in_schema=False)) -> None:
    """Also accepts ?secret= for platforms whose webhooks can't send headers (masked in access logs)."""
    token = _header_token(x_tool_secret, x_agent_secret, authorization)
    if not check_secret(token if token is not None else secret):
        raise HTTPException(status_code=401, detail="invalid or missing tool secret")


router = APIRouter(prefix="/api/agent", tags=["agent"], dependencies=[Depends(require_tool_secret)])


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


def _json_obj(v: Any) -> Any:
    import json

    if isinstance(v, str):
        v = v.strip()
        return json.loads(v) if v else {}
    return v


class FindIn(_In):
    phone: str | None = None
    vehicle_number: str | None = None
    application_number: str | None = None
    name: str | None = None
    call_id: str | None = None


class StatusIn(_In):
    request_id: int
    call_id: str | None = None


class CreateIn(_In):
    service: str
    fields: dict[str, Any] = {}
    customer_name: str | None = None
    phone: str
    language: str | None = None
    call_id: str | None = None

    @field_validator("fields", mode="before")
    @classmethod
    def _parse_fields(cls, v):
        return _json_obj(v)


class UpdateFieldsIn(_In):
    request_id: int
    fields: dict[str, Any]

    @field_validator("fields", mode="before")
    @classmethod
    def _parse_fields(cls, v):
        return _json_obj(v)


class HandoffIn(_In):
    phone: str | None = None
    reason: str
    urgent: bool = False
    note: str | None = None
    request_id: int | None = None
    call_id: str | None = None


class ChecklistIn(_In):
    service: str


async def _args(tool: str, request: Request, model: type[BaseModel]):
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(400, "body must be JSON")
    if not isinstance(payload, dict):
        raise HTTPException(400, "body must be a JSON object")
    platform = get_platform()
    try:
        return platform, model.model_validate(platform.parse_tool_args(tool, payload))
    except (ValidationError, ValueError) as e:
        raise HTTPException(422, f"invalid arguments: {e}")


@router.post("/find_customer_requests")
async def find_customer_requests(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("find_customer_requests", request, FindIn)
    return platform.format_tool_result("find_customer_requests", services.find_customer_requests(
        db, phone=a.phone, vehicle_number=a.vehicle_number, application_number=a.application_number,
        name=a.name, call_id=a.call_id))


@router.post("/get_request_status")
async def get_request_status(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("get_request_status", request, StatusIn)
    try:
        result = services.get_request_status(db, a.request_id, call_id=a.call_id)
    except services.NotFound:
        result = {"ok": False, "should_handoff": True, "say_hint": "I could not find that request. I'll ask the owner to check."}
    return platform.format_tool_result("get_request_status", result)


@router.post("/create_request")
async def create_request(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("create_request", request, CreateIn)
    try:
        result = services.create_request(db, phone=a.phone, service=a.service, fields=a.fields,
                                         customer_name=a.customer_name, language=a.language, call_id=a.call_id)
    except services.MissingFields as e:
        return JSONResponse(platform.format_tool_result("create_request", e.result), status_code=400)
    return platform.format_tool_result("create_request", result)


@router.post("/update_request_fields")
async def update_request_fields(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("update_request_fields", request, UpdateFieldsIn)
    try:
        result = services.update_request_fields(db, a.request_id, a.fields, actor="ravi")
    except services.NotFound:
        result = {"ok": False, "say_hint": "I could not find that request."}
    return platform.format_tool_result("update_request_fields", result)


@router.post("/handoff_to_owner")
async def handoff_to_owner(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("handoff_to_owner", request, HandoffIn)
    return platform.format_tool_result("handoff_to_owner", services.handoff_to_owner(
        db, phone=a.phone, reason=a.reason, urgent=a.urgent, note=a.note, request_id=a.request_id, call_id=a.call_id))


@router.post("/get_document_checklist")
async def get_document_checklist(request: Request, db: Session = Depends(get_db)):
    platform, a = await _args("get_document_checklist", request, ChecklistIn)
    return platform.format_tool_result("get_document_checklist", services.get_document_checklist(db, a.service))
