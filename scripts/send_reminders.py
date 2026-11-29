"""Run the daily jobs now: tomorrow's slot reminders + scan auto-delete (the server runs them at REMINDER_HOUR)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.migrate import upgrade_to_head  # noqa: E402
from app.messaging.scheduler import run_reminders_once, run_retention_once  # noqa: E402

if __name__ == "__main__":
    upgrade_to_head()
    print(f"Reminders sent: {run_reminders_once()}")
    print(f"Expired scans deleted: {run_retention_once()}")
