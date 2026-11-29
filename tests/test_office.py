"""Doc 05 scenarios 15–22 + office-app pages, roles and the activity log."""
import io
from datetime import datetime, timedelta

import pytest

from app.db.models import Activity, BrainVersion, Customer, Document, Notice, Payment, Request, RtoOffice, WhatsAppMessage
from app.domain import brain, documents, register, services
from app.domain.business import get_biz
from app.domain.stages import HoldError, PermissionDenied, StageError
from app.messaging.triggers import send_slot_reminders, tomorrow_local
from app.timeutil import local_now, local_to_utc, utcnow

PHONE = "+919812345678"


def make(db, service="dl", fields=None, office=None):
    fields = fields or {"full_name": "Venkatesh", "ll_application_number": "4512/2026", "date_of_birth": "1999-01-20",
                        "vehicle_class": "car", "preferred_dates": ["any day"]}
    out = services.create_request(db, phone=PHONE, service=service, fields=fields, customer_name="Venkatesh")
    req = services.get_request(db, out["request_id"])
    if office:
        req.rto_office_id = office.id
        db.commit()
    return req


def office(db, name="Uppal"):
    return register.add_office(db, name, None, role="owner", who="Ramesh")


# 15
def test_owner_sets_slot_booked_sends_confirmation(db):
    req = make(db)
    with pytest.raises(StageError):
        services.change_stage(db, req, "slot_booked")  # needs date + place
    services.change_stage(db, req, "slot_booked", slot_datetime=utcnow() + timedelta(days=3), slot_place="Uppal RTA", who="Ramesh")
    msg = db.query(WhatsAppMessage).filter_by(template="slot_confirmed").one()
    assert "Uppal RTA" in msg.body and msg.status == "sent"
    assert req.card_status == "applied"
    a = db.query(Activity).filter_by(action="stage_changed", request_id=req.id).one()
    assert a.before["stage"] == "received" and a.after["stage"] == "slot_booked" and a.actor_name == "Ramesh"


def test_ravi_cannot_change_stage(db):
    with pytest.raises(PermissionDenied):
        services.change_stage(db, make(db), "approved", actor="ravi")


# 16
def test_reminders_only_for_tomorrow_and_once(db):
    a, b = make(db), make(db, "ll", {"full_name": "Anil", "date_of_birth": "2000-01-01", "vehicle_class": "both",
                                     "rto_office_or_area": "Uppal", "preferred_dates": ["soon"]})
    slot = local_to_utc(datetime.combine(tomorrow_local(), datetime.min.time()) + timedelta(hours=11))
    services.change_stage(db, a, "slot_booked", slot_datetime=slot, slot_place="Uppal RTA")
    services.change_stage(db, b, "slot_booked", slot_datetime=slot + timedelta(days=3), slot_place="Uppal RTA")
    assert send_slot_reminders(db, get_biz(db), tomorrow_local()) == 1
    assert send_slot_reminders(db, get_biz(db), tomorrow_local()) == 0
    assert "11:00 AM" in db.query(WhatsAppMessage).filter_by(template="slot_reminder").one().body


# 17
def test_hand_over_refused_while_balance_due(db):
    req = make(db)
    register.set_total(db, req, 2500, role="owner", who="Ramesh")
    register.add_payment(db, req, 1000, "cash", role="owner", who="Ramesh")
    register.card_received(db, req, role="owner", who="Ramesh")
    assert register.on_hold(req)
    with pytest.raises(HoldError, match="₹1,500 balance"):
        register.hand_over(db, req, role="owner", who="Ramesh")
    register.pay_in_full(db, req, "upi", role="owner", who="Ramesh")
    register.hand_over(db, req, role="owner", who="Ramesh")
    assert req.card_status == "handed_over" and req.stage == "delivered" and req.done_at


def test_hand_over_409_through_the_app(owner, db):
    req = make(db)
    register.set_total(db, req, 2500, role="owner", who="Ramesh")
    register.card_received(db, req, role="owner", who="Ramesh")
    r = owner.post(f"/register/{req.id}/hand_over")
    assert r.status_code == 409 and "Keep the card" in r.text
    db.expire_all()
    assert db.get(Request, req.id).card_status == "at_office"


