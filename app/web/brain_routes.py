"""Ravi's Brain: edit what Ravi says, publish versions, copy the prompt."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import BrainVersion, Notice
from app.domain import activity, brain
from app.domain.business import get_biz
import json

from app.domain.stages import documents_live, flow_for, service_type, stage_label, validate_stage_list
from app.domain.validators import SERVICE_LABELS, SERVICES
from app.timeutil import local_today
from app.web.auth import CurrentUser, require_login
from app.web.common import back, parse_day, render, small_int

router = APIRouter(prefix="/brain", tags=["office app"])
login_required = Depends(require_login)


@router.get("", response_class=HTMLResponse)
def brain_page(request: Request, svc: str = "rc_transfer", user: CurrentUser = login_required, db: Session = Depends(get_db)):
    svc = svc if svc in SERVICES else "rc_transfer"
    draft = brain.get_draft(db)
    versions = db.query(BrainVersion).order_by(BrainVersion.version.desc()).limit(10).all()
    published = request.session.pop("published", None)
    prompt = brain.build_prompt(db, brain.publishable(db))
    notices = db.query(Notice).order_by(Notice.id.desc()).all()
    return render(request, "brain.html", user=user, page="brain", draft=draft, svc=svc, services=SERVICES,
                  SERVICE_LABELS=SERVICE_LABELS, current=draft["services"][svc], docs=documents_live(db, svc),
                  stages=flow_for(db, svc), stage_label=stage_label,
                  versions=versions, unpublished=brain.has_unpublished_changes(db),
                  greeting_warnings=brain.greeting_warnings(draft["greeting"]),
                  problems=brain.publish_problems(brain.publishable(db)) + (["Set your name in Settings first — Ravi tells callers who will call them back."] if get_biz(db).owner_name == "Owner" else []),
                  locked=brain.LOCKED_RULES_SHORT, notices=notices,
                  today=local_today(), published=db.get(BrainVersion, published) if published else None,
                  prompt_len=len(prompt), too_long=brain.prompt_too_long(prompt), biz=get_biz(db))


def _save(request: Request, db: Session, user: CurrentUser, content: dict, what: str, url: str, msg: str):
    brain.save_draft(db, content, actor=user.role, who=user.name, what=what)
    return back(request, url, msg + " Press “Update Ravi” to send it to Ravi.")


@router.post("/greeting")
def save_greeting(request: Request, te: str = Form(""), hi: str = Form(""), en: str = Form(""),
                  user: CurrentUser = login_required, db: Session = Depends(get_db)):
    d = brain.get_draft(db)
    d["greeting"] = {"te": te.strip(), "hi": hi.strip(), "en": en.strip()}
    warnings = brain.greeting_warnings(d["greeting"])
    brain.save_draft(db, d, actor=user.role, who=user.name, what="greeting")
    if warnings:
        return back(request, "/brain#greeting", "Saved, but: " + " ".join(warnings), "warn")
    return back(request, "/brain#greeting", "Greeting saved. Press “Update Ravi” to send it to Ravi.")


@router.post("/service/{svc}")
async def save_service(request: Request, svc: str, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    if svc not in SERVICES:
        raise HTTPException(404)
    form = await request.form()
    url = f"/brain?svc={svc}#services"
    # Stages + documents: live in service_types (office checklists use them at once; Ravi after "Update Ravi").
    st = service_type(db, svc)
    if "stages" in form:
        labels = [line.strip() for line in str(form.get("stages", "")).splitlines() if line.strip()]
    else:
        labels = [stage_label(s) for s in st.stages]
    codes, problems = validate_stage_list(db, svc, labels)
    if problems:
        return back(request, url, "Stages not saved: " + " ".join(problems), "warn")
    new_docs = [line.strip() for line in str(form.get("documents", "")).splitlines() if line.strip()]
    before = {"stages": st.stages, "documents": st.documents}
    st.stages_json, st.documents_json = json.dumps(codes), json.dumps(new_docs, ensure_ascii=False)
    if before != {"stages": codes, "documents": new_docs}:
        activity.log(db, actor=user.role, who=user.name, action="service_type_updated", entity="service_type",
                     before=before, after={"code": svc, "stages": codes, "documents": new_docs})
    db.commit()
    d = brain.get_draft(db)
    s = d["services"][svc]
    s["typical_time"] = str(form.get("typical_time", "")).strip()
    s["process"] = str(form.get("process", "")).strip()
    s["confirmed"] = form.get("confirmed") == "on"
    stage_times, stale = {}, {}
    for stage in codes:
        t = str(form.get(f"time_{stage}", "")).strip()
        if t:
            stage_times[stage] = t
        n = str(form.get(f"stale_{stage}", "")).strip()
        if n:
            if small_int(n, 3651) is None:
                return back(request, url, "“Follow up after” must be a number of days.", "warn")
            stale[stage] = int(n)
    s["stage_times"], s["stale_days"] = stage_times, stale
    return _save(request, db, user, d, f"service:{svc}", f"/brain?svc={svc}#services", f"{SERVICE_LABELS[svc]} saved.")


@router.post("/faq")
def add_faq(request: Request, q: str = Form(...), a: str = Form(...), index: str = Form(""),
            user: CurrentUser = login_required, db: Session = Depends(get_db)):
    d = brain.get_draft(db)
    item = {"q": q.strip(), "a": a.strip()}
    if not item["q"] or not item["a"]:
        return back(request, "/brain#faq", "Write both the question and the answer.", "warn")
    if small_int(index) is not None and int(index) < len(d["faq"]):
        d["faq"][int(index)] = item
    else:
        d["faq"].append(item)
    return _save(request, db, user, d, "faq", "/brain#faq", "Question saved.")


@router.post("/faq/{index}/delete")
def delete_faq(request: Request, index: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    d = brain.get_draft(db)
    if 0 <= index < len(d["faq"]):
        d["faq"].pop(index)
    return _save(request, db, user, d, "faq", "/brain#faq", "Question removed.")


@router.post("/office")
def save_office(request: Request, address: str = Form(""), timings: str = Form(""), holidays: str = Form(""),
                dl_min_days_after_ll: str = Form(""), stale_default_days: str = Form(""),
                user: CurrentUser = login_required, db: Session = Depends(get_db)):
    d = brain.get_draft(db)
    d["office"] = {"address": address.strip(), "timings": timings.strip(), "holidays": holidays.strip()}
    for key, val in (("dl_min_days_after_ll", dl_min_days_after_ll), ("stale_default_days", stale_default_days)):
        val = val.strip()
        if val and small_int(val, 3651) is None:
            return back(request, "/brain#office", "Days must be whole numbers (up to 3650).", "warn")
        d["rules"][key] = int(val) if val else None
    return _save(request, db, user, d, "office", "/brain#office", "Office details saved.")


@router.post("/notices")
def add_notice(request: Request, text_en: str = Form(""), text_te: str = Form(""), text_hi: str = Form(""),
               active_from: str = Form(""), active_until: str = Form(""), user: CurrentUser = login_required,
               db: Session = Depends(get_db)):
    if not (text_en.strip() or text_te.strip() or text_hi.strip()):
        return back(request, "/brain#notices", "Write the notice in at least one language.", "warn")
    start, until = parse_day(active_from) or local_today(), parse_day(active_until)
    if until and until < start:
        return back(request, "/brain#notices", "The end date is before the start date.", "warn")
    n = Notice(text_en=text_en.strip() or None, text_te=text_te.strip() or None, text_hi=text_hi.strip() or None,
               active_from=start, active_until=until)
    db.add(n)
    db.flush()
    activity.log(db, actor=user.role, who=user.name, action="notice_added", entity="notice", entity_id=n.id,
                 after={"text_en": n.text_en, "active_from": start, "active_until": until})
    db.commit()
    return back(request, "/brain#notices", "Notice added. Press “Update Ravi” so Ravi mentions it.")


@router.post("/notices/{notice_id}/delete")
def delete_notice(request: Request, notice_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    n = db.get(Notice, notice_id)
    if n:
        activity.log(db, actor=user.role, who=user.name, action="notice_removed", entity="notice", entity_id=n.id,
                     before={"text_en": n.text_en, "active_until": n.active_until})
        db.delete(n)
        db.commit()
    return back(request, "/brain#notices", "Notice removed.")


@router.post("/publish")
def publish(request: Request, note: str = Form(""), user: CurrentUser = login_required, db: Session = Depends(get_db)):
    try:
        v = brain.publish(db, who=user.name, actor=user.role, note=note)
    except brain.PublishBlocked as e:
        return back(request, "/brain", "Ravi was not updated: " + " ".join(e.problems[:4]), "warn")
    request.session["published"] = v.id
    msg = f"Saved as version {v.version}."
    msg += " Sent to the voice platform." if v.push_result == "pushed" else " Copy the prompt and greeting into the voice platform."
    return back(request, "/brain", msg)


@router.get("/versions/{version_id}", response_class=HTMLResponse)
def view_version(request: Request, version_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    v = db.get(BrainVersion, version_id)
    if v is None:
        raise HTTPException(404)
    prev = (db.query(BrainVersion).filter(BrainVersion.version < v.version)
            .order_by(BrainVersion.version.desc()).first())
    return render(request, "brain_version.html", user=user, page="brain", v=v, diff=brain.diff(prev, v), prev=prev)


@router.post("/versions/{version_id}/restore")
def restore(request: Request, version_id: int, user: CurrentUser = login_required, db: Session = Depends(get_db)):
    v = db.get(BrainVersion, version_id)
    if v is None:
        raise HTTPException(404)
    warnings = brain.restore(db, v, who=user.name, actor=user.role)
    msg = f"Version {v.version} restored as the draft. Press “Update Ravi” to send it."
    return back(request, "/brain", msg + (" " + " ".join(warnings) if warnings else ""), "warn" if warnings else "info")


__all__ = ["router", "date"]
