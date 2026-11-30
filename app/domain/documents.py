"""Document vault per request (doc 07 §3).

Scans are encrypted at rest with Fernet before they touch the disk, served only to logged-in
users (every view is logged), and deleted automatically after the job is done + retention days."""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session, object_session

from app.config import get_settings
from app.db.models import Contact, Document, Request, WhatsAppMessage
from app.domain import activity
from app.domain.business import retention_days
from app.domain.stages import documents_live
from app.timeutil import utcnow

log = logging.getLogger("rto.documents")

STATUS_FLOW = ["missing", "received", "verified", "sent_to_rto", "original_returned"]
STATUS_LABELS = {
    "missing": "Missing", "received": "Received", "verified": "Verified",
    "sent_to_rto": "Sent to RTO", "original_returned": "Original returned", "deleted": "Scan deleted",
}
ALLOWED_MIME = re.compile(r"^(image/(jpeg|png|webp|heic|heif)|application/pdf)$")
MAX_BYTES = 10 * 1024 * 1024


class DocumentError(ValueError):
    pass


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:60] or "document"


# ---------------------------------------------------------------- encryption

def _key() -> bytes:
    s = get_settings()
    if s.file_encryption_key:
        return s.file_encryption_key.encode()
    key_file = Path(s.storage_dir).parent / "file_encryption.key"
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_bytes(Fernet.generate_key())
        log.warning("FILE_ENCRYPTION_KEY not set: created a development key at %s. "
                    "Set FILE_ENCRYPTION_KEY in production and back it up — files can't be read without it.", key_file)
    return key_file.read_bytes().strip()


def _fernet() -> Fernet:
    return Fernet(_key())


# ---------------------------------------------------------------- checklist + status

def create_checklist(db: Session, req: Request) -> list[Document]:
    docs = []
    existing = {d.kind for d in req.documents}
    for label in documents_live(db, req.service):
        kind = _slug(label)
        if kind in existing:
            continue
        d = Document(request_id=req.id, kind=kind, label=label, status="missing")
        req.documents.append(d)  # keeps the loaded collection in step with the DB
        docs.append(d)
    db.flush()
    return docs


def progress(req: Request) -> tuple[int, int]:
    """(received or further, total) — 'deleted' counts as received (it was)."""
    docs = [d for d in req.documents]
    done = sum(1 for d in docs if d.status != "missing")
    return done, len(docs)


def set_status(db: Session, doc: Document, status: str, *, actor: str, who: str | None) -> None:
    if status not in STATUS_FLOW:
        raise DocumentError("Unknown document status.")
    if doc.status == "deleted":
        raise DocumentError("The scan was deleted after the retention period.")
    before = doc.status
    doc.status = status
    now = utcnow()
    stamp = {"received": "received_at", "verified": "verified_at", "sent_to_rto": "sent_at", "original_returned": "returned_at"}
    if status in stamp and getattr(doc, stamp[status]) is None:
        setattr(doc, stamp[status], now)
    if status != "missing" and doc.source is None:
        doc.source = "office"
    activity.log(db, actor=actor, who=who, action="document_status", entity="document", entity_id=doc.id,
                 request_id=doc.request_id, customer_id=doc.request.customer_id,
                 before={"label": doc.label, "status": before}, after={"label": doc.label, "status": status})
    db.commit()


def next_status(doc: Document) -> str:
    i = STATUS_FLOW.index(doc.status) if doc.status in STATUS_FLOW else 0
    return STATUS_FLOW[(i + 1) % len(STATUS_FLOW)]


# ---------------------------------------------------------------- files

def store_file(db: Session, req: Request, *, data: bytes, mime: str, filename: str | None, source: str,
               document_id: int | None = None, label: str | None = None, actor: str, who: str | None) -> Document:
    if not data:
        raise DocumentError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise DocumentError("The file is larger than 10 MB.")
    if not ALLOWED_MIME.match(mime or ""):
        raise DocumentError("Only photos (JPG, PNG, WEBP, HEIC) and PDF files can be stored.")
    if document_id:
        doc = db.get(Document, document_id)
        if doc is None or doc.request_id != req.id:
            raise DocumentError("That document is not part of this request.")
    else:
        name = (label or filename or "Document").strip()[:200]
        doc = Document(request_id=req.id, kind=_slug(name), label=name, status="missing")
        db.add(doc)
        db.flush()

    rel = Path("docs") / str(req.id) / f"{uuid.uuid4().hex}.bin"
    path = Path(get_settings().storage_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_fernet().encrypt(data))  # only ciphertext is ever written
    old_path = doc.file_path

    before = {"label": doc.label, "status": doc.status, "has_file": bool(old_path)}
    doc.file_path, doc.mime, doc.original_name, doc.source = rel.as_posix(), mime, (filename or "")[:200], source
    if doc.status in ("missing", "deleted"):
        doc.status = "received"
    doc.received_at = doc.received_at or utcnow()
    if req.done_at:
        doc.delete_after = req.done_at + timedelta(days=retention_days(db, "document"))
    activity.log(db, actor=actor, who=who, action="document_uploaded", entity="document", entity_id=doc.id,
                 request_id=req.id, customer_id=req.customer_id, before=before,
                 after={"label": doc.label, "status": doc.status, "source": source, "mime": mime})
    db.commit()
    if old_path:
        _remove(old_path)
    return doc


