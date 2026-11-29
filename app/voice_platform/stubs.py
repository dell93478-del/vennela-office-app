"""Adapters for real platforms — stubs until a platform is chosen (doc 06).

Each needs its real payload formats (tool call, tool result, call-ended webhook) and, if the
platform has one, its API for updating the agent's prompt/greeting. Ask Dell before choosing."""
from __future__ import annotations

from app.voice_platform.base import CallRecord, PushResult


class _Stub:
    name = "stub"

    def _todo(self, what: str):
        raise NotImplementedError(f"{self.name}: {what} is not implemented yet — set VOICE_PLATFORM=generic_json "
                                  f"or implement app/voice_platform/stubs.py once the payload format is known")

    def parse_tool_args(self, tool: str, payload: dict) -> dict:
        self._todo("tool-call parsing")

    def format_tool_result(self, tool: str, result: dict) -> dict:
        self._todo("tool-result formatting")

    def parse_call_ended(self, payload: dict) -> CallRecord:
        self._todo("call-ended webhook parsing")

    def push_agent_config(self, prompt: str, greeting: dict[str, str]) -> PushResult:
        return PushResult("manual_required", f"{self.name}: no prompt API wired up yet — copy the prompt manually.")


class HuskyVoice(_Stub):
    name = "huskyvoice"  # TODO: confirm mid-call webhooks, +91 inbound number, prompt API (doc 06)


class Sarvam(_Stub):
    name = "sarvam"


class Bolna(_Stub):
    name = "bolna"
