"""Doc 05 scenarios 1–14 (what Ravi's platform sends) + the 'no money to Ravi' golden rule."""
import json
import re
from datetime import datetime, timedelta

from app.db.models import Activity, Customer, Handoff, Payment, Request, WhatsAppMessage
from app.domain import register, services
from app.timeutil import local_now, local_to_utc, utcnow

PHONE = "+919812345678"


def future(days=10):
    return (local_now() + timedelta(days=days)).date().isoformat()


LL = {"full_name": "Lakshmi Devi", "date_of_birth": "2004-06-15", "rto_office_or_area": "Uppal",
      "vehicle_class": "two wheeler", "preferred_dates": [future()]}
DL = {"full_name": "Venkatesh", "ll_application_number": "4512/2026", "date_of_birth": "1999-01-20",
      "vehicle_class": "car", "preferred_dates": [future(40)]}


def create(agent, service="ll", fields=None, **extra):
    body = {"service": service, "phone": PHONE, "customer_name": "Lakshmi Devi", "language": "te",
            "fields": LL if fields is None else fields, **extra}
    return agent.post("/api/agent/create_request", json=body)


def status(agent, rid):
    return agent.post("/api/agent/get_request_status", json={"request_id": rid}).json()


# 14
def test_wrong_or_missing_secret_is_401(client):
    assert client.post("/api/agent/find_customer_requests", json={"phone": PHONE}).status_code == 401
    assert client.post("/api/agent/find_customer_requests", json={"phone": PHONE},
                       headers={"X-Tool-Secret": "nope"}).status_code == 401
    assert client.post("/api/agent/find_customer_requests?secret=test-tool-secret", json={}).status_code == 401
    assert client.post("/api/agent/find_customer_requests", json={"phone": PHONE},
                       headers={"X-Agent-Secret": "test-tool-secret"}).status_code == 200


# 1
def test_new_ll_all_fields_creates_request_and_two_whatsapps(agent, db):
    r = create(agent)
    assert r.status_code == 200, r.text
    out = r.json()
    req = db.get(Request, out["request_id"])
    assert req.stage == "received" and req.source == "ravi" and req.fields["vehicle_class"] == "two_wheeler"
    assert {m.template for m in db.query(WhatsAppMessage)} == {"request_received", "owner_new_request"}
    assert [d.label for d in req.documents] == ["Photo", "Address proof"]  # checklist from Ravi's Brain
    assert db.query(Activity).filter_by(action="request_created", request_id=req.id, actor="ravi").count() == 1


# 2
def test_missing_fields_is_400_and_nothing_stored(agent, db):
    r = create(agent, "rc_transfer", {"vehicle_number": "TS 09 EA 1234"})
    assert r.status_code == 400
    assert {"seller_name", "buyer_phone"} <= set(r.json()["missing_fields"])
    assert db.query(Request).count() == 0 and db.query(WhatsAppMessage).count() == 0


# 3
def test_rc_vehicle_number_normalised(agent, db):
    r = create(agent, "rc_transfer", {"vehicle_number": "ts 09 ea १२३४", "seller_name": "A", "buyer_name": "B",
                                      "buyer_phone": "98480 22338", "vehicle_type": "bike", "rto_office": "Uppal"})
    req = db.get(Request, r.json()["request_id"])
    assert req.vehicle_number == "TS09EA1234" and req.fields["buyer_phone"] == "+919848022338"


# 4
def test_sensitive_values_stripped_never_stored_or_logged(agent, db, caplog):
    secret_values = ["2345 6789 0123", "ABCDE1234F", "482913"]
    r = create(agent, fields={**LL, "aadhaar": secret_values[0], "id_note": "PAN " + secret_values[1],
                              "notes": "OTP is " + secret_values[2]})
    assert r.status_code == 200
    out = r.json()
    assert set(out["removed_fields"]) == {"aadhaar", "id_note", "notes"}
    req = db.get(Request, out["request_id"])
    stored = req.fields_json + "".join((a.after_json or "") for a in db.query(Activity))
    stored += "".join(m.body or "" for m in db.query(WhatsAppMessage)) + caplog.text
    for v in secret_values:
        assert v not in stored


