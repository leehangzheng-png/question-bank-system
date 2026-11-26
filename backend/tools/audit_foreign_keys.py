"""Inspect a SQLite database's declared foreign-key violations, read only."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.sqlite_fk_audit import audit_sqlite_foreign_keys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="existing SQLite database to inspect")
    parser.add_argument("--sample-limit", type=int, default=50)
    args = parser.parse_args()
    try:
        result = audit_sqlite_foreign_keys(args.database, sample_limit=args.sample_limit)
    except (OSError, ValueError) as exc:
        print(f"Audit failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if not result["audit_complete"]:
        return 3
    return 2 if result["orphan_count"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