# 18
def test_payments_balance_and_status(db):
    req = make(db)
    assert register.payment_status(req) == "no_charge"
    register.set_total(db, req, 3500, role="owner", who="Ramesh")
    assert register.payment_status(req) == "not_paid" and req.balance_inr == 3500
    register.add_payment(db, req, 2000, "cash", role="owner", who="Ramesh")
    assert register.payment_status(req) == "part_paid" and req.paid_inr == 2000 and req.balance_inr == 1500
    with pytest.raises(StageError):
        register.add_payment(db, req, 5000, "cash", role="owner", who="Ramesh")  # more than balance
    register.add_payment(db, req, 1500, "upi", role="owner", who="Ramesh")
    assert register.payment_status(req) == "fully_paid" and req.balance_inr == 0
    assert register.inr(123456) == "₹1,23,456"


def test_builder_cannot_touch_money(db):
    req = make(db)
    with pytest.raises(PermissionDenied):
        register.set_total(db, req, 100, role="builder", who="Dell")
    with pytest.raises(PermissionDenied):
        register.add_payment(db, req, 100, "cash", role="builder", who="Dell")


# 19
def test_office_summary_counts(db):
    up, ko = office(db, "Uppal"), office(db, "Kondapur")
    rc = make(db, "rc_transfer", {"vehicle_number": "TS07EK4521", "seller_name": "A", "buyer_name": "B",
                                  "buyer_phone": "9000000050", "vehicle_type": "bike", "rto_office": "Uppal"}, office=up)
    lic = make(db, office=up)
    other = make(db, "dl", {"full_name": "Other", "ll_application_number": "9999/2026", "date_of_birth": "1999-01-20",
                            "vehicle_class": "car", "preferred_dates": ["any day"]}, office=ko)
    for r, total, paid in ((rc, 3800, 1500), (lic, 2500, 2500), (other, 1200, 0)):
        register.set_total(db, r, total, role="owner", who="Ramesh")
        if paid:
            register.add_payment(db, r, paid, "cash", role="owner", who="Ramesh")
        register.card_received(db, r, role="owner", who="Ramesh")
    s = register.summary(db, up.id)
    assert (s["at_office"], s["at_office_rc"], s["at_office_licence"], s["ready"], s["hold"]) == (2, 1, 1, 1, 1)
    assert s["balance_total"] == 2300 and s["owing_customers"] == 1
    assert register.summary(db, None)["balance_total"] == 3500
    assert len(register.rows(db, register.Filters(office_id=up.id, kind="rc"))) == 1
    assert len(register.rows(db, register.Filters(payment="fully_paid"))) == 1


def test_card_ready_whatsapp_and_switch_off(db, owner):
    req = make(db)
    register.card_received(db, req, role="owner", who="Ramesh")
    assert db.query(WhatsAppMessage).filter_by(template="card_ready").count() == 1
    owner.post("/settings", data={"business_name": "Vennela Associates", "owner_name": "Ramesh",
                                  "working_hours": "00:00-23:59", "default_language": "te", "card_ready_auto": "off"})
    req2 = make(db, "ll", {"full_name": "A", "date_of_birth": "2000-01-01", "vehicle_class": "both",
                           "rto_office_or_area": "Uppal", "preferred_dates": ["x"]})
    register.card_received(db, req2, role="owner", who="Ramesh")
    assert db.query(WhatsAppMessage).filter_by(template="card_ready").count() == 1


# 20
def test_brain_publish_versions_notices_and_locked_rules(db):
    today = local_now().date()
    db.add(Notice(text_en="RTO server slow this week", active_from=today - timedelta(days=1), active_until=today + timedelta(days=5)))
    db.add(Notice(text_en="Old notice", active_from=today - timedelta(days=30), active_until=today - timedelta(days=10)))
    db.commit()
    before = db.query(BrainVersion).count()
    v = brain.publish(db, who="Ramesh", actor="owner", note="notice")
    assert db.query(BrainVersion).count() == before + 1 and v.version == before + 1
    assert "RTO server slow this week" in v.prompt_text and "Old notice" not in v.prompt_text
    for rule in ("Never ask for or accept an OTP", "Never take payment", "AI assistant", "recorded"):
        assert rule in v.prompt_text
    assert v.push_result == "manual_required"


