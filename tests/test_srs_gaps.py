"""SRS gaps: edit customer, owner-created callbacks, add/remove checklist documents."""
from app.db.base import new_session
from app.db.models import Activity, Customer, Document, Handoff
from app.domain import services
from tests.test_office import PHONE, make


def test_owner_edits_customer(owner, db):
    req = make(db)
    cid = req.customer_id
    r = owner.post(f"/customers/{cid}/edit", data={"name": "Venkatesh Rao", "language": "hi", "notes": "Prefers evening calls"})
    assert r.status_code == 200
    s = new_session()
    c = s.get(Customer, cid)
    assert c.name == "Venkatesh Rao" and c.notes == "Prefers evening calls" and c.preferred_language == "hi"
    a = s.query(Activity).filter_by(action="customer_updated", customer_id=cid).one()
    assert a.before["name"] == "Venkatesh" and a.after["preferred_language"] == "hi"
    # empty name is refused and nothing changes
    owner.post(f"/customers/{cid}/edit", data={"name": "  ", "language": "te", "notes": ""})
    s2 = new_session()
    assert s2.get(Customer, cid).name == "Venkatesh Rao"


def test_owner_adds_callback_from_today_and_customer(owner, db):
    req = make(db)
    owner.post("/handoffs/new", data={"phone": "98765 43210", "name": "Suresh", "note": "Asked about fitness", "priority": "urgent"})
    owner.post(f"/customers/{req.customer_id}/callback", data={"note": "Confirm slot", "priority": "low"})
    owner.post("/handoffs/new", data={"phone": "123", "note": "bad number"})  # refused
    s = new_session()
    hs = s.query(Handoff).order_by(Handoff.id).all()
    assert [(h.priority, h.reason) for h in hs] == [("urgent", "owner_added"), ("low", "owner_added")]
    assert hs[1].customer_id == req.customer_id and hs[1].contact.phone == PHONE
    assert s.query(Activity).filter_by(action="handoff_created").count() == 2
    page = owner.get("/today").text
    assert "Asked about fitness" in page and "Confirm slot" in page
    owner.post(f"/handoffs/{hs[0].id}/done")
    assert new_session().get(Handoff, hs[0].id).status == "done"


def test_add_and_remove_checklist_document(owner, db):
    req = make(db)
    before = len(req.documents)
    owner.post(f"/requests/{req.id}/documents/add", data={"label": "Old DL copy"})
    owner.post(f"/requests/{req.id}/documents/add", data={"label": "old dl copy"})  # duplicate refused
    s = new_session()
    docs = s.query(Document).filter_by(request_id=req.id).all()
    assert len(docs) == before + 1
    added = next(d for d in docs if d.label == "Old DL copy")
    owner.post(f"/documents/{added.id}/remove")
    assert new_session().get(Document, added.id) is None
    s = new_session()
    assert s.query(Activity).filter_by(action="document_unrequired", request_id=req.id).count() == 1
    # a received document cannot be removed
    other = s.query(Document).filter_by(request_id=req.id).first()
    other.status = "received"
    s.commit()
    owner.post(f"/documents/{other.id}/remove")
    assert new_session().get(Document, other.id) is not None


def test_saving_unchanged_customer_logs_nothing(db):
    req = make(db)
    c = db.get(Customer, req.customer_id)
    assert services.update_customer(db, c, name="Venkatesh", language="te", notes="", actor="owner", who="x") is True
    assert services.update_customer(db, c, name="Venkatesh", language="te", notes="", actor="owner", who="x") is False
    assert db.query(Activity).filter_by(action="customer_updated").count() == 1


