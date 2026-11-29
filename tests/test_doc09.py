"""Doc 09 section F tests (on top of doc 05)."""
import json

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models import Activity, Contact, Customer, Handoff, Payment, Request, RequestParty, WhatsAppMessage
from app.domain import register, services
from app.domain.stages import HoldError, StageError, validate_stage_list

PHONE = "+919812345678"


def ll(agent, name, phone=PHONE, caller="Ramaiah"):
    return agent.post("/api/agent/create_request", json={
        "service": "ll", "phone": phone, "customer_name": caller, "language": "te",
        "fields": {"full_name": name, "date_of_birth": "2004-06-15", "rto_office_or_area": "Uppal",
                   "vehicle_class": "two wheeler", "preferred_dates": ["any weekday"]}})


def test_one_phone_two_customers_lookup_returns_both(agent, db):
    ll(agent, "Kiran (son)")
    ll(agent, "Kavya (daughter)")
    contact = db.query(Contact).one()
    assert contact.name == "Ramaiah" and {c.name for c in contact.customers} == {"Kiran (son)", "Kavya (daughter)"}
    out = agent.post("/api/agent/find_customer_requests", json={"phone": PHONE}).json()
    assert {r["for"] for r in out["requests"]} == {"Kiran (son)", "Kavya (daughter)"}
    assert "Which one" in out["say_hint"] and "Kiran" in out["say_hint"]
    assert len(out["customers"]) == 2


def test_rc_transfer_has_seller_and_buyer_parties(agent, db):
    r = agent.post("/api/agent/create_request", json={
        "service": "rc_transfer", "phone": PHONE, "customer_name": "Suresh Kumar",
        "fields": {"vehicle_number": "TS07EK4521", "seller_name": "Suresh Kumar", "buyer_name": "Naveen Goud",
                   "buyer_phone": "9000000050", "vehicle_type": "bike", "rto_office": "Uppal"}}).json()
    req = db.get(Request, r["request_id"])
    assert req.party("seller").name == "Suresh Kumar" and req.party("buyer").name == "Naveen Goud"
    assert req.customer.name == "Suresh Kumar"  # the caller's own party is the main one
    assert req.contact.phone == PHONE           # WhatsApp goes to the caller
    buyer_contact = db.query(Contact).filter_by(phone="+919000000050").one()
    assert [c.name for c in buyer_contact.customers] == ["Naveen Goud"]
    # the buyer calling from their own phone finds the same request
    out = agent.post("/api/agent/find_customer_requests", json={"phone": "9000000050"}).json()
    assert [x["request_id"] for x in out["requests"]] == [req.id]


def test_per_service_stage_lists_enforced(db):
    req = services.get_request(db, services.create_request(db, phone=PHONE, service="ll", fields={
        "full_name": "A", "date_of_birth": "2000-01-01", "vehicle_class": "both", "rto_office_or_area": "U",
        "preferred_dates": ["x"]})["request_id"])
    for wrong in ("posted", "approved", "inspection_done", "delivered", "documents_received"):
        with pytest.raises(StageError):
            services.change_stage(db, req, wrong)
    services.change_stage(db, req, "documents_in")
    services.change_stage(db, req, "issued")
    assert req.done_at is not None  # ll ends at "issued"


def test_stage_list_edit_blocked_while_requests_use_a_stage(db):
    req = services.get_request(db, services.create_request(db, phone=PHONE, service="challan",
                                                           fields={"vehicle_number": "TS08HB7781"})["request_id"])
    services.change_stage(db, req, "amount_checked")
    _, problems = validate_stage_list(db, "challan", ["Received", "Paid", "Closed"])
    assert any("Amount checked" in p for p in problems)
    _, problems = validate_stage_list(db, "challan", ["Received", "Amount checked", "Paid", "Closed", "Refund sent"])
    assert problems == []


def _card_at_office(db, total=2500, paid=1000):
    req = services.get_request(db, services.create_request(db, phone=PHONE, service="dl", fields={
        "full_name": "V", "ll_application_number": "4512/2026", "date_of_birth": "1999-01-20", "vehicle_class": "car",
        "preferred_dates": ["x"]})["request_id"])
    register.set_total(db, req, total, role="owner", who="Ramesh")
    if paid:
        register.add_payment(db, req, paid, "cash", role="owner", who="Ramesh")
    register.card_received(db, req, role="owner", who="Ramesh")
    return req


def test_ready_for_handover_is_computed(db):
    req = _card_at_office(db)
    assert not register.ready_for_handover(req) and register.on_hold(req)
    register.pay_in_full(db, req, "upi", role="owner", who="Ramesh")
    assert register.ready_for_handover(req)
    assert not hasattr(Request, "ready_for_handover")  # never stored