def test_brain_publish_blocked_by_placeholder_or_missing_disclosure(db):
    d = brain.get_draft(db)
    d["services"]["dl"]["typical_time"] = "[X weeks]"
    brain.save_draft(db, d, actor="owner", who="Ramesh", what="service:dl")
    with pytest.raises(brain.PublishBlocked, match=r"\[X weeks\]"):
        brain.publish(db, who="Ramesh", actor="owner", note=None)
    d["services"]["dl"]["typical_time"] = ""
    d["greeting"]["en"] = "Hello, how can I help?"
    brain.save_draft(db, d, actor="owner", who="Ramesh", what="greeting")
    with pytest.raises(brain.PublishBlocked, match="AI assistant"):
        brain.publish(db, who="Ramesh", actor="owner", note=None)


def test_agent_reads_published_brain_not_draft(agent, db):
    d = brain.get_draft(db)
    d["services"]["ll"]["documents"] = ["Draft only document"]
    brain.save_draft(db, d, actor="owner", who="Ramesh", what="service:ll")
    assert agent.post("/api/agent/get_document_checklist", json={"service": "ll"}).json()["documents"] == ["Photo", "Address proof"]
    brain.publish(db, who="Ramesh", actor="owner", note="docs")
    assert agent.post("/api/agent/get_document_checklist", json={"service": "ll"}).json()["documents"] == ["Draft only document"]


# 21
def test_scan_upload_encrypted_and_auto_deleted(db, owner):
    req = make(db, "ll", {"full_name": "A", "date_of_birth": "2000-01-01", "vehicle_class": "both",
                          "rto_office_or_area": "Uppal", "preferred_dates": ["x"]})
    doc_id = req.documents[0].id
    data = b"%PDF-1.4 secret scan content"
    r = owner.post(f"/requests/{req.id}/documents", data={"document_id": str(doc_id)},
                   files={"file": ("photo.pdf", io.BytesIO(data), "application/pdf")})
    assert r.status_code == 200 and "uploaded" in r.text
    db.expire_all()
    doc = db.get(Document, doc_id)
    from app.config import get_settings
    raw = (get_settings().storage_dir / doc.file_path).read_bytes()
    assert b"secret scan" not in raw and doc.status == "received"
    assert owner.get(f"/documents/{doc_id}/file").content == data
    assert db.query(Activity).filter_by(action="document_viewed", entity_id=doc_id).count() == 1
    # job done → delete_after set; after the date the job deletes the file but keeps the row
    services.change_stage(db, db.get(Request, req.id), "cancelled")
    db.expire_all()
    doc = db.get(Document, doc_id)
    assert doc.delete_after is not None
    assert documents.delete_expired(db, now=doc.delete_after + timedelta(seconds=1)) == 1
    db.expire_all()
    doc = db.get(Document, doc_id)
    assert doc.status == "deleted" and doc.file_path is None


def test_logged_out_cannot_view_scan(client):
    assert client.get("/documents/1/file", follow_redirects=False).status_code == 303


