"""Fill an EMPTY database with demo data like the mockup: 3 RTO offices, ~12 customers, requests
in every stage, payments in every state, calls, callbacks — plus an owner and a builder login.

All phone numbers are fake (+91 90000 000xx). Logins are written to demo_logins.txt next to the
database (data/ is gitignored), never printed.   Usage:  python scripts/seed_demo.py"""
import json
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db.base import new_session  # noqa: E402
from app.db.migrate import upgrade_to_head  # noqa: E402
from app.db.models import (  # noqa: E402
    Call, Contact, ContactCustomer, Customer, Handoff, Payment, Request, RequestParty, RtoOffice, User, WhatsAppMessage,
)
from app.domain import activity, brain, documents  # noqa: E402
from app.domain.business import save_biz  # noqa: E402
from app.domain.stages import ensure_service_types, is_terminal  # noqa: E402
from app.timeutil import local_now, local_to_utc, utcnow  # noqa: E402
from app.web.auth import create_user  # noqa: E402

NOW = utcnow()


def ago(days: float, hour: int | None = None) -> datetime:
    if hour is None:
        return NOW - timedelta(days=days)
    local = (local_now() - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return local_to_utc(local.replace(tzinfo=None))


def at_local(days_from_today: int, hour: int, minute: int = 0) -> datetime:
    d = (local_now() + timedelta(days=days_from_today)).date()
    return local_to_utc(datetime.combine(d, datetime.min.time()) + timedelta(hours=hour, minutes=minute))


def main() -> None:
    upgrade_to_head()
    db = new_session()
    if db.query(Customer).count() or db.query(User).count():
        sys.exit("The database is not empty — demo data is only added to a fresh database.")

    # ---------------- logins
    pw_owner, pw_builder = secrets.token_urlsafe(9), secrets.token_urlsafe(9)
    create_user(db, name="Owner", email="owner@vennela.local", password=pw_owner, role="owner")
    create_user(db, name="Dell", email="dell@vennela.local", password=pw_builder, role="builder")
    url = get_settings().database_url
    db_dir = Path(url.split("sqlite:///", 1)[1]).resolve().parent if url.startswith("sqlite:///") else ROOT / "data"
    out = db_dir / "demo_logins.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("Demo logins for http://localhost:8000 (local only — do not share)\n\n"
                   f"Email:     owner@vennela.local\nPassword:  {pw_owner}\nRole:      owner — can do everything\n\n"
                   f"Email:     dell@vennela.local\nPassword:  {pw_builder}\nRole:      builder — no payments, no deleting customers\n",
                   encoding="utf-8")
    save_biz(db, {"owner_phone": "+919000000099"})  # demo owner alert number (fake)
    db.commit()

    # ---------------- offices + services
    offices = {}
    for name, code in (("Uppal", "TS08"), ("Kondapur", "TS07"), ("Malakpet", "TS11")):
        o = RtoOffice(name=name, code=code)
        db.add(o)
        offices[name] = o
    db.flush()
    ensure_service_types(db)
    from app.domain.telangana_offices import ensure_telangana_offices
    ensure_telangana_offices(db)

    # ---------------- Ravi's Brain v1
    brain.save_draft(db, brain.seed_content(), actor="system", who="seed", what="seed")
    try:
        brain.publish(db, who="seed", actor="system", note="Starting draft (document lists from public guides)")
    except brain.PublishBlocked as e:
        db.rollback()
        print("Ravi's Brain left as a draft:", e.problems[0])

    n = [0]

    def customer(name, lang, contact=None, relation="self"):
        """A person; with a new fake phone unless `contact` (an existing phone) is given."""
        if contact is None:
            n[0] += 1
            contact = Contact(phone=f"+9190000000{n[0]:02d}", name=name, preferred_language=lang, created_at=ago(120))
            db.add(contact)
            db.flush()
        c = Customer(name=name, primary_contact_id=contact.id, created_at=ago(120))
        db.add(c)
        db.flush()
        db.add(ContactCustomer(contact_id=contact.id, customer_id=c.id, relation=relation))
        db.flush()
        db.refresh(c)
        return c

    def job(c, service, *, office=None, stage="received", came=10, vehicle=None, app=None, fields=None,
            card="none", got=None, handed=None, total=None, pays=(), slot=None, tracking=None, docs=0, source="ravi",
            review=False, buyer=None, seller=None):
        r = Request(customer_id=c.id, contact_id=c.primary_contact_id, service=service, stage=stage,
                    vehicle_number=vehicle, application_number=app,
                    rto_office_id=offices[office].id if office else None, card_status=card, total_charge_inr=total,
                    source=source, created_at=ago(came), stage_updated_at=ago(max(came - 3, 0)),
                    review_status="pending_review" if review else "confirmed")
        r.fields = fields or {}
        if got is not None:
            r.card_received_at = ago(got)
        if handed is not None:
            r.handed_over_at = ago(handed)
        if slot:
            r.slot_datetime, r.slot_place = slot
        r.tracking_number = tracking
        db.add(r)
        db.flush()
        if service == "rc_transfer":
            db.add(RequestParty(request_id=r.id, customer_id=(seller or c).id, role="seller"))
            if buyer is not None:
                db.add(RequestParty(request_id=r.id, customer_id=buyer.id, role="buyer"))
        else:
            role = "owner" if service in ("duplicate_rc", "hypothecation_removal", "rc_address_change") else "applicant"
            db.add(RequestParty(request_id=r.id, customer_id=c.id, role=role))
        activity.log(db, actor="ravi" if source == "ravi" else "owner", action="request_created", entity="request",
                     entity_id=r.id, request_id=r.id, customer_id=c.id, after={"service": service})
        if stage != "received":
            a = activity.log(db, actor="owner", who="Owner", action="stage_changed", entity="request", entity_id=r.id,
                             request_id=r.id, customer_id=c.id, before={"stage": "received", "card_status": "none"},
                             after={"stage": stage, "card_status": card})
            a.created_at = r.stage_updated_at
        for days, amount, mode in pays:
            db.add(Payment(request_id=r.id, kind="payment", amount_inr=amount, mode=mode, paid_at=ago(days), recorded_by="Owner"))
        db.flush()
        db.refresh(r)
        documents.create_checklist(db, r)
        db.flush()
        for i, d in enumerate(r.documents):
            if i < docs:
                d.status = "verified" if i == 0 else "received"
                d.source = "whatsapp" if i % 2 == 0 else "office"
                d.received_at = ago(max(came - 1, 0))
        if is_terminal(db, service, stage) or card == "handed_over":
            r.done_at = ago(max(came - 5, 0))
            documents.mark_job_done(r)
        return r

    # ---------------- customers + work (like the mockup)
    suresh = customer("Suresh Kumar", "te")
    r_suresh = job(suresh, "rc_transfer", office="Uppal", came=17, vehicle="TS07EK4521", stage="documents_in",
                   fields={"vehicle_number": "TS07EK4521", "seller_name": "Suresh Kumar", "buyer_name": "Naveen Goud",
                           "buyer_phone": "+919000000050", "vehicle_type": "motorcycle", "rto_office": "Uppal"},
                   total=3500, pays=[(17, 2000, "cash")], card="none", docs=3, buyer=customer("Naveen Goud", "te"))
    job(suresh, "insurance", came=250, vehicle="TS07EK4521", stage="closed",
        fields={"vehicle_number": "TS07EK4521", "vehicle_type": "motorcycle", "new_or_renewal": "renewal"},
        total=900, pays=[(250, 900, "upi")])

    venkatesh = customer("Venkatesh", "te")
    r_venk = job(venkatesh, "dl", office="Kondapur", came=58, app="4512/2026", stage="approved", card="applied",
                 fields={"full_name": "Venkatesh", "ll_application_number": "4512/2026"}, total=2500,
                 pays=[(58, 2500, "upi")], docs=5)
    r_venk.stage_updated_at = ago(41)

    anil = customer("Anil", "te")
    job(anil, "ll", office="Uppal", came=24, app="3301/2026", stage="issued", card="handed_over", got=11, handed=10,
        fields={"full_name": "Anil", "vehicle_class": "two_wheeler"}, total=1200, pays=[(24, 1200, "cash")], docs=4)
    job(anil, "dl", office="Uppal", came=2, app="3301/2026", stage="slot_booked", card="applied",
        fields={"full_name": "Anil", "ll_application_number": "3301/2026"}, slot=(at_local(1, 10), "Uppal RTA"),
        total=2500, pays=[], docs=5)

    kavya = customer("Kavya Reddy", "te")
    job(kavya, "rc_transfer", office="Malakpet", came=40, vehicle="TS08FD2210", stage="posted", card="at_office", got=4,
        tracking="EK123456785IN", fields={"vehicle_number": "TS08FD2210", "seller_name": "R. Prasad", "buyer_name": "Kavya Reddy"},
        total=3800, pays=[(40, 1500, "cash")], docs=6, seller=customer("R. Prasad", "te"), buyer=kavya)
    job(kavya, "ll", office="Uppal", came=3, stage="slot_booked", card="applied",
        fields={"full_name": "Kavya Reddy", "vehicle_class": "two_wheeler"}, slot=(at_local(1, 10, 30), "Uppal RTA"),
        total=1200, pays=[(3, 600, "upi")], docs=4)

    ramesh = customer("Ramesh", "hi")
    job(ramesh, "dl", office="Uppal", came=32, app="4987/2026", stage="posted", card="at_office", got=3,
        tracking="EK998877665IN", fields={"full_name": "Ramesh"}, total=2500, pays=[], docs=5)
    # One phone, two customers (doc 09 B7): Ramesh also brings his brother's work.
    mahesh = customer("Mahesh (Ramesh's brother)", "hi", contact=db.get(Contact, ramesh.primary_contact_id), relation="family")
    job(mahesh, "dl", office="Uppal", came=5, app="5120/2026", stage="slot_booked", card="applied",
        fields={"full_name": "Mahesh"}, slot=(at_local(0, 11, 30), "Nagole track"), total=2500,
        pays=[(5, 2500, "cash")], docs=5)

    praveen = customer("Praveen Reddy", "te")
    job(praveen, "duplicate_rc", office="Kondapur", came=45, vehicle="TS10ED0912", stage="delivered", card="handed_over",
        got=19, handed=17, total=1800, pays=[(45, 1000, "upi"), (17, 800, "cash")], docs=4)
    job(praveen, "insurance", came=1, vehicle="TS10ED0912", stage="received",
        fields={"vehicle_number": "TS10ED0912", "vehicle_type": "car", "new_or_renewal": "renewal"}, docs=2)

    lakshmi = customer("Lakshmi Devi", "te")
    lak_req = job(lakshmi, "ll", office="Uppal", came=0.2, stage="received", review=True,
                  fields={"full_name": "Lakshmi Devi", "vehicle_class": "two_wheeler", "rto_office_or_area": "Uppal",
                          "date_of_birth": "2002-03-14", "preferred_dates": ["any weekday next week"]},
                  total=1200, pays=[(0.1, 500, "upi")])

    imran = customer("Mohd. Imran", "hi")
    job(imran, "hypothecation_removal", office="Malakpet", came=28, vehicle="TS08HB7781", stage="applied", card="applied",
        fields={"vehicle_number": "TS08HB7781", "owner_name": "Mohd. Imran", "what_is_needed": "Remove bank loan from RC"},
        total=2200, pays=[(28, 2200, "upi")], docs=5)
    job(imran, "challan", came=1, vehicle="TS08HB7781", stage="received", fields={"vehicle_number": "TS08HB7781"}, review=True)

    farhana = customer("Farhana", "hi")
    srinivas = customer("Srinivas", "te")
    job(srinivas, "rc_transfer", office="Kondapur", came=9, vehicle="TS07GH3344", stage="on_hold", card="none",
        fields={"vehicle_number": "TS07GH3344", "seller_name": "Srinivas", "buyer_name": "K. Rao"}, total=3500,
        pays=[(9, 1000, "cash")], docs=2, buyer=customer("K. Rao", "te"))

    # ---------------- calls (transcripts from the mockup)
    def call(c, days, hour, mins, intent, outcome, summary, next_step, lines, lang="te", sentiment="calm", req=None):
        cl = Call(platform="generic_json", platform_call_id=f"demo-{c.id}-{days}-{hour}", contact_id=c.primary_contact_id,
                  from_phone=c.phone, started_at=ago(days, hour), ended_at=ago(days, hour) + timedelta(seconds=mins),
                  duration_s=mins, language=lang, intent=intent, outcome=outcome, summary=summary, next_step=next_step,
                  sentiment=sentiment, transcript_json=json.dumps(lines, ensure_ascii=False))
        cl.created_at = cl.started_at
        db.add(cl)
        db.flush()
        if req is not None:
            a = activity.log(db, actor="ravi", action="ravi_checked_status", entity="request", entity_id=req.id,
                             request_id=req.id, customer_id=c.id, call_id=cl.id, after={"stage": req.stage})
            a.created_at = cl.started_at
        return cl

    call(suresh, 1, 18, 184, "status", "status_answered",
         "Suresh asked about his RC transfer for TS07 EK 4521. Ravi explained that the PUC and PAN are still missing and sent the list on WhatsApp.",
         "Wait for PUC and PAN. No call needed.",
         [{"speaker": "caller", "text": "నా RC transfer ఎంత వరకు వచ్చింది?", "en": "How far has my RC transfer got?"},
          {"speaker": "ravi", "text": "ఒక్క నిమిషం సార్, చెక్ చేస్తాను. మీ form 29, 30 మరియు RC వచ్చాయి. PUC మరియు PAN ఇంకా రావాలి.", "en": "One minute sir, let me check. Your Forms 29, 30 and RC are in. PUC and PAN are still needed."},
          {"speaker": "caller", "text": "సరే, రేపు పంపిస్తాను.", "en": "Okay, I will send them tomorrow."},
          {"speaker": "ravi", "text": "థాంక్యూ సార్. లిస్ట్ WhatsApp లో పంపాను. అవి వచ్చాక slot బుక్ చేస్తాం.", "en": "Thank you sir. I sent the list on WhatsApp. Once they arrive we will book the slot."}],
         req=r_suresh)
    c_venk = call(venkatesh, 0, 9, 161, "status", "handoff",
                  "Venkatesh is upset: he passed his driving test 2 months ago and has not received the card. Ravi had no recent stage update and promised a callback today.",
                  "Call back today. Check the dispatch status on Sarathi.",
                  [{"speaker": "caller", "text": "రెండు నెలలు అయింది, ఇంకా లైసెన్స్ రాలేదు!", "en": "It has been two months and the licence still hasn't come!"},
                   {"speaker": "ravi", "text": "అర్థమైంది సార్, ఇంత కాలం వేచి ఉండటం కష్టమే. నా దగ్గర లేటెస్ట్ అప్‌డేట్ లేదు. ఈరోజే మా వాళ్ళు చెక్ చేసి మీకు కాల్ చేస్తారు.", "en": "I understand sir, waiting this long is hard. I don't have the latest update. He will check and call you today."}],
                  sentiment="angry", req=r_venk)
    c_lak = call(lakshmi, 0, 10, 252, "ll", "request_created",
                 "New learner licence request for a two-wheeler. Name, date of birth and preferred dates collected and confirmed.",
                 "Review the request, then wait for documents on WhatsApp.",
                 [{"speaker": "caller", "text": "నాకు బైక్ లెర్నర్ లైసెన్స్ కావాలి.", "en": "I need a learner licence for a bike."},
                  {"speaker": "ravi", "text": "తప్పకుండా మేడం. మీ పూర్తి పేరు చెప్పగలరా?", "en": "Of course madam. Could you tell me your full name?"}])
    lak_req.source_call_id = c_lak.id
    c_far = call(farhana, 0, 9, 110, "other", "handoff", "Farhana asked to speak to the owner about an insurance claim.",
                 "Call back when free.",
                 [{"speaker": "caller", "text": "मुझे मालिक से बात करनी है, insurance claim के बारे में।", "en": "I want to talk to the owner about an insurance claim."},
                  {"speaker": "ravi", "text": "ज़रूर, वो आपको जल्दी कॉल करेंगे। क्या ये नंबर ठीक है?", "en": "Sure, he will call you soon. Is this number okay?"}],
                 lang="hi")
    c_sri = call(srinivas, 0, 10, 95, "status", "handoff", "Srinivas asked what the RC transfer fee is. Ravi does not quote fees and promised a callback.",
                 "Call back and tell him the charges.",
                 [{"speaker": "caller", "text": "RC transfer కి ఎంత అవుతుంది?", "en": "How much does the RC transfer cost?"},
                  {"speaker": "ravi", "text": "చార్జీల గురించి మా ఓనర్ గారు మీకు కాల్ చేసి చెబుతారు సార్.", "en": "The owner will call you and tell you the charges, sir."}])

    for c, cl, reason, note, priority in (
        (venkatesh, c_venk, "status_unknown", "Angry: licence not received after 2 months. Ravi could not find a status update.", "urgent"),
        (farhana, c_far, "asked_for_owner", "Asked for you by name about an insurance claim.", "normal"),
        (srinivas, c_sri, "needs_owner", "Wants to know the RC transfer fee. Ravi does not quote fees.", "low"),
    ):
        db.add(Handoff(call_id=cl.id, contact_id=c.primary_contact_id, customer_id=c.id, reason=reason,
                       priority=priority, note=note, status="open", created_at=cl.started_at))
        cl.handoff = True

    db.add(WhatsAppMessage(direction="in", phone=suresh.phone, body="Photo of insurance policy", status="delivered",
                           related_request_id=r_suresh.id, created_at=ago(0, 9)))
    db.add(WhatsAppMessage(direction="out", phone=suresh.phone, template="request_received", status="sent",
                           body="Document checklist sent", related_request_id=r_suresh.id, created_at=ago(17)))
    db.commit()
    print(f"Demo data added: {db.query(Customer).count()} customers on {db.query(Contact).count()} phones, "
          f"{db.query(Request).count()} requests, {db.query(Call).count()} calls, 3 offices.")
    print(f"Logins written to {out}")
    db.close()


if __name__ == "__main__":
    main()
