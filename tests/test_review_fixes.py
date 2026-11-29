import logging

from app.domain import brain


def test_built_prompt_contains_ai_and_recording_disclosure(db):
    text = brain.build_prompt(db, brain.get_draft(db))
    assert "AI assistant" in text and "recorded" in text and "Vennela Associates" in text
    assert "never switch language" in text.lower()


def test_query_secret_only_accepted_on_webhook(client):
    assert client.post("/api/agent/find_customer_requests?secret=test-tool-secret", json={"phone": "9812345678"}).status_code == 401
    assert client.post("/webhooks/voice/call_ended?secret=test-tool-secret", json={"call_id": "q1"}).status_code == 200


def test_access_log_redacts_secret():
    from app.main import RedactSecretFilter

    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s"', (
        "1.2.3.4", "POST", "/webhooks/voice/call_ended?secret=abc123&x=1"), None)
    RedactSecretFilter().filter(rec)
    assert "abc123" not in rec.getMessage() and "secret=***" in rec.getMessage()