def test_upload_rejects_wrong_type(db, owner):
    req = make(db)
    r = owner.post(f"/requests/{req.id}/documents", files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/x-msdownload")})
    assert "Only photos" in r.text


# 22
def test_customer_delete_keeps_audit_without_pii(db, owner, builder):
    req = make(db)
    register.set_total(db, req, 900, role="owner", who="Ramesh")
    register.add_payment(db, req, 900, "cash", role="owner", who="Ramesh")
    cid = req.customer_id
    r = builder.post(f"/customers/{cid}/delete", data={"confirm": "DELETE"})
    assert "Only the owner" in r.text and db.query(Customer).count() == 1
    owner.post(f"/customers/{cid}/delete", data={"confirm": "DELETE"})
    db.expire_all()
    assert db.query(Customer).count() == 0 and db.query(Request).count() == 0 and db.query(Payment).count() == 0
    acts = db.query(Activity).all()
    assert any(a.action == "customer_deleted" for a in acts)
    blob = "".join((a.before_json or "") + (a.after_json or "") for a in acts)
    assert "Venkatesh" not in blob and "98123" not in blob and "4512/2026" not in blob


# pages
def test_login_required_and_pages_render(client, owner, db):
    assert client.get("/today", follow_redirects=False).status_code in (200, 303)
    up = office(db)
    req = make(db, office=up)
    register.set_total(db, req, 2500, role="owner", who="Ramesh")
    services.handoff_to_owner(db, phone=PHONE, reason="angry", note="upset", request_id=req.id)
    v = db.query(BrainVersion).first()
    for url in ["/today", "/brain", "/brain?svc=dl", f"/brain/versions/{v.id}", "/customers", "/customers?q=Venk",
                f"/customers/{req.customer_id}", "/calls", "/register", f"/register?office={up.id}&sel={req.id}",
                "/register?kind=rc&card=at_office&payment=not_paid", "/settings"]:
        r = owner.get(url)
        assert r.status_code == 200, url
    assert "Urgent" in owner.get("/today").text
    assert "Venkatesh" in owner.get("/register/export.csv").text


def test_logged_out_redirects(client):
    for url in ("/today", "/register", "/brain", "/customers", "/calls"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_wrong_password_rejected(client):
    client.post("/login", data={"email": "owner@test.local", "password": "nope"})
    assert client.get("/today", follow_redirects=False).status_code == 303


def test_mark_called_resolves_and_logs(owner, db):
    h = services.handoff_to_owner(db, phone=PHONE, reason="asked_for_owner")
    owner.post(f"/handoffs/{h['handoff_id']}/done")
    db.expire_all()
    from app.db.models import Handoff
    assert db.get(Handoff, h["handoff_id"]).status == "done"
    assert db.query(Activity).filter_by(action="handoff_resolved").one().actor == "owner"


def test_walk_in_entry_and_owner_only_payment(owner, builder, db):
    up = office(db)
    r = owner.post("/register/new", data={"name": "Walk In", "phone": "9000000123", "service": "rc_transfer",
                                          "office_id": str(up.id), "vehicle_number": "TS07 AB 1234",
                                          "total_charge": "3,500", "first_payment": "1000", "mode": "cash"})
    assert r.status_code == 200 and "New entry added" in r.text
    req = db.query(Request).one()
    assert req.source == "owner" and req.vehicle_number == "TS07AB1234" and req.balance_inr == 2500
    r = builder.post(f"/register/{req.id}/payment", data={"amount": "500", "mode": "cash"})
    assert "Only the owner" in r.text
    db.expire_all()
    assert db.get(Request, req.id).paid_inr == 1000


def test_brain_edit_and_publish_through_app(owner, db):
    r = owner.post("/brain/service/dl", data={"documents": "Valid LL\nForm 1", "typical_time": "3 to 4 weeks",
                                              "process": "We book your test.", "time_dispatched": "7 to 10 days",
                                              "stale_approved": "30"})
    assert "saved" in r.text
    r = owner.post("/brain/publish", data={"note": "DL docs"})
    assert "Saved as version" in r.text and "Copy prompt" in r.text
    assert brain.documents_for(db, "dl") == ["Valid LL", "Form 1"]


def test_stage_move_from_customer_page(owner, db):
    req = make(db)
    when = (local_now() + timedelta(days=3)).strftime("%Y-%m-%dT10:30")
    r = owner.post(f"/requests/{req.id}/stage", data={"stage": "slot_booked", "slot_datetime": when, "slot_place": "Uppal RTA"})
    assert "WhatsApp sent" in r.text
    r = owner.post(f"/requests/{req.id}/stage", data={"stage": "dispatched"})
    assert "needs the tracking number" in r.text


__all__ = ["RtoOffice"]
