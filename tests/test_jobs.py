"""WhatsApp retries, retention clean-up, Argon2, backups."""
from datetime import timedelta

from app.db.models import Call, User, WhatsAppMessage
from app.domain import documents, services
from app.messaging import service as wa
from app.messaging.providers import set_messaging
from app.timeutil import utcnow


class Flaky:
    def __init__(self, fail_times):
        self.left = fail_times

    def send_template(self, *a):
        if self.left > 0:
            self.left -= 1
            raise ConnectionError("provider timeout")
        return "msg-ok"

    def send_text(self, *a):
        return "msg-ok"


def _send(db):
    m = wa.send_template(db, to="+919812345678", template="status_update", params=["A", "B", "C"])
    db.commit()
    return m


def test_failed_send_retries_with_backoff_then_succeeds(db):
    set_messaging(Flaky(1))
    try:
        m = _send(db)
        assert m.status == "failed" and m.attempts == 1 and m.next_retry_at is not None
        assert wa.retry_due(db, now=utcnow()) == 0  # backoff not passed yet
        assert wa.retry_due(db, now=m.next_retry_at + timedelta(seconds=1)) == 1
        db.refresh(m)
        assert m.status == "sent" and m.attempts == 2 and m.provider_message_id == "msg-ok"
    finally:
        set_messaging(None)


def test_gives_up_after_three_attempts(db):
    set_messaging(Flaky(10))
    try:
        m = _send(db)
        for _ in range(5):
            wa.retry_due(db, now=utcnow() + timedelta(hours=1))
        db.refresh(m)
        assert m.attempts == 3 and m.status == "failed" and m.next_retry_at is None
    finally:
        set_messaging(None)


def test_permanent_errors_not_retried(db, monkeypatch):
    monkeypatch.setenv("WHATSAPP_PROVIDER", "meta")
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "whatsapp_provider", "meta")
    m = _send(db)
    assert m.status == "failed" and m.next_retry_at is None and "not implemented" in m.error


def test_old_recordings_deleted_transcript_kept(db):
    old = Call(platform_call_id="old", recording_url="https://x.invalid/a.mp3", summary="kept",
               transcript_json='[{"speaker": "caller", "text": "hi"}]', created_at=utcnow() - timedelta(days=200))
    new = Call(platform_call_id="new", recording_url="https://x.invalid/b.mp3", created_at=utcnow() - timedelta(days=10))
    db.add_all([old, new])
    db.commit()
    assert documents.delete_old_recordings(db) == 1
    db.refresh(old)
    db.refresh(new)
    assert old.recording_url is None and old.summary == "kept" and old.transcript
    assert new.recording_url is not None


def test_passwords_are_argon2(db):
    assert all(u.password_hash.startswith("$argon2") for u in db.query(User))


def test_retention_days_from_settings(owner, db):
    owner.post("/settings", data={"business_name": "Vennela Associates", "owner_name": "Ramesh", "working_hours": "10:00-19:00",
                                  "default_language": "te", "document_retention_days": "90", "recording_retention_days": "60"})
    from app.domain.business import retention_days
    assert retention_days(db, "document") == 90 and retention_days(db, "recording") == 60
    r = owner.post("/settings", data={"business_name": "V", "owner_name": "R", "document_retention_days": "5"})
    assert "between 30 and 3650" in r.text


def test_backup_script(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run([sys.executable, str(root / "scripts" / "backup.py"), str(tmp_path)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    dbs = list(tmp_path.glob("vennela-2*.db"))
    assert len(dbs) == 1
    import sqlite3
    con = sqlite3.connect(dbs[0])
    assert con.execute("select count(*) from users").fetchone()[0] == 2
    con.close()


__all__ = ["services", "WhatsAppMessage"]