def read_file(db: Session, doc: Document, *, actor: str, who: str | None) -> bytes:
    if not doc.file_path:
        raise DocumentError("No scan stored for this document.")
    path = Path(get_settings().storage_dir) / doc.file_path
    try:
        data = _fernet().decrypt(path.read_bytes())
    except (FileNotFoundError, InvalidToken):
        raise DocumentError("The scan could not be read.")
    activity.log(db, actor=actor, who=who, action="document_viewed", entity="document", entity_id=doc.id,
                 request_id=doc.request_id, customer_id=doc.request.customer_id, after={"label": doc.label})
    db.commit()
    return data


def _remove(rel: str) -> None:
    p = Path(get_settings().storage_dir) / rel
    if p.is_file():
        p.unlink()


# ---------------------------------------------------------------- retention

def mark_job_done(req: Request) -> None:
    """Called when a request reaches a terminal stage / card handed over."""
    if req.done_at is None:
        req.done_at = utcnow()
    db = object_session(req)
    keep = timedelta(days=retention_days(db, "document") if db else get_settings().document_retention_days)
    for d in req.documents:
        if d.file_path and d.delete_after is None:
            d.delete_after = req.done_at + keep



def delete_expired(db: Session, now: datetime | None = None) -> int:
    """Delete scans past delete_after. The row stays, with status 'deleted' (scenario 21)."""
    now = now or utcnow()
    docs = db.query(Document).filter(Document.delete_after.isnot(None), Document.delete_after <= now,
                                     Document.file_path.isnot(None)).all()
    for d in docs:
        _remove(d.file_path)
        activity.log(db, actor="system", action="document_auto_deleted", entity="document", entity_id=d.id,
                     request_id=d.request_id, customer_id=d.request.customer_id,
                     before={"label": d.label, "status": d.status}, after={"label": d.label, "status": "deleted"})
        d.file_path, d.status = None, "deleted"
    db.commit()
    return len(docs)


def delete_old_recordings(db: Session, now: datetime | None = None) -> int:
    """Recordings older than the retention period: delete our copy and drop the platform link.
    Transcripts and summaries are kept (doc 09 E20)."""
    from app.db.models import Call

    cutoff = (now or utcnow()) - timedelta(days=retention_days(db, "recording"))
    calls = (db.query(Call).filter(Call.created_at < cutoff)
             .filter((Call.recording_path.isnot(None)) | (Call.recording_url.isnot(None))).all())
    for c in calls:
        if c.recording_path:
            _remove(c.recording_path)
        c.recording_path, c.recording_url = None, None
        activity.log(db, actor="system", action="recording_deleted", entity="call", entity_id=c.id, call_id=c.id,
                     contact_id=c.contact_id, after={"older_than_days": retention_days(db, "recording")})
    db.commit()
    return len(calls)


# ---------------------------------------------------------------- incoming WhatsApp media

def attach_incoming_media(db: Session, *, phone: str, data: bytes, mime: str, filename: str | None,
                          caption: str | None = None) -> Document | None:
    """Store a document a customer sent on WhatsApp on their newest open request.
    Provider webhooks call this after downloading the media."""
    from app.domain.services import is_open, requests_for_contact

    c = db.query(Contact).filter_by(phone=phone).one_or_none()
    if c is None:
        return None
    req = next((r for r in requests_for_contact(db, c).order_by(Request.id.desc()) if is_open(r)), None)
    if req is None:
        return None
    label = (caption or filename or "Document from WhatsApp").strip()
    doc = store_file(db, req, data=data, mime=mime, filename=filename, source="whatsapp",
                     label=f"WhatsApp: {label}", actor="whatsapp", who=None)
    db.add(WhatsAppMessage(direction="in", phone=phone, body=caption or filename, media_document_id=doc.id,
                           status="delivered", related_request_id=req.id))
    db.commit()
    return doc


def add_requirement(db: Session, req: Request, label: str, *, actor: str, who: str | None) -> Document:
    """Owner adds a document to this request's checklist (SRS 5.5)."""
    label = " ".join(label.split())[:200]
    if not label:
        raise DocumentError("Type the document name.")
    if any(d.label.lower() == label.lower() and d.status != "deleted" for d in req.documents):
        raise DocumentError(f"“{label}” is already on the list.")
    doc = Document(request_id=req.id, kind=_slug(label), label=label, status="missing")
    db.add(doc)
    req.documents.append(doc)
    db.flush()
    activity.log(db, actor=actor, who=who, action="document_required", entity="document", entity_id=doc.id,
                 request_id=req.id, customer_id=req.customer_id, after={"label": label})
    db.commit()
    return doc


def remove_requirement(db: Session, doc: Document, *, actor: str, who: str | None) -> None:
    """Owner removes a document from the checklist. Only while nothing was received for it,
    so a scan or a received original is never dropped by accident."""
    if doc.status != "missing" or doc.file_path:
        raise DocumentError("Only documents not yet received can be removed from the list.")
    req = doc.request
    activity.log(db, actor=actor, who=who, action="document_unrequired", entity="document", entity_id=doc.id,
                 request_id=req.id, customer_id=req.customer_id, before={"label": doc.label, "status": doc.status})
    req.documents.remove(doc)
    db.delete(doc)
    db.commit()
