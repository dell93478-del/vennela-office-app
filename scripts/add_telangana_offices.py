"""Add every Telangana RTA / unit office to the Register (skips ones already there). Run once:
    .venv\Scripts\python.exe scripts\add_telangana_offices.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.base import new_session  # noqa: E402
from app.domain.telangana_offices import ensure_telangana_offices  # noqa: E402

if __name__ == "__main__":
    db = new_session()
    print(f"Added {ensure_telangana_offices(db)} offices.")