def test_handover_exception_needs_owner_reason_and_is_audited(db, owner, builder):
    req = _card_at_office(db)
    with pytest.raises(HoldError):
        register.hand_over(db, req, role="owner", who="Ramesh", exception_reason="  ")
    assert builder.post(f"/register/{req.id}/hand_over", data={"reason": "trusted"}).status_code == 409
    assert owner.post(f"/register/{req.id}/hand_over").status_code == 409
    r = owner.post(f"/register/{req.id}/hand_over", data={"reason": "Regular customer, pays Monday"})
    assert r.status_code == 200
    db.expire_all()
    req = db.get(Request, req.id)
    assert req.card_status == "handed_over" and req.stage == "delivered" and req.balance_inr == 1500
    a = db.query(Activity).filter_by(action="handover_exception").one()
    assert a.after["reason"] == "Regular customer, pays Monday" and a.after["balance_inr"] == 1500 and a.actor == "owner"


def test_payment_reversal_keeps_history_and_balance(db, owner):
    req = _card_at_office(db, total=3500, paid=2000)
    p = req.payments[0]
    with pytest.raises(StageError):
        register.reverse_payment(db, p, note="", role="owner", who="Ramesh")  # note required
    register.reverse_payment(db, p, note="Entered twice", role="owner", who="Ramesh")
    db.refresh(req)
    assert [x.kind for x in req.payments] == ["payment", "reversal"] and req.paid_inr == 0 and req.balance_inr == 3500
    with pytest.raises(StageError):
        register.reverse_payment(db, p, note="again", role="owner", who="Ramesh")
    register.adjust(db, req, 500, note="Cash found in drawer", role="owner", who="Ramesh")
    db.refresh(req)
    assert req.paid_inr == 500 and register.payment_status(req) == "part_paid"
    assert db.query(Payment).count() == 3


