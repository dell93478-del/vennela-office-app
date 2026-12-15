"""Regression tests for the full diagnosis sweep."""


from app.domain import register, services
from app.domain.validators import find_sensitive, redact_sensitive
from app.db.models import (
    Activity, Call, Handoff, Request, WhatsAppMessage,
)

PHONE = "+919876500001"
HUGE = "99999999999999999999"


def _entry(db, **kw):
    args = dict(phone=PHONE, contact_name="Sita", customer_name="", relation="self", service="dl", office_id=None,
                vehicle_number=None, application_number=None, total_charge=None, first_payment=None, mode="cash",
                note=None, role="owner", who="Ramesh")
    args.update(kw)
    return register.new_entry(db, **args)


def _everything(db):
    out = []
    for model in (Call, Handoff, Activity, WhatsAppMessage, Request):
        for row in db.query(model).all():
            out.append(" ".join(str(getattr(row, c.name)) for c in model.__table__.columns))
    return " ".join(out)


# ---------------------------------------------------------------- golden rule 2

def test_call_ended_never_stores_sensitive_data(agent, db):
    r = agent.post("/webhooks/voice/call_ended", json={
        "call_id": "c1", "phone": PHONE, "intent": "rc_transfer",
        "summary": "Aadhaar 2345 6789 0123 and PAN abcde1234f", "next_step": "card 4111 1111 1111 1111",
        "transcript": [{"role": "user", "text": "my OTP is 482913"},
                       {"role": "user", "text": "pay to ravi.k@okaxis"},
                       {"role": "user", "text": "2 3 4 5 6 7 8 9 0 1 2 3"}],
        "extracted": {"aadhaar_number": 234567890123, "note": "2345-6789-0123"}})
    assert r.status_code == 200
    stored = _everything(db)
    for secret in ("6789 0123", "2345-6789-0123", "234567890123", "abcde1234f", "4111 1111", "482913", "ravi.k@okaxis",
                   "2 3 4 5 6 7"):
        assert secret not in stored, secret


def test_redaction_keeps_ordinary_text():
    text = "Call 9876543210 or +91 98765 43210 about TS09EA1234 on 2026-12-05, app 123456"
    assert redact_sensitive(text) == text
    assert redact_sensitive(None) is None


def test_handoff_reason_is_scrubbed_and_short(agent, db):
    r = agent.post("/api/agent/handoff_to_owner",
                   json={"phone": PHONE, "reason": "caller gave aadhaar 2345 6789 0123 " + "x" * 80})
    assert r.status_code == 200
    h = db.query(Handoff).one()
    assert "6789" not in h.reason and len(h.reason) <= 50
    assert "6789 0123" not in _everything(db)


def test_spaced_digits_are_sensitive():
    assert find_sensitive("2 3 4 5 6 7 8 9 0 1 2 3")


# ---------------------------------------------------------------- pages

def test_history_shows_when_newest_request_is_closed(owner, db):
    first = _entry(db)
    second = _entry(db, service="insurance")
    services.change_stage(db, second, "cancelled")
    page = owner.get(f"/customers/{first.customer_id}").text
    assert 'id="history"' in page


def test_register_search_survives_an_action(owner, db):
    req = _entry(db)
    r = owner.post(f"/register/{req.id}/total", data={"amount": "100"}, follow_redirects=False,
                   headers={"referer": "http://testserver/register?q=Sita+K%26Co&edit=1"})
    assert "q=Sita+K%26Co" in r.headers["location"]