# 5
def test_status_slot_booked_returns_date_time_place(agent, db):
    rid = create(agent).json()["request_id"]
    slot = local_to_utc(datetime.combine((local_now() + timedelta(days=5)).date(), datetime.min.time()) + timedelta(hours=10, minutes=30))
    services.change_stage(db, db.get(Request, rid), "slot_booked", slot_datetime=slot, slot_place="Uppal RTA")
    out = status(agent, rid)
    assert out["slot"]["time"] == "10:30 AM" and out["slot"]["place"] == "Uppal RTA"
    assert "Uppal RTA" in out["say_hint"] and out["should_handoff"] is False


# 6
def test_status_dispatched_returns_tracking_last4_only(agent, db):
    rid = create(agent, "dl", DL).json()["request_id"]
    services.change_stage(db, db.get(Request, rid), "dispatched", tracking_number="EK123456789IN")
    out = status(agent, rid)
    assert out["tracking_last4"] == "89IN" and "EK123456789IN" not in json.dumps(out)
    assert out["timeline_hint"] == "7 to 10 days" and "7 to 10 days" in out["say_hint"]


# 7
def test_status_stale_means_should_handoff(agent, db):
    rid = create(agent).json()["request_id"]
    req = db.get(Request, rid)
    req.stage_updated_at = utcnow() - timedelta(days=20)
    db.commit()
    out = status(agent, rid)
    assert out["is_stale"] and out["should_handoff"] and "don't have the latest update" in out["say_hint"]


def test_status_without_timeline_does_not_invent_one(agent, db):
    rid = create(agent, "dl", DL).json()["request_id"]
    services.change_stage(db, db.get(Request, rid), "approved")
    out = status(agent, rid)
    assert out["timeline_hint"] is None and "usually" not in out["say_hint"]


# 8 + golden rule 1
MONEY_KEY = re.compile(r"total|paid|balance|amount|charge|price|fee", re.I)


def _walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_keys(v)


def test_no_money_in_any_agent_response(agent, db):
    rid = create(agent, "dl", DL).json()["request_id"]
    req = db.get(Request, rid)
    register.set_total(db, req, 2500, role="owner", who="Ramesh")
    register.add_payment(db, req, 1000, "cash", role="owner", who="Ramesh")
    req.challan_amount_inr = 700
    db.commit()
    register.card_received(db, req, role="owner", who="Ramesh")
    responses = [
        agent.post("/api/agent/find_customer_requests", json={"phone": PHONE}).json(),
        status(agent, rid),
        agent.post("/api/agent/get_document_checklist", json={"service": "dl"}).json(),
        agent.post("/api/agent/handoff_to_owner", json={"phone": PHONE, "reason": "needs_owner", "request_id": rid}).json(),
        agent.post("/api/agent/update_request_fields", json={"request_id": rid, "fields": {"father_name": "K"}}).json(),
        create(agent, "challan", {"vehicle_number": "TS08HB7781"}).json(),
    ]
    st = responses[1]
    assert st["card_status"] == "at_office" and "arrived at our office" in st["say_hint"]
    for resp in responses:
        text = json.dumps(resp, ensure_ascii=False)
        assert not [k for k in _walk_keys(resp) if MONEY_KEY.search(k)], text
        assert "₹" not in text and "rupee" not in text.lower() and "1500" not in text and "2500" not in text


# 9
def test_caller_with_two_open_requests_gets_both(agent):
    create(agent)
    create(agent, "challan", {"vehicle_number": "TS08HB7781"})
    out = agent.post("/api/agent/find_customer_requests", json={"phone": "98123 45678"}).json()
    assert len(out["requests"]) == 2 and "Which one" in out["say_hint"]
    assert out["customer"] == {"name": "Lakshmi Devi", "language": "te"}


# 10
def test_unknown_caller_then_lookup_by_vehicle(agent):
    create(agent, "challan", {"vehicle_number": "TS08HB7781"})
    out = agent.post("/api/agent/find_customer_requests", json={"phone": "+919000011111"}).json()
    assert out["customer"] is None and out["requests"] == []
    out = agent.post("/api/agent/find_customer_requests", json={"vehicle_number": "ts08 hb 7781"}).json()
    assert len(out["requests"]) == 1


