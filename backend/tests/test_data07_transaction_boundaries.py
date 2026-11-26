"""DATA-07 transaction and cache visibility regressions."""

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, install_sqlite_foreign_keys
from app.api.tags import create_tag, delete_tag, list_tags, update_tag
from app.api import imports
from app.api import tags as tag_api
from app.api import analyze as analyze_api
from app.exceptions import ConflictError
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.user import User
from app.schemas.tag import TagCreate, TagUpdate
from app.schemas.import_schema import QuickImportRequest
from app.services.cache_service import CACHE_TAG_LIST, cache
from app.services.import_commit import resolve_import_targets
from app.services.sqlite_fk_audit import audit_sqlite_foreign_keys
from app.services.subject_service import subject_service
from app.services.tag_cache import tag_cache
from tests.conftest import create_test_question, create_test_subject


@pytest.mark.asyncio
async def test_tag_cache_refilled_before_commit_is_invalidated_after_commit(tmp_path):
    """A concurrent reader may repopulate old data while a tag write is pending."""
    cache.clear()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker() as writer, maker() as reader:
            await create_tag(TagCreate(name="Durable"), writer, None)
            assert cache.get(CACHE_TAG_LIST) is None
            assert (await list_tags(reader)).data == []
            await reader.rollback()
            await writer.commit()
            assert [tag.name for tag in (await list_tags(reader)).data] == ["Durable"]
    finally:
        cache.clear()
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation,expected", [("update", "Renamed"), ("delete", None)])
async def test_tag_update_and_delete_evict_refill_after_commit(tmp_path, operation, expected):
    cache.clear()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker() as setup:
            setup.add(Tag(name="Old"))
            await setup.commit()
        async with maker() as writer, maker() as reader:
            tag_id = (await writer.get(Tag, 1)).id
            if operation == "update":
                await update_tag(tag_id, TagUpdate(name="Renamed"), writer, None)
            else:
                await delete_tag(tag_id, writer, None)
            assert [tag.name for tag in (await list_tags(reader)).data] == ["Old"]
            await reader.rollback()
            await writer.commit()
            names = [tag.name for tag in (await list_tags(reader)).data]
            assert names == ([expected] if expected else [])
    finally:
        cache.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_tag_write_rollback_does_not_claim_committed_change(tmp_path):
    cache.clear()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker() as writer, maker() as reader:
            await create_tag(TagCreate(name="Discarded"), writer, None)
            assert (await list_tags(reader)).data == []
            await reader.rollback()
            await writer.rollback()
            assert cache.get(CACHE_TAG_LIST) == []
            await writer.get(Tag, 1)
            await writer.commit()
            assert cache.get(CACHE_TAG_LIST) == []
            assert (await list_tags(reader)).data == []
    finally:
        cache.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_tag_savepoint_release_does_not_count_as_outer_commit(tmp_path):
    cache.clear()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker() as writer, maker() as reader:
            await writer.begin()
            await writer.execute(text("BEGIN"))
            nested = await writer.begin_nested()
            await create_tag(TagCreate(name="Nested"), writer, None)
            await nested.commit()
            assert (await list_tags(reader)).data == []
            await reader.rollback()
            await writer.commit()
            assert [tag.name for tag in (await list_tags(reader)).data] == ["Nested"]
    finally:
        cache.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_write_target_uses_mysql_current_locked_read():
    """An auth query may have opened a stale repeatable-read snapshot."""
    class CapturingSession:
        statement = None

        async def scalar(self, statement):
            self.statement = statement
            return 1

    db = CapturingSession()
    subject_id, tags = await resolve_import_targets(db, 1, [])
    assert subject_id == 1 and tags == []
    sql = str(db.statement.compile(dialect=mysql.dialect()))
    assert sql.endswith("FOR UPDATE"), sql


