"""Print the prompt Ravi would get from the current Ravi's Brain draft (for checking or pasting).
Usage:  python scripts/build_prompt.py > prompt.txt"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.base import new_session  # noqa: E402
from app.db.migrate import upgrade_to_head  # noqa: E402
from app.domain import brain  # noqa: E402


def main() -> None:
    upgrade_to_head()
    db = new_session()
    sys.stdout.reconfigure(encoding="utf-8")
    print(brain.build_prompt(db, brain.get_draft(db)))
    db.close()


if __name__ == "__main__":
    main()
