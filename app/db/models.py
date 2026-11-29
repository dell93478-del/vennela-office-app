"""Database models: doc 04 core tables + doc 07 office-app tables."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.timeutil import utcnow


class _Json:
    @staticmethod
    def load(text: str | None, default):
        return json.loads(text) if text else default


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(10))  # owner | builder
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RtoOffice(Base):
    __tablename__ = "rto_offices"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    code: Mapped[str | None] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)  # E.164
    name: Mapped[str | None] = mapped_column(String(200))
    preferred_language: Mapped[str | None] = mapped_column(String(5))  # te | hi | en
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    requests: Mapped[list["Request"]] = relationship(back_populates="customer", order_by="Request.id.desc()")


class Request(Base):
    __tablename__ = "requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), nullable=False, index=True)
    service: Mapped[str] = mapped_column(String(30), nullable=False)
    stage: Mapped[str] = mapped_column(String(30), nullable=False, default="received")
    stage_updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    fields_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    vehicle_number: Mapped[str | None] = mapped_column(String(20), index=True)
    application_number: Mapped[str | None] = mapped_column(String(50), index=True)
    rto_office_id: Mapped[int | None] = mapped_column(ForeignKey("rto_offices.id"))
    slot_datetime: Mapped[datetime | None] = mapped_column(DateTime)  # owner only (UTC)
    slot_place: Mapped[str | None] = mapped_column(String(200))
    tracking_number: Mapped[str | None] = mapped_column(String(50))  # owner only
    card_status: Mapped[str] = mapped_column(String(15), default="none")  # none | applied | at_office | handed_over
    card_received_at: Mapped[datetime | None] = mapped_column(DateTime)
    handed_over_at: Mapped[datetime | None] = mapped_column(DateTime)
    total_charge_inr: Mapped[int | None] = mapped_column(Integer)  # owner only
    challan_amount_inr: Mapped[int | None] = mapped_column(Integer)  # owner only
    urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(10), default="ravi")  # ravi | owner | whatsapp
    source_call_id: Mapped[int | None] = mapped_column(ForeignKey("calls.id"))
    done_at: Mapped[datetime | None] = mapped_column(DateTime)  # job finished (for scan retention)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    customer: Mapped[Customer] = relationship(back_populates="requests")
    office: Mapped[RtoOffice | None] = relationship()
    payments: Mapped[list["Payment"]] = relationship(back_populates="request", order_by="Payment.paid_at")
    documents: Mapped[list["Document"]] = relationship(back_populates="request", order_by="Document.id")

    @property
    def fields(self) -> dict:
        return json.loads(self.fields_json or "{}")

    @fields.setter
    def fields(self, value: dict) -> None:
        self.fields_json = json.dumps(value, ensure_ascii=False)

    @property
    def paid_inr(self) -> int:
        return sum(p.amount_inr for p in self.payments)

    @property
    def balance_inr(self) -> int:
        return max((self.total_charge_inr or 0) - self.paid_inr, 0)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (CheckConstraint("amount_inr > 0", name="ck_payment_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("requests.id"), nullable=False, index=True)
    amount_inr: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(String(10))  # cash | upi | bank | other
    paid_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    note: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    request: Mapped[Request] = relationship(back_populates="payments")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("requests.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(60))
    label: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="missing")
    # missing | received | verified | sent_to_rto | original_returned | deleted
    file_path: Mapped[str | None] = mapped_column(String(300))  # encrypted file, relative to STORAGE_DIR
    mime: Mapped[str | None] = mapped_column(String(100))
    original_name: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str | None] = mapped_column(String(10))  # whatsapp | upload | office
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime)
    delete_after: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    request: Mapped[Request] = relationship(back_populates="documents")


class Call(Base):
    __tablename__ = "calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str | None] = mapped_column(String(20))
    platform_call_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    from_phone: Mapped[str | None] = mapped_column(String(20))
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    duration_s: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str | None] = mapped_column(String(5))
    intent: Mapped[str | None] = mapped_column(String(50))
    outcome: Mapped[str | None] = mapped_column(String(30))
    summary: Mapped[str | None] = mapped_column(Text)
    next_step: Mapped[str | None] = mapped_column(Text)
    sentiment: Mapped[str | None] = mapped_column(String(10))
    transcript_json: Mapped[str | None] = mapped_column(Text)  # [{speaker, text, en?}]
    recording_url: Mapped[str | None] = mapped_column(Text)
    recording_path: Mapped[str | None] = mapped_column(String(300))
    handoff: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_payload_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    customer: Mapped[Customer | None] = relationship()

    @property
    def transcript(self) -> list[dict]:
        return _Json.load(self.transcript_json, [])


class Handoff(Base):
    __tablename__ = "handoffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[int | None] = mapped_column(ForeignKey("calls.id"))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    request_id: Mapped[int | None] = mapped_column(ForeignKey("requests.id"))
    reason: Mapped[str] = mapped_column(String(50))
    urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | done
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolved_by: Mapped[str | None] = mapped_column(String(100))

    customer: Mapped[Customer | None] = relationship()
    request: Mapped[Request | None] = relationship()


class WhatsAppMessage(Base):
    __tablename__ = "whatsapp_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(3), default="out")  # out | in
    phone: Mapped[str | None] = mapped_column(String(20))
    template: Mapped[str | None] = mapped_column(String(50))
    language: Mapped[str | None] = mapped_column(String(5))
    params_json: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    media_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    provider_message_id: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued | sent | delivered | read | failed
    error: Mapped[str | None] = mapped_column(Text)
    related_request_id: Mapped[int | None] = mapped_column(ForeignKey("requests.id"))
    related_call_id: Mapped[int | None] = mapped_column(ForeignKey("calls.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @property
    def params(self) -> list:
        return _Json.load(self.params_json, [])


class BrainVersion(Base):
    __tablename__ = "brain_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    content_json: Mapped[str] = mapped_column(Text)
    prompt_text: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime)
    push_result: Mapped[str | None] = mapped_column(Text)

    @property
    def content(self) -> dict:
        return json.loads(self.content_json)


class Notice(Base):
    __tablename__ = "notices"

    id: Mapped[int] = mapped_column(primary_key=True)
    text_te: Mapped[str | None] = mapped_column(Text)
    text_hi: Mapped[str | None] = mapped_column(Text)
    text_en: Mapped[str | None] = mapped_column(Text)
    active_from: Mapped[datetime | None] = mapped_column(Date)
    active_until: Mapped[datetime | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Activity(Base):
    """Audit log: every mutation writes one row (doc 07). Never updated, except to scrub
    personal data when a customer asks to be deleted."""

    __tablename__ = "activity"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(20))  # ravi | owner | builder | whatsapp | system
    actor_name: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(50))
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    customer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    request_id: Mapped[int | None] = mapped_column(Integer, index=True)
    call_id: Mapped[int | None] = mapped_column(Integer, index=True)
    before_json: Mapped[str | None] = mapped_column(Text)
    after_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    @property
    def before(self) -> dict:
        return _Json.load(self.before_json, {})

    @property
    def after(self) -> dict:
        return _Json.load(self.after_json, {})


class AppSetting(Base):
    """Owner-editable settings (and the Ravi's Brain draft) that override .env defaults."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
