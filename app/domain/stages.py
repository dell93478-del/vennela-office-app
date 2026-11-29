"""Request stages, labels per service, and who may set them (docs 04, 07)."""
from __future__ import annotations

from app.domain.validators import CARD_SERVICES, LICENCE_SERVICES, RC_SERVICES

CARD_FLOW = ["received", "documents_received", "slot_booked", "test_done", "approved", "dispatched", "delivered"]
CHALLAN_FLOW = ["received", "amount_checked", "paid_by_owner", "closed"]
INSURANCE_FLOW = ["received", "documents_received", "closed"]
OTHER_FLOW = ["received", "closed"]
SIDE_STAGES = ["on_hold", "cancelled"]
TERMINAL_STAGES = {"delivered", "closed", "cancelled"}

_BASE_LABELS = {
    "received": "Received",
    "documents_received": "Documents in",
    "slot_booked": "Slot booked",
    "test_done": "Test done",
    "approved": "Approved",
    "dispatched": "Posted",
    "delivered": "Delivered",
    "amount_checked": "Amount checked",
    "paid_by_owner": "Paid by owner",
    "closed": "Closed",
    "on_hold": "On hold",
    "cancelled": "Cancelled",
}
STAGE_LABELS = _BASE_LABELS  # generic labels (filters, logs)

# Inputs the owner must give when moving into a stage.
REQUIRED_INPUTS = {
    "slot_booked": ["slot_datetime", "slot_place"],
    "dispatched": ["tracking_number"],
}

SLOT_LABELS = {"ll": "learner licence test", "dl": "driving test"}
ITEM_LABELS = {"ll": "learner licence", "dl": "driving licence"}

CARD_STATUS_LABELS = {
    "none": "Not applied yet",
    "applied": "Applied · waiting",
    "at_office": "At our office",
    "handed_over": "Handed to customer",
}


def stage_label(service: str, stage: str) -> str:
    if service in RC_SERVICES and stage == "test_done":
        return "Inspection done"
    return _BASE_LABELS.get(stage, stage.replace("_", " ").capitalize())


def slot_label(service: str) -> str:
    return SLOT_LABELS.get(service, "vehicle inspection" if service in RC_SERVICES else "appointment")


def item_label(service: str) -> str:
    return ITEM_LABELS.get(service, "RC" if service in RC_SERVICES else "document")


def flow_for(service: str) -> list[str]:
    if service in CARD_SERVICES:
        return CARD_FLOW
    if service == "challan":
        return CHALLAN_FLOW
    if service == "insurance":
        return INSURANCE_FLOW
    return OTHER_FLOW


def allowed_stages(service: str) -> list[str]:
    return flow_for(service) + SIDE_STAGES


def next_stage(service: str, stage: str) -> str | None:
    flow = flow_for(service)
    if stage not in flow:
        return None
    i = flow.index(stage)
    return flow[i + 1] if i + 1 < len(flow) else None


def has_card(service: str) -> bool:
    return service in CARD_SERVICES


def work_kind(service: str) -> str:
    """Register filter group: rc | licence | other."""
    if service in RC_SERVICES:
        return "rc"
    if service in LICENCE_SERVICES:
        return "licence"
    return "other"


class StageError(ValueError):
    pass


class HoldError(StageError):
    """Card at the office with a balance due cannot be handed over (golden rule 9)."""


class PermissionDenied(StageError):
    pass


def check_stage_change(service: str, new_stage: str, actor: str, inputs: dict) -> None:
    """Raise StageError if `actor` may not move a request of `service` into `new_stage`."""
    if actor not in ("owner", "builder", "system"):
        raise PermissionDenied("Only the office can change a request's stage.")
    if new_stage not in allowed_stages(service):
        raise StageError(f"Stage '{new_stage}' is not valid for this work.")
    missing = [k for k in REQUIRED_INPUTS.get(new_stage, []) if inputs.get(k) in (None, "")]
    if missing:
        names = {"slot_datetime": "slot date and time", "slot_place": "RTO office / place", "tracking_number": "tracking number"}
        raise StageError(f"“{stage_label(service, new_stage)}” needs the {' and '.join(names[m] for m in missing)}.")