def test_database_refuses_negative_payment_or_correction_without_note(db):
    req = _card_at_office(db)
    db.add(Payment(request_id=req.id, kind="payment", amount_inr=-10, mode="cash"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    db.add(Payment(request_id=req.id, kind="adjustment", amount_inr=-10, mode="other", note=None))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_payment_messages_only_when_owner_presses_send(db, owner, builder):
    req = _card_at_office(db)
    assert db.query(WhatsAppMessage).filter(WhatsAppMessage.template.in_(["payment_receipt", "balance_reminder"])).count() == 0
    builder.post(f"/register/{req.id}/send_reminder")
    assert db.query(WhatsAppMessage).filter_by(template="balance_reminder").count() == 0
    owner.post(f"/register/{req.id}/send_reminder")
    owner.post(f"/register/{req.id}/send_receipt", data={"payment_id": str(req.payments[0].id)})
    msgs = {m.template: m for m in db.query(WhatsAppMessage)}
    assert "₹1,500" in msgs["balance_reminder"].body and "₹1,000" in msgs["payment_receipt"].body


def test_duplicate_webhook_event_ignored(agent, db):
    body = {"call_id": "dup-1", "phone": PHONE, "intent": "rc_transfer", "summary": "Wants RC transfer."}
    first = agent.post("/webhooks/voice/call_ended", json=body).json()
    second = agent.post("/webhooks/voice/call_ended", json=body).json()
    assert first["handoff_created"] is True and second == {"ok": True, "duplicate": True}
    assert db.query(Handoff).count() == 1
    assert db.query(Activity).filter_by(action="call_recorded").count() == 1
    # a later event for the same call with new data (recording ready) is processed
    third = agent.post("/webhooks/voice/call_ended", json={**body, "recording_url": "https://example.invalid/r.mp3"}).json()
    assert third.get("duplicate") is None and db.query(Handoff).count() == 1
    # an explicit provider event id wins over the body hash
    agent.post("/webhooks/voice/call_ended", json={"event_id": "evt-9", "call_id": "dup-2", "phone": PHONE})
    assert agent.post("/webhooks/voice/call_ended", json={"event_id": "evt-9", "call_id": "dup-2",
                                                          "phone": PHONE, "summary": "x"}).json()["duplicate"]


def test_ravi_request_pending_review_until_confirmed(agent, owner, db):
    rid = ll(agent, "Lakshmi").json()["request_id"]
    assert db.get(Request, rid).review_status == "pending_review"
    assert "New from Ravi — review" in owner.get("/today").text and "Lakshmi" in owner.get("/today").text
    owner.post(f"/requests/{rid}/confirm")
    db.expire_all()
    assert db.get(Request, rid).review_status == "confirmed"
    assert db.query(Activity).filter_by(action="request_confirmed", request_id=rid).count() == 1


def test_walk_in_from_today_is_confirmed_with_docs(owner, db):
    r = owner.post("/register/new", data={
        "back_to": "/today", "phone": "9000000321", "contact_name": "Raju", "customer_name": "Raju's son",
        "relation": "family", "service": "ll", "docs_received": ["Photo"], "total_charge": "1200", "first_payment": "500"})
    assert "New entry added" in r.text
    req = db.query(Request).one()
    assert req.review_status == "confirmed" and req.source == "owner" and req.balance_inr == 700
    assert req.customer.name == "Raju's son" and req.contact.name == "Raju"
    assert req.customer.links[0].relation == "family"
    assert {d.label: d.status for d in req.documents} == {"Photo": "received", "Address proof": "missing"}


def test_callback_priority(agent, owner, db):
    low = agent.post("/api/agent/handoff_to_owner", json={"phone": PHONE, "reason": "needs_owner"}).json()
    urgent = agent.post("/api/agent/handoff_to_owner", json={"phone": "9000000444", "reason": "angry"}).json()
    assert urgent["priority"] == "urgent" and low["priority"] == "normal"
    owner.post(f"/handoffs/{low['handoff_id']}/priority", data={"priority": "low"})
    db.expire_all()
    assert db.get(Handoff, low["handoff_id"]).priority == "low"
    page = owner.get("/today").text
    assert page.index("9000000444"[-3:]) < page.index(PHONE[-3:])  # urgent listed first


def test_customer_delete_keeps_shared_phone(db, owner):
    a = services.create_request(db, phone=PHONE, service="ll", customer_name="Ramaiah", fields={
        "full_name": "Kiran", "date_of_birth": "2000-01-01", "vehicle_class": "both", "rto_office_or_area": "U", "preferred_dates": ["x"]})
    services.create_request(db, phone=PHONE, service="ll", customer_name="Ramaiah", fields={
        "full_name": "Kavya", "date_of_birth": "2001-01-01", "vehicle_class": "both", "rto_office_or_area": "U", "preferred_dates": ["x"]})
    kiran = services.get_request(db, a["request_id"]).customer
    owner.post(f"/customers/{kiran.id}/delete", data={"confirm": "DELETE"})
    db.expire_all()
    assert [c.name for c in db.query(Customer)] == ["Kavya"]
    assert db.query(Contact).filter_by(phone=PHONE).count() == 1  # still Kavya's number
    assert db.query(RequestParty).count() == 1
    blob = "".join((x.before_json or "") + (x.after_json or "") for x in db.query(Activity))
    assert "Kiran" not in blob


def test_deleting_second_party_scrubs_other_request_and_audit(agent, owner, db):
    r = agent.post("/api/agent/create_request", json={
        "service": "rc_transfer", "phone": PHONE, "customer_name": "Suresh Kumar",
        "fields": {"vehicle_number": "TS07EK4521", "seller_name": "Suresh Kumar", "buyer_name": "Naveen Goud",
                   "buyer_phone": "9000000050", "vehicle_type": "bike", "rto_office": "Uppal"}}).json()
    req = db.get(Request, r["request_id"])
    buyer = req.party("buyer")
    owner.post(f"/customers/{buyer.id}/delete", data={"confirm": "DELETE"})
    db.expire_all()
    req = db.get(Request, r["request_id"])
    assert req is not None and req.customer.name == "Suresh Kumar"  # the seller's work stays
    blob = req.fields_json + "".join((a.before_json or "") + (a.after_json or "") for a in db.query(Activity))
    blob += "".join(m.body or "" for m in db.query(WhatsAppMessage))
    assert "Naveen" not in blob and "9000000050" not in blob
    assert db.query(Contact).filter_by(phone="+919000000050").count() == 0


def test_update_ravi_blocked_until_owner_name_set(db, monkeypatch):
    from app.config import get_settings
    from app.domain import brain
    monkeypatch.setattr(get_settings(), "owner_name", "")
    with pytest.raises(brain.PublishBlocked, match="Set your name"):
        brain.publish(db, who="x", actor="owner", note=None)


def test_agent_response_schema_has_no_money_fields(agent, db):
    """Schema-level check: the tool API's declared inputs and every key it returns are money-free."""
    from app.api import agent as agent_api
    import re
    money = re.compile(r"total|paid|balance|amount|charge|price|fee", re.I)
    for model in (agent_api.FindIn, agent_api.StatusIn, agent_api.CreateIn, agent_api.HandoffIn, agent_api.ChecklistIn):
        assert not [f for f in model.model_fields if money.search(f)]
    rid = ll(agent, "Kiran").json()["request_id"]
    out = agent.post("/api/agent/get_request_status", json={"request_id": rid}).json()
    assert not [k for k in json.dumps(out) and out if money.search(k)]
