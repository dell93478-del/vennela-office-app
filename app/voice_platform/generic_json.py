"""generic_json: our own simple JSON format (used by tests and scripts/simulate_call.py).

Tool calls: the body is the tool's arguments as a JSON object, e.g. {"phone": "+91…"}.
Some platforms wrap them as {"args": {...}} or {"arguments": "<json string>"}; both are accepted.
Call ended: common key names are accepted; the raw payload is always kept."""
from __future__ import annotations

import json

from app.timeutil import parse_any_datetime
from app.voice_platform.base import CallRecord, PushResult


def _pick(payload: dict, *keys: str):
    for k in keys:
        if payload.get(k) not in (None, ""):
            return payload[k]
    return None


class GenericJson:
    name = "generic_json"

    def parse_tool_args(self, tool: str, payload: dict) -> dict:
        args = payload.get("args") or payload.get("arguments") or payload
        if isinstance(args, str):
            args = json.loads(args or "{}")
        if not isinstance(args, dict):
            raise ValueError("tool arguments must be a JSON object")
        return args

    def format_tool_result(self, tool: str, result: dict) -> dict:
        return result

    def parse_call_ended(self, payload: dict) -> CallRecord:
        duration = _pick(payload, "duration_s", "duration", "conversation_duration")
        try:
            duration = int(float(duration)) if duration is not None else None
        except (TypeError, ValueError):
            duration = None
        transcript = []
        raw_t = _pick(payload, "transcript", "transcription", "conversation")
        if isinstance(raw_t, list):
            for t in raw_t:
                if not isinstance(t, dict):
                    continue
                role = str(_pick(t, "speaker", "role") or "").lower()
                speaker = ("ravi" if role in ("agent", "assistant", "bot", "ravi")
                           else "tool" if role in ("tool", "function") else "caller")
                transcript.append({"speaker": speaker, "text": _pick(t, "text", "content", "message") or "",
                                   "en": _pick(t, "en", "translation", "english")})
        elif raw_t:
            transcript = [{"speaker": "caller", "text": line} for line in str(raw_t).splitlines() if line.strip()]
        call_id = _pick(payload, "call_id", "id", "execution_id", "call_sid")
        return CallRecord(
            platform=self.name,
            platform_call_id=str(call_id) if call_id is not None else None,
            phone=_pick(payload, "phone", "from_number", "from", "caller", "user_number", "customer_number"),
            started_at=parse_any_datetime(_pick(payload, "started_at", "start_time", "created_at")),
            ended_at=parse_any_datetime(_pick(payload, "ended_at", "end_time")),
            duration_s=duration,
            language=_pick(payload, "language", "detected_language"),
            intent=_pick(payload, "intent"),
            outcome=_pick(payload, "outcome"),
            summary=_pick(payload, "summary"),
            next_step=_pick(payload, "next_step", "next_action"),
            sentiment=_pick(payload, "sentiment"),
            recording_url=_pick(payload, "recording_url", "recording"),
            transcript=transcript,
            raw=payload,
        )

    def push_agent_config(self, prompt: str, greeting: dict[str, str]) -> PushResult:
        return PushResult("manual_required", "No platform API configured: copy the prompt and greeting into the platform.")
