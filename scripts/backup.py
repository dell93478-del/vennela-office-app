"""Daily backup (doc 09 E23): a consistent copy of the database + the encrypted files folder.

Usage:  python scripts/backup.py [backup_dir]          (default: ./backups, keeps the last 14)

- SQLite: uses SQLite's online backup API, so it is safe while the app is running.
- PostgreSQL: run `pg_dump --format=custom "$DATABASE_URL" > backups/vennela-YYYYmmdd.dump` instead;
  this script then only archives the files folder.
- The files folder holds document scans that are already encrypted; the archive does NOT contain
  FILE_ENCRYPTION_KEY — back that key up separately (password manager), or the scans are unreadable.
- Off-server copy: sync the backup folder to other storage (e.g. `rclone copy backups remote:vennela`).
- Monthly restore test: copy the latest .db to a scratch folder, point DATABASE_URL at it, start the
  app and open a few customers. Not automated."""
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402

KEEP = 14


def main() -> None:
    s = get_settings()
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "backups"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    made = []
    if s.database_url.startswith("sqlite:///"):
        src_path = Path(s.database_url.split("sqlite:///", 1)[1])
        dest = out / f"vennela-{stamp}.db"
        src, dst = sqlite3.connect(src_path), sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        made.append(dest)
    else:
        print("Not SQLite: back up the database with pg_dump (see this file's docstring).")
    files = Path(s.storage_dir)
    if files.exists():
        dest = out / f"vennela-files-{stamp}.zip"
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as z:  # already encrypted; no point compressing
            for p in files.rglob("*"):
                if p.is_file():
                    z.write(p, p.relative_to(files))
        made.append(dest)
    for pattern in ("vennela-2*.db", "vennela-files-*.zip"):
        for old in sorted(out.glob(pattern))[:-KEEP]:
            old.unlink()
    for m in made:
        print(f"Backup written: {m} ({m.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
