"""Print a read-only conversion plan for an explicitly supplied offline database."""

import argparse
import json
from pathlib import Path
import sqlite3

from src.sa.article_link_conversion import plan_link_conversion


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="explicit authorized offline SQLite input; no default store")
    args = parser.parse_args()
    path = args.database.resolve(strict=True)
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        result = plan_link_conversion(conn)
        assert conn.total_changes == 0
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 0 if result["ready_for_conversion"] else 2
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
