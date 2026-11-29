"""WhatsApp provider interface (doc 02): console (dev), meta (Cloud API), bsp (Interakt/AiSensy).

Only `console` works today: it records messages in the DB/log and sends nothing. The Meta and
BSP adapters are stubs until the provider is chosen and Meta business verification is done."""
from __future__ import annotations

import logging
import uuid
from typing import Protocol

from app.config import get_settings
from app.domain.validators import mask_phone

log = logging.getLogger("rto.whatsapp")


class Messaging(Protocol):
    def send_template(self, to: str, template: str, language: str, params: list[str]) -> str: ...

    def send_text(self, to: str, text: str) -> str: ...  # only inside the 24 h customer window


class ConsoleMessaging:
    """Development provider: nothing leaves the server."""

    def send_template(self, to: str, template: str, language: str, params: list[str]) -> str:
        log.info("WA template %s (%s) -> %s", template, language, mask_phone(to))
        return f"console-{uuid.uuid4().hex[:12]}"

    def send_text(self, to: str, text: str) -> str:
        log.info("WA text -> %s", mask_phone(to))
        return f"console-{uuid.uuid4().hex[:12]}"


class MetaMessaging:
    """Meta WhatsApp Cloud API. TODO: implement once the number is verified and templates are approved
    (POST /{WA_PHONE_NUMBER_ID}/messages with type=template). Ask Dell before sending any real message."""

    def send_template(self, to, template, language, params):
        raise NotImplementedError("Meta WhatsApp adapter is not implemented yet (WHATSAPP_PROVIDER=meta)")

    def send_text(self, to, text):
        raise NotImplementedError("Meta WhatsApp adapter is not implemented yet (WHATSAPP_PROVIDER=meta)")


class BspMessaging:
    """Interakt / AiSensy. TODO: implement once a BSP is chosen."""

    def send_template(self, to, template, language, params):
        raise NotImplementedError("BSP WhatsApp adapter is not implemented yet (WHATSAPP_PROVIDER=bsp)")

    def send_text(self, to, text):
        raise NotImplementedError("BSP WhatsApp adapter is not implemented yet (WHATSAPP_PROVIDER=bsp)")


_override: Messaging | None = None


def set_messaging(provider: Messaging | None) -> None:
    """Use a specific provider (tests)."""
    global _override
    _override = provider


def get_messaging() -> Messaging:
    if _override is not None:
        return _override
    name = get_settings().whatsapp_provider.lower()
    if name in ("console", "log", "none", ""):
        return ConsoleMessaging()
    if name == "meta":
        return MetaMessaging()
    if name == "bsp":
        return BspMessaging()
    raise NotImplementedError(f"Unknown WhatsApp provider '{name}'")
