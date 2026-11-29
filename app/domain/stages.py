"""Per-service workflows (doc 09 B8): stages and documents live in `service_types`, editable by
the owner in Ravi's Brain → Services. Defaults below seed the table."""
from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from app.domain.validators import CARD_SERVICES, LICENCE_SERVICES, RC_SERVICES, SERVICE_LABELS, SERVICES

DEFAULT_STAGES: dict[str, list[str]] = {
    "rc_transfer": ["received", "documents_in", "slot_booked", "inspection_done", "approved", "posted", "delivered"],
    "ll": ["received", "documents_in", "slot_booked", "test_done", "issued"],
    "dl": ["received", "documents_in", "slot_booked", "test_done", "approved", "posted", "delivered"],
    "duplicate_rc": ["received", "documents_in", "applied", "approved", "posted", "delivered"],
    "hypothecation_removal": ["received", "documents_in", "applied", "approved", "posted", "delivered"],
    "rc_address_change": ["received", "documents_in", "applied", "approved", "posted", "delivered"],
    "challan": ["received", "amount_checked", "paid", "closed"],
    "insurance": ["received", "quote_sent", "issued", "closed"],
    "other": ["received", "closed"],
}

# Draft checklists from public Telangana guides (doc 05) — owner to confirm.
DEFAULT_DOCUMENTS: dict[str, list[str]] = {
    "ll": ["Form 2", "Age proof", "Address proof", "Passport size photos"],
    "dl": ["Valid learner licence (30+ days old)", "Form 1", "Form 2", "Age proof", "Address proof"],
    "rc_transfer": ["Form 29 and Form 30 (signed)", "Original RC", "Valid insurance", "Valid PUC",
                    "PAN of buyer and seller (or Form 60/61)", "Buyer address proof", "Bank NOC if there was a loan"],
    "hypothecation_removal": ["Form 35 (from the bank)", "Bank NOC", "Original RC", "Insurance", "ID proof"],
    "duplicate_rc": ["Form 26", "Police FIR copy", "PUC", "Financier attestation if financed"],
    "rc_address_change": ["Form 33", "Original RC", "New address proof", "Financier NOC if financed"],
    "challan": ["Vehicle number or challan number"],
    "insurance": ["Old policy (if renewal)", "RC copy"],
    "other": [],
}

SIDE_STAGES = ["on_hold", "cancelled"]

_LABELS = {
    "received": "Received", "documents_in": "Documents in", "slot_booked": "Slot booked",
    "inspection_done": "Inspection done", "test_done": "Test done", "approved": "Approved", "posted": "Posted",
    "delivered": "Delivered", "issued": "Issued", "applied": "Applied", "amount_checked": "Amount checked",
    "paid": "Paid", "closed": "Closed", "quote_sent": "Quote sent", "on_hold": "On hold", "cancelled": "Cancelled",
}
STAGE_LABELS = _LABELS

# Inputs the office must give when moving into a stage.
REQUIRED_INPUTS = {"slot_booked": ["slot_datetime", "slot_place"], "posted": ["tracking_number"]}
# Stages whose meaning the app relies on (triggers / Ravi's explanations) — can't be removed from a list.
PROTECTED_STAGES = {"received"}

SLOT_LABELS = {"ll": "learner licence test", "dl": "driving test"}
ITEM_LABELS = {"ll": "learner licence", "dl": "driving licence"}

CARD_STATUS_LABELS = {
    "none": "Not applied yet",
    "applied": "Applied · waiting",
    "at_office": "At our office",
    "handed_over": "Handed to customer",
}