# 11
def test_urgent_handoff_creates_row_and_two_whatsapps(agent, db):
    out = agent.post("/api/agent/handoff_to_owner", json={"phone": PHONE, "reason": "angry", "note": "upset",
                                                          "call_id": "c-11"}).json()
    assert out["urgent"] is True and "Ramesh will call you back" in out["say_hint"] and out["callback_promise"]
    h = db.query(Handoff).one()
    assert h.status == "open" and h.call_id
    assert {m.template for m in db.query(WhatsAppMessage)} == {"owner_handoff", "callback_promise"}


def test_handoff_urgent_when_slot_within_48h(agent, db):
    rid = create(agent).json()["request_id"]
    services.change_stage(db, db.get(Request, rid), "slot_booked", slot_datetime=utcnow() + timedelta(hours=20), slot_place="Uppal")
    out = agent.post("/api/agent/handoff_to_owner", json={"phone": PHONE, "reason": "status_unknown", "request_id": rid}).json()
    assert out["urgent"] is True


# 12
def test_call_ended_generic_json_stored_and_linked(agent, db):
    create(agent)
    out = agent.post("/webhooks/voice/call_ended", json={
        "call_id": "abc-1", "from_number": "9812345678", "duration": 95, "language": "te-IN", "intent": "status",
        "outcome": "status_answered", "summary": "Asked about licence.", "next_step": "Nothing.",
        "transcript": [{"role": "assistant", "content": "Namaskaram"}, {"role": "user", "content": "Naa licence?", "en": "My licence?"}]}).json()
    from app.db.models import Call
    call = db.get(Call, out["call_id"])
    assert call.customer_id == db.query(Customer).one().id and call.language == "te" and call.duration_s == 95
    assert [t["speaker"] for t in call.transcript] == ["ravi", "caller"] and call.transcript[1]["en"] == "My licence?"
    assert out["handoff_created"] is False


# 13
def test_call_ended_with_new_need_but_no_request_creates_handoff(agent, db):
    out = agent.post("/webhooks/voice/call_ended", json={"call_id": "abc-2", "phone": PHONE, "intent": "rc_transfer",
                                                          "summary": "Wants RC transfer, call dropped."}).json()
    assert out["handoff_created"] is True
    assert db.query(Handoff).one().reason == "request_not_captured"


def test_call_ended_with_request_on_call_no_handoff(agent, db):
    create(agent, "challan", {"vehicle_number": "TS08HB7781"}, call_id="abc-3")
    out = agent.post("/webhooks/voice/call_ended", json={"call_id": "abc-3", "phone": PHONE, "intent": "challan"}).json()
    assert out["handoff_created"] is False and db.query(Handoff).count() == 0
    assert db.query(Request).one().source_call_id == out["call_id"]


def test_webhook_query_secret_allowed_only_there(client):
    assert client.post("/webhooks/voice/call_ended?secret=test-tool-secret", json={"call_id": "q"}).status_code == 200


def test_ravi_cannot_change_stage_or_money(agent, db):
    rid = create(agent).json()["request_id"]
    for f in ({"stage": "approved"}, {"slot_datetime": "2026-12-01"}, {"challan_amount_inr": 5}):
        assert agent.post("/api/agent/update_request_fields", json={"request_id": rid, "fields": f}).json()["ok"] is False
    db.expire_all()
    assert db.get(Request, rid).stage == "received"


def test_duplicate_create_is_idempotent(agent, db):
    a, b = create(agent).json(), create(agent).json()
    assert a["request_id"] == b["request_id"] and b.get("duplicate") and db.query(Request).count() == 1


def test_dl_with_recent_ll_explains_wait(agent):
    ll = (local_now() - timedelta(days=10)).date().isoformat()
    out = create(agent, "dl", {**DL, "ll_issue_date": ll}).json()
    assert out["dl_wait"]["min_days_after_ll"] == 30 and "30 days" in out["say_hint"]


def test_tool_args_wrapped_by_platform(agent):
    out = agent.post("/api/agent/get_document_checklist", json={"args": {"service": "ll"}}).json()
    assert out["documents"] == ["Photo", "Address proof"]
    out = agent.post("/api/agent/get_document_checklist", json={"arguments": "{\"service\": \"ll\"}"}).json()
    assert out["documents"] == ["Photo", "Address proof"]


__all__ = ["Payment"]
