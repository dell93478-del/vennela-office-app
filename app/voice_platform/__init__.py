from app.config import get_settings
from app.voice_platform.base import CallRecord, PushResult, VoicePlatform
from app.voice_platform.generic_json import GenericJson
from app.voice_platform.stubs import Bolna, HuskyVoice, Sarvam

_PLATFORMS = {"generic_json": GenericJson, "huskyvoice": HuskyVoice, "sarvam": Sarvam, "bolna": Bolna}


def get_platform() -> VoicePlatform:
    name = get_settings().voice_platform.lower()
    if name not in _PLATFORMS:
        raise ValueError(f"Unknown VOICE_PLATFORM '{name}' (use one of {', '.join(_PLATFORMS)})")
    return _PLATFORMS[name]()


__all__ = ["get_platform", "CallRecord", "PushResult", "VoicePlatform"]
