"""Simulate what the voice platform sends during and after a call (generic_json format).

Usage:  python scripts/simulate_call.py [base_url]     (default http://127.0.0.1:8000)
Needs VOICE_TOOL_SECRET in .env (or the environment). Uses a fake caller number."""
import os
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import get_settings  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
SECRET = os.environ.get("VOICE_TOOL_SECRET") or get_settings().voice_tool_secret
PHONE = "+919000000777"


def tool(client, name, body):
    r = client.post(f"/api/agent/{name}", json=body)
    print(f"→ {name} [{r.status_code}] {r.json().get('say_hint')}")
    return r.json()


def main() -> None:
    if not SECRET:
        sys.exit("Set VOICE_TOOL_SECRET first")
    call_id = f"sim-{uuid.uuid4().hex[:8]}"
    with httpx.Client(base_url=BASE, headers={"X-Tool-Secret": SECRET}, timeout=10) as c:
        tool(c, "find_customer_requests", {"phone": PHONE, "call_id": call_id})
        tool(c, "create_request", {"service": "rc_transfer", "phone": PHONE, "customer_name": "Test Caller", "call_id": call_id,
                                   "language": "te", "fields": {"vehicle_number": "TS 09 EA 1234"}})
        res = tool(c, "create_request", {"service": "rc_transfer", "phone": PHONE, "customer_name": "Test Caller",
                                         "call_id": call_id, "language": "te", "fields": {
                                             "vehicle_number": "TS 09 EA 1234", "seller_name": "Test Caller",
                                             "buyer_name": "Buyer", "buyer_phone": "9000000778",
                                             "vehicle_type": "bike", "rto_office": "Uppal"}})
        tool(c, "get_request_status", {"request_id": res["request_id"], "call_id": call_id})
        r = c.post("/webhooks/voice/call_ended", json={
            "call_id": call_id, "phone": PHONE, "duration": 150, "language": "te", "intent": "rc_transfer",
            "outcome": "request_created", "summary": "Simulated RC transfer request.", "next_step": "Wait for documents.",
            "transcript": [{"role": "user", "text": "RC transfer cheyyali"}, {"role": "assistant", "text": "Tappakunda sir."}]})
        print(f"→ call_ended [{r.status_code}] {r.json()}")


if __name__ == "__main__":
    main()
