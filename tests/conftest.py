import os
import shutil
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_TMP = Path(tempfile.mkdtemp(prefix="vennela-test-"))
SECRET = "test-tool-secret"
OWNER_PW = "owner-pass-123"
BUILDER_PW = "builder-pass-123"

os.environ.update({
    "DATABASE_URL": f"sqlite:///{(_TMP / 'test.db').as_posix()}",
    "STORAGE_DIR": str(_TMP / "files"),
    "FILE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    "VOICE_TOOL_SECRET": SECRET,
    "SESSION_SECRET": "test-session",
    "RUN_MIGRATIONS": "false",
    "REMINDER_SCHEDULER": "false",
    "OWNER_NAME": "Ramesh",
    "OWNER_PHONE": "+919999999999",
    "WORKING_HOURS": "00:00-23:59",
    "WHATSAPP_PROVIDER": "console",
    "VOICE_PLATFORM": "generic_json",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.db import models  # noqa: E402,F401
from app.db.base import Base, get_engine, new_session  # noqa: E402
from app.domain import brain  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_state():
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    files = _TMP / "files"
    if files.exists():
        shutil.rmtree(files)
    db = new_session()
    from app.web.auth import create_user
    create_user(db, name="Ramesh", email="owner@test.local", password=OWNER_PW, role="owner")
    create_user(db, name="Dell", email="dell@test.local", password=BUILDER_PW, role="builder")
    # A known Brain for tests: LL documents + DL timelines/thresholds, then publish it.
    import json
    from app.domain.stages import ensure_service_types, service_type
    ensure_service_types(db)
    service_type(db, "ll").documents_json = json.dumps(["Photo", "Address proof"])
    db.commit()
    content = brain.seed_content()
    content["services"]["dl"]["stage_times"] = {"test_done": "2 to 3 weeks", "posted": "7 to 10 days"}
    content["services"]["dl"]["stale_days"] = {"approved": 30}
    content["rules"]["stale_default_days"] = 7
    brain.save_draft(db, content, actor="system", who="test", what="seed")
    brain.publish(db, who="test", actor="system", note="test brain")
    db.close()
    yield


@pytest.fixture
def db():
    s = new_session()
    yield s
    s.close()


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def agent(client):
    client.headers.update({"X-Tool-Secret": SECRET})
    return client


def _login(client, email, pw):
    r = client.post("/login", data={"email": email, "password": pw}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/today", r.text
    return client


@pytest.fixture
def owner(client):
    return _login(client, "owner@test.local", OWNER_PW)


@pytest.fixture
def builder():
    from app.main import app

    with TestClient(app) as c:
        yield _login(c, "dell@test.local", BUILDER_PW)
