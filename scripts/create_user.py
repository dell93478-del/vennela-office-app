"""Create an office-app login.  Usage:  python scripts/create_user.py <owner|builder> <email> "<name>"
The password is asked for twice and never shown."""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.base import new_session  # noqa: E402
from app.db.migrate import upgrade_to_head  # noqa: E402
from app.web.auth import create_user  # noqa: E402


def main() -> None:
    if len(sys.argv) != 4 or sys.argv[1] not in ("owner", "builder"):
        sys.exit('usage: python scripts/create_user.py <owner|builder> <email> "<name>"')
    pw = getpass.getpass("Password: ")
    if pw != getpass.getpass("Again: "):
        sys.exit("Passwords do not match")
    if len(pw) < 10:
        sys.exit("Use at least 10 characters")
    upgrade_to_head()
    db = new_session()
    create_user(db, name=sys.argv[3], email=sys.argv[2], password=pw, role=sys.argv[1])
    print(f"Created {sys.argv[1]} login for {sys.argv[2]}")


if __name__ == "__main__":
    main()
