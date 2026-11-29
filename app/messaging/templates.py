"""WhatsApp templates (doc 04). Submit to Meta as Utility in te / hi / en.

The English body here is what the office app shows; the hi/te text lives with the provider."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Template:
    name: str
    to: str  # customer | owner
    params: tuple[str, ...]
    body_en: str

    def render(self, params: list[str]) -> str:
        out = self.body_en
        for i, p in enumerate(params, start=1):
            out = out.replace("{{%d}}" % i, str(p))
        return out


TEMPLATES: dict[str, Template] = {t.name: t for t in [
    Template("request_received", "customer", ("name", "service", "documents"),
             "Hi {{1}}, we have received your {{2}} request. Please send these documents here: {{3}}. – Vennela Associates"),
    Template("slot_confirmed", "customer", ("name", "what", "date", "time", "place", "bring"),
             "Hi {{1}}, your {{2}} is booked on {{3}} at {{4}}, {{5}}. Please bring: {{6}}."),
    Template("slot_reminder", "customer", ("what", "date", "time", "place"),
             "Reminder: your {{1}} is tomorrow, {{2}} at {{3}}, {{4}}."),
    Template("status_update", "customer", ("name", "service", "update"),
             "Hi {{1}}, update on your {{2}}: {{3}}."),
    Template("card_ready", "customer", ("name", "item"),
             "Hi {{1}}, your {{2}} has arrived at our office. Please contact us to collect it."),
    Template("callback_promise", "customer", ("name", "owner", "when"),
             "Hi {{1}}, thanks for calling. {{2}} will call you back {{3}}."),
    Template("owner_new_request", "owner", ("service", "name", "phone", "details", "urgent"),
             "New {{1}} request: {{2}}, {{3}}. Details: {{4}}. Urgent: {{5}}"),
    Template("owner_handoff", "owner", ("name", "phone", "reason", "urgent", "summary"),
             "Call back {{1}} ({{2}}). Reason: {{3}}. Urgent: {{4}}. Summary: {{5}}"),
]}
