"""Voice platform adapter interface (doc 02 "Platform adapter").

Payload formats differ per platform and are unknown until one is chosen, so the tool API and
call-ended webhook go through an adapter. `generic_json` is fully implemented (tests, simulator);
huskyvoice / sarvam / bolna are stubs that raise clear NotImplementedError messages."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass
class CallRecord:
    platform: str
    platform_call_id: str | None
    phone: str | None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_s: int | None = None
    language: str | None = None
    intent: str | None = None
    outcome: str | None = None
    summary: str | None = None
    next_step: str | None = None
    sentiment: str | None = None
    recording_url: str | None = None
    transcript: list[dict] = field(default_factory=list)  # [{speaker: caller|ravi|tool, text, en?}]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PushResult:
    status: str  # pushed | manual_required | failed
    message: str = ""


class VoicePlatform(Protocol):
    name: str

    def parse_tool_args(self, tool: str, payload: dict) -> dict: ...

    def format_tool_result(self, tool: str, result: dict) -> dict: ...

    def parse_call_ended(self, payload: dict) -> CallRecord: ...

    def push_agent_config(self, prompt: str, greeting: dict[str, str]) -> PushResult: ...
