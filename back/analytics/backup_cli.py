
"""Create a consistent SQLite backup: python analytics/backup_cli.py [destination]."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

BACK_DIR = Path(__file__).resolve().parent.parent
if str(BACK_DIR) not in sys.path:
    sys.path.insert(0, str(BACK_DIR))

from analytics import db, maintenance


def main() -> int:
    destination = sys.argv[1] if len(sys.argv) > 1 else None
    if destination is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        destination = db.BACK_DIR / "data" / "backups" / f"sbs-trend-{stamp}.db"
    con = db.connect()
    try:
        path = maintenance.backup(con, Path(destination))
        print(f"backup: {path}")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
