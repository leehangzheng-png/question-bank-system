"""AI-03 receipts must survive schema upgrades and restore validation."""
from pathlib import Path
import sqlite3
import asyncio

import pytest
from alembic import command
from app.migration_config import alembic_config
from app.config import settings
from app.exceptions import MigrationAuditRequiredError

BACKEND = Path(__file__).resolve().parents[1]


def test_analysis_receipt_migration_preserves_existing_rows_and_unique_identity(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(path))
    cfg = alembic_config(BACKEND / "alembic.ini", f"sqlite:///{path}")
    command.upgrade(cfg, "d3e5f7a9b1c2")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash,role,created_at) VALUES(1,'existing','fixture','admin',CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO subjects(id,name,sort,created_at) VALUES(1,'existing',0,CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO questions(id,type,subject_id,content,answer,difficulty,created_at,updated_at,answer_status) VALUES(1,3,1,'historical','false',3,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'confirmed')")
    command.upgrade(cfg, "head")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT content,answer FROM questions WHERE id=1").fetchone() == ("historical", "false")
        assert "analysis_drafts" in {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = db.execute('PRAGMA index_list("analysis_drafts")').fetchall()
        assert any(row[2] == 1 and [r[2] for r in db.execute(f'PRAGMA index_info("{row[1]}")')] == ["user_id", "request_id"] for row in indexes)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_analysis_migration_refuses_preexisting_unknown_table(tmp_path, monkeypatch):
    path = tmp_path / "ambiguous.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(path))
    cfg = alembic_config(BACKEND / "alembic.ini", f"sqlite:///{path}")
    command.upgrade(cfg, "d3e5f7a9b1c2")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE analysis_drafts(private_payload TEXT)")
        db.execute("INSERT INTO analysis_drafts VALUES('retain')")
    with pytest.raises(Exception, match="[Aa]nalysis|分析"):
        command.upgrade(cfg, "head")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM analysis_drafts").fetchall() == [("retain",)]


def test_restore_schema_requires_analysis_receipt_columns():
    from app.services.sqlite_restore import REQUIRED_TABLE_COLUMNS
    assert {"user_id", "request_id", "fingerprint", "snapshots", "results", "receipt", "status", "claim_token", "lease_until", "expires_at"} <= REQUIRED_TABLE_COLUMNS.get("analysis_drafts", frozenset())


@pytest.mark.parametrize("index", ["tags", "analysis"])
async def test_restore_rejects_missing_unique_barriers(tmp_path, monkeypatch, index):
    from app.services.sqlite_restore import SQLiteRestoreManager, RestoreValidationError
    path = tmp_path / "barrier.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(path))
    cfg = alembic_config(BACKEND / "alembic.ini")
    await asyncio.to_thread(command.upgrade, cfg, "head")
    with sqlite3.connect(path) as db:
        if index == "tags":
            db.execute("DROP TABLE tags")
            db.execute("CREATE TABLE tags(id INTEGER PRIMARY KEY, name VARCHAR(50) NOT NULL, created_at DATETIME NOT NULL)")
        else:
            db.execute("ALTER TABLE analysis_drafts RENAME TO old_analysis")
            db.execute("CREATE TABLE analysis_drafts AS SELECT * FROM old_analysis")
            db.execute("DROP TABLE old_analysis")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    manager = SQLiteRestoreManager(live_db=path, upload_root=uploads, backup_root=tmp_path / "backups",
        expected_revision="e4f6a8b0c2d3", max_sql_bytes=1024**2)
    with pytest.raises(RestoreValidationError, match="唯一"):
        manager.validate_database(path)


def test_upgrade_rejects_missing_tag_unique_barrier(tmp_path, monkeypatch):
    path = tmp_path / "missing-tag-index.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(path))
    cfg = alembic_config(BACKEND / "alembic.ini")
    command.upgrade(cfg, "d3e5f7a9b1c2")
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE tags")
        db.execute("CREATE TABLE tags(id INTEGER PRIMARY KEY, name VARCHAR(50) NOT NULL, created_at DATETIME NOT NULL)")
    with pytest.raises(MigrationAuditRequiredError, match="[Tt]ag|标签"):
        command.upgrade(cfg, "head")


@pytest.mark.parametrize("table,columns", [("tags", "name"), ("analysis_drafts", "user_id,request_id")])
def test_runtime_schema_audit_rejects_partial_unique_barriers(tmp_path, table, columns):
    import sqlalchemy as sa
    from app.services.analysis_schema import require_analysis_unique_constraints
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'partial.db'}")
    try:
        with engine.begin() as db:
            db.exec_driver_sql('CREATE TABLE tags(id INTEGER PRIMARY KEY,name TEXT UNIQUE)')
            db.exec_driver_sql('CREATE TABLE analysis_drafts(id INTEGER PRIMARY KEY,user_id INTEGER,request_id TEXT,UNIQUE(user_id,request_id))')
            db.exec_driver_sql(f'DROP TABLE {table}')
            db.exec_driver_sql(f'CREATE TABLE {table}(id INTEGER PRIMARY KEY,name TEXT,user_id INTEGER,request_id TEXT)')
            db.exec_driver_sql(f'CREATE UNIQUE INDEX partial_barrier ON {table}({columns}) WHERE id > 0')
            with pytest.raises(MigrationAuditRequiredError, match=table):
                require_analysis_unique_constraints(db)
    finally:
        engine.dispose()


def test_analysis_downgrade_refuses_receipt_loss(tmp_path, monkeypatch):
    path = tmp_path / "downgrade.db"
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(path))
    cfg = alembic_config(BACKEND / "alembic.ini")
    command.upgrade(cfg, "head")
    with pytest.raises(RuntimeError, match="lose analysis application receipts"):
        command.downgrade(cfg, "d3e5f7a9b1c2")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("e4f6a8b0c2d3",)


@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
def test_prefix_unique_index_is_not_a_full_name_barrier(monkeypatch, dialect):
    from app.services import analysis_schema
    class Inspector:
        def get_unique_constraints(self, table):
            return [{"name": "uq_name", "column_names": ["name"], "duplicates_index": "uq_name"}]
        def get_indexes(self, table):
            return [{"name": "uq_name", "column_names": ["name"], "unique": True,
                     "dialect_options": {f"{dialect}_length": {"name": 10}}}]
    monkeypatch.setattr(analysis_schema.sa, "inspect", lambda connection: Inspector())
    with pytest.raises(MigrationAuditRequiredError, match="tags"):
        analysis_schema.require_analysis_unique_constraints(object(), tags_only=True)