def stage_code(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")


def stage_label(service_or_stage: str, stage: str | None = None) -> str:
    """stage_label(stage) or stage_label(service, stage) — labels are the same for every service."""
    s = stage if stage is not None else service_or_stage
    return _LABELS.get(s, s.replace("_", " ").capitalize())


def slot_label(service: str) -> str:
    return SLOT_LABELS.get(service, "vehicle inspection" if service in RC_SERVICES else "appointment")


def item_label(service: str) -> str:
    return ITEM_LABELS.get(service, "RC" if service in RC_SERVICES else "document")


def has_card(service: str) -> bool:
    return service in CARD_SERVICES


def work_kind(service: str) -> str:
    """Register filter group: rc | licence | other."""
    if service in RC_SERVICES:
        return "rc"
    if service in LICENCE_SERVICES:
        return "licence"
    return "other"


# ---------------------------------------------------------------- service_types

def ensure_service_types(db: Session) -> None:
    """Insert any missing service with its default stages and documents (never overwrites)."""
    from app.db.models import ServiceType

    existing = {s.code for s in db.query(ServiceType.code)}
    for code in SERVICES:
        if code not in existing:
            db.add(ServiceType(code=code, name=SERVICE_LABELS[code], stages_json=json.dumps(DEFAULT_STAGES[code]),
                               documents_json=json.dumps(DEFAULT_DOCUMENTS[code], ensure_ascii=False), active=True))
    db.commit()


def service_type(db: Session, service: str):
    from app.db.models import ServiceType

    return db.get(ServiceType, service)


def flow_for(db: Session, service: str) -> list[str]:
    st = service_type(db, service)
    stages = st.stages if st else []
    return stages or list(DEFAULT_STAGES.get(service, DEFAULT_STAGES["other"]))


def documents_live(db: Session, service: str) -> list[str]:
    st = service_type(db, service)
    return st.documents if st else list(DEFAULT_DOCUMENTS.get(service, []))


def allowed_stages(db: Session, service: str) -> list[str]:
    return flow_for(db, service) + SIDE_STAGES


def last_stage(db: Session, service: str) -> str:
    return flow_for(db, service)[-1]


def is_terminal(db: Session, service: str, stage: str) -> bool:
    return stage == "cancelled" or stage == last_stage(db, service)


def next_stage(db: Session, service: str, stage: str) -> str | None:
    flow = flow_for(db, service)
    if stage not in flow:
        return None
    i = flow.index(stage)
    return flow[i + 1] if i + 1 < len(flow) else None


def is_applied_stage(db: Session, service: str, stage: str) -> bool:
    """A stage after 'documents in' means the work was filed at the RTO (card status → applied)."""
    flow = flow_for(db, service)
    if stage not in flow:
        return False
    start = flow.index("documents_in") + 1 if "documents_in" in flow else 1
    return flow.index(stage) >= start


# ---------------------------------------------------------------- errors / checks

class StageError(ValueError):
    pass


class HoldError(StageError):
    """Card at the office with a balance due cannot be handed over (golden rule 9) → HTTP 409."""


class PermissionDenied(StageError):
    pass


def check_stage_change(db: Session, service: str, new_stage: str, actor: str, inputs: dict) -> None:
    """Raise StageError if `actor` may not move a request of `service` into `new_stage`."""
    if actor not in ("owner", "builder", "system"):
        raise PermissionDenied("Only the office can change a request's stage.")
    if new_stage not in allowed_stages(db, service):
        raise StageError(f"“{stage_label(new_stage)}” is not a stage of {SERVICE_LABELS.get(service, service)}.")
    missing = [k for k in REQUIRED_INPUTS.get(new_stage, []) if inputs.get(k) in (None, "")]
    if missing:
        names = {"slot_datetime": "slot date and time", "slot_place": "RTO office / place", "tracking_number": "tracking number"}
        raise StageError(f"“{stage_label(new_stage)}” needs the {' and '.join(names[m] for m in missing)}.")


def validate_stage_list(db: Session, service: str, labels: list[str]) -> tuple[list[str], list[str]]:
    """Owner edits a service's stages in Ravi's Brain. Returns (codes, problems)."""
    from app.db.models import Request

    codes = [stage_code(x) for x in labels if x.strip()]
    problems = []
    if len(codes) < 2:
        problems.append("A service needs at least two stages.")
    if len(set(codes)) != len(codes):
        problems.append("Two stages have the same name.")
    if codes and codes[0] != "received":
        problems.append("The first stage must be “Received”.")
    if set(codes) & set(SIDE_STAGES):
        problems.append("“On hold” and “Cancelled” are always available — don't list them.")
    in_use = {s for (s,) in db.query(Request.stage).filter(Request.service == service).distinct()}
    removed = sorted(in_use - set(codes) - set(SIDE_STAGES))
    if removed:
        problems.append("Requests are currently at " + ", ".join(f"“{stage_label(s)}”" for s in removed)
                        + " — move them first, then remove the stage.")
    return codes, problems