def test_search_by_ids_opens_full_customer_page(owner, db):
    from app.db.models import Call, Contact

    req = make(db)  # DL with LL application number 4512/2026
    req.vehicle_number, req.tracking_number = "TS07EK4521", "EM123456789IN"
    contact = db.query(Contact).filter_by(phone=PHONE).one()
    db.add(Call(contact_id=contact.id, from_phone=PHONE, summary="Asked about DL slot", duration_s=95,
                recording_url="https://example.com/rec.mp3", transcript_json='[{"speaker": "caller", "text": "DL slot?"}]'))
    db.commit()
    for term in ["Venkat", "4512/2026", "ts07 ek 4521", "EM123456789IN", "98123 45678"]:
        r = owner.get("/customers", params={"q": term}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/customers/{req.customer_id}", term
    assert owner.get("/customers", params={"q": "ZZ99"}).status_code == 200  # no match: list page
    page = owner.get(f"/customers/{req.customer_id}").text
    assert "Asked about DL slot" in page and f'src="/recordings/' in page and "DL slot?" in page


def test_register_cards_filter_and_search(owner, db):
    from app.domain import register
    from tests.test_office import office

    o = office(db)
    req = make(db, office=o)
    register.set_total(db, req, 1000, role="owner", who="x") if hasattr(register, "set_total") else None
    for params in [{"card": "hold"}, {"card": "ready"}, {"card": "at_office", "kind": "rc"}, {"payment": "owing"},
                   {"q": "Venkat"}, {"q": "4512/2026"}, {"q": "98123 45678"}, {"office": str(o.id), "q": "nobody"}]:
        assert owner.get("/register", params=params).status_code == 200, params
    page = owner.get("/register", params={"q": "4512/2026"}).text
    assert "Venkatesh" in page
    assert "Venkatesh" not in owner.get("/register", params={"q": "zzzz"}).text.split('id="list"')[1]


def test_telangana_offices_added_once(db):
    from app.db.models import RtoOffice
    from app.domain.telangana_offices import OFFICES, ensure_telangana_offices

    db.add(RtoOffice(name="Uppal", code="TS08"))
    db.commit()
    n = ensure_telangana_offices(db)
    assert n == len(OFFICES) - 1  # "Rangareddy East (Uppal)" already there as Uppal
    assert ensure_telangana_offices(db) == 0
    assert db.query(RtoOffice).filter(RtoOffice.name.like("%Adilabad%")).one().code == "TS01"


def test_edit_switch_off_and_on_office(owner, db):
    from app.db.models import RtoOffice
    from tests.test_office import office

    o = office(db)
    assert f'action="/offices/{o.id}"' in owner.get("/register", params={"office": o.id}).text
    owner.post(f"/offices/{o.id}", data={"name": "Uppal Kalan", "code": "ts08", "active": "off"})
    s = new_session(); x = s.get(RtoOffice, o.id)
    assert (x.name, x.code, x.active) == ("Uppal Kalan", "TS08", False)
    assert "Switch on" in owner.get("/register").text
    owner.post(f"/offices/{o.id}", data={"name": "Uppal Kalan", "code": "TS08", "active": "on"})
    assert new_session().get(RtoOffice, o.id).active is True


def test_missing_form_value_shows_message_not_raw_error(owner, db):
    req = make(db)
    r = owner.post(f"/register/{req.id}/payment", data={}, headers={"referer": "http://testserver/register"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/register"
    assert "Please fill in every box" in owner.get("/register").text
    assert owner.post("/api/agent/get_request_status", json={}).status_code in (401, 422)  # API keeps JSON errors


def test_resend_old_message_without_params_does_not_crash(owner, db):
    from app.db.models import WhatsAppMessage

    m = WhatsAppMessage(direction="out", phone=PHONE, template="request_received", params_json="[]", body="x", status="sent")
    db.add(m); db.commit()
    r = owner.post(f"/whatsapp/{m.id}/resend", headers={"referer": "http://testserver/today"}, follow_redirects=False)
    assert r.status_code == 303


def test_today_search_escapes_text(owner):
    r = owner.get("/today", params={"q": "A&B #1 +91"}, follow_redirects=False)
    assert r.headers["location"] == "/customers?q=A%26B+%231+%2B91"
