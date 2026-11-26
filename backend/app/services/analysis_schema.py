"""Fail closed if the indexes used for analysis idempotency are absent."""
import sqlalchemy as sa
from app.exceptions import MigrationAuditRequiredError


def require_analysis_unique_constraints(connection, *, tags_only=False):
    required = [("tags", ["name"])]
    if not tags_only:
        required.append(("analysis_drafts", ["user_id", "request_id"]))
    require_unique_constraints(connection, required)


def require_unique_constraints(connection, required):
    """Require full-value unique barriers, independent of index names."""
    inspector = sa.inspect(connection)
    for table, columns in required:
        constraints = inspector.get_unique_constraints(table)
        indexes = inspector.get_indexes(table)
        # MySQL reflects UNIQUE as both a constraint and an index. Only the
        # index retains prefix lengths; the duplicate constraint cannot prove
        # that a full value is protected.
        candidates = [dict(item, unique=True) for item in constraints if not item.get("duplicates_index")] + indexes
        if not any(item.get("column_names") == columns and item.get("unique") and
                   item.get("dialect_options", {}).get("sqlite_where") is None and
                   not item.get("dialect_options", {}).get("mysql_length") and
                   not item.get("dialect_options", {}).get("mariadb_length")
                   for item in candidates):
            raise MigrationAuditRequiredError(f"Missing {table} unique barrier requires manual audit")
