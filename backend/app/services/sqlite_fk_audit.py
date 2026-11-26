"""Read-only inventory of declared SQLite foreign-key violations."""

from pathlib import Path
from contextlib import closing
import sqlite3


SQLITE_HEADER = b"SQLite format 3\x00"


def audit_sqlite_foreign_keys(path: str | Path, *, sample_limit: int = 50) -> dict:
    """Return orphan counts and bounded references without opening a write handle."""
    if not 1 <= sample_limit <= 1000:
        raise ValueError("sample_limit must be between 1 and 1000")
    target = Path(path).resolve(strict=True)
    if not target.is_file():
        raise ValueError("database target is not a file")
    with target.open("rb") as source:
        if source.read(16) != SQLITE_HEADER:
            raise ValueError("database target is not a SQLite file")

    result = {"orphan_count": 0, "samples": [], "sample_limit": sample_limit,
              "schema_errors": [], "audit_complete": True}
    try:
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                if not connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchone():
                    continue
                try:
                    for name, rowid, parent, fk_id in connection.execute(f"PRAGMA foreign_key_check({quoted})"):
                        result["orphan_count"] += 1
                        if len(result["samples"]) < sample_limit:
                            result["samples"].append({
                                "table": name, "rowid": rowid,
                                "parent": parent, "fk_id": fk_id,
                            })
                except sqlite3.OperationalError as exc:
                    if "foreign key mismatch" not in str(exc).lower() and "no such table" not in str(exc).lower():
                        raise
                    result["schema_errors"].append({"table": table,
                        "error": "foreign key mismatch" if "foreign key mismatch" in str(exc).lower()
                        else "missing parent table"})
    except sqlite3.DatabaseError as exc:
        raise ValueError("SQLite foreign-key audit could not read the database") from exc
    result["samples_truncated"] = result["orphan_count"] > sample_limit
    result["audit_complete"] = not result["schema_errors"]
    return result