def test_historical_orphan_audit_is_read_only_and_bounded(tmp_path):
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE parents(id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE children(id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parents(id))")
        connection.executemany("INSERT INTO children(id, parent_id) VALUES (?, ?)", [(1, 101), (2, 102)])
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = audit_sqlite_foreign_keys(database, sample_limit=1)
    assert result == {
        "orphan_count": 2,
        "samples": [{"table": "children", "rowid": 1, "parent": "parents", "fk_id": 0}],
        "sample_limit": 1,
        "schema_errors": [],
        "audit_complete": True,
        "samples_truncated": True,
    }
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_historical_orphan_audit_rejects_missing_or_invalid_target(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        audit_sqlite_foreign_keys(missing)
    assert not missing.exists()
    invalid = tmp_path / "invalid.db"
    invalid.write_bytes(b"not sqlite")
    with pytest.raises(ValueError, match="not a SQLite"):
        audit_sqlite_foreign_keys(invalid)


def test_orphan_audit_cli_runs_from_other_directory_and_signals_findings(tmp_path):
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE parents(id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE children(id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parents(id))")
        connection.execute("INSERT INTO children VALUES (1, 999)")
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    tool = Path(__file__).resolve().parents[1] / "tools" / "audit_foreign_keys.py"
    result = subprocess.run([sys.executable, str(tool), str(database), "--sample-limit", "1"],
        cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 2, result.stderr
    assert json.loads(result.stdout)["orphan_count"] == 1
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


@pytest.mark.asyncio
async def test_quick_import_holds_target_until_question_commit(tmp_path, monkeypatch):
    import app.database as database_module
    from app.services import backup_service as backup_module

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 5})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker.begin() as setup:
            setup.add(Subject(id=1, name="Target"))
            setup.add(User(id=9, username="owner", password_hash="x", role="admin"))
        monkeypatch.setattr(database_module, "async_session_factory", maker)
        monkeypatch.setattr(backup_module.backup_service, "create", AsyncMock(return_value=None))
        original = imports.resolve_import_targets
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def held(*args, **kwargs):
            nonlocal calls
            result = await original(*args, **kwargs)
            calls += 1
            if calls == 2:
                entered.set()
                await release.wait()
            return result

        monkeypatch.setattr(imports, "resolve_import_targets", held)
        body = QuickImportRequest(subject_id=1, questions=[{
            "index": 1, "type": 5, "token": "manual", "content": "Question",
            "content_full": "Question", "answer": "A",
        }])
        task = asyncio.create_task(imports.quick_import(body, SimpleNamespace(id=9)))
        await asyncio.wait_for(entered.wait(), 5)

        async def remove_target():
            async with maker() as db:
                await subject_service.delete(db, 1)
                await db.commit()

        deletion = asyncio.create_task(remove_target())
        try:
            await asyncio.sleep(0.1)
            assert not deletion.done(), "target deletion must wait for the import write transaction"
        finally:
            release.set()
        await asyncio.wait_for(task, 5)
        with pytest.raises(ConflictError, match="仍有题目"):
            await asyncio.wait_for(deletion, 5)
        async with maker() as db:
            assert (await db.get(Question, 1)).subject_id == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_tag_rename_unique_race_rolls_back_as_conflict(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with maker.begin() as setup:
            setup.add_all([Tag(id=1, name="Taken"), Tag(id=2, name="Rename me")])
        # The preflight query may have seen an older snapshot. The unique
        # constraint is the final authority at flush.
        monkeypatch.setattr(tag_api.tag_repo, "name_exists", AsyncMock(return_value=False))
        async with maker() as writer:
            with pytest.raises(ConflictError, match="已存在"):
                await update_tag(2, TagUpdate(name="Taken"), writer, None)
            assert not writer.in_transaction()
        async with maker() as reader:
            assert (await reader.get(Tag, 2)).name == "Rename me"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_batch_analysis_tag_creation_uses_commit_aware_cache(
    client, db_session, auth_headers, monkeypatch,
):
    cache.clear()
    try:
        subject = await create_test_subject(client, headers=auth_headers)
        question = await create_test_question(client, subject["id"], headers=auth_headers)

        @asynccontextmanager
        async def test_session():
            yield db_session

        async def fake_analyze(_content, _question_type, _options):
            return {"knowledge_points": [], "suggested_tags": ["Fresh tag"], "suggested_subject": "", "difficulty_assessment": 3}

        monkeypatch.setattr(analyze_api, "async_session_factory", test_session)
        monkeypatch.setattr(analyze_api.suggest_service, "analyze", fake_analyze)
        assert (await client.get("/api/tags/")).json()["data"] == []
        generation = tag_cache.generation
        response = await client.post("/api/analyze/batch", json={
            "question_ids": [question["id"]], "apply": True, "request_id": "962d9725-15b9-4d7b-833d-56cd91d1cbee",
        }, headers=auth_headers)
        assert response.status_code == 200, response.text
        assert tag_cache.generation >= generation + 1
        assert [tag["name"] for tag in (await client.get("/api/tags/")).json()["data"]] == ["Fresh tag"]
    finally:
        cache.clear()


def test_orphan_audit_reports_legacy_fk_mismatch_without_hiding_other_tables(tmp_path):
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT)")
        connection.execute("CREATE TABLE share_links(user_name TEXT REFERENCES users(username))")
        connection.execute("CREATE TABLE parents(id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE children(parent_id INTEGER REFERENCES parents(id))")
        connection.execute("INSERT INTO children VALUES (99)")
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = audit_sqlite_foreign_keys(database)
    assert result["orphan_count"] == 1
    assert result["samples"][0]["table"] == "children"
    assert result["audit_complete"] is False
    assert result["schema_errors"] == [{"table": "share_links", "error": "foreign key mismatch"}]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
