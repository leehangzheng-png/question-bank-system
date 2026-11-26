"""批次台账两表的列、CHECK、唯一键与就绪校验（P3 Task 1）。"""
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.database import Base
from app.exceptions import MigrationAuditRequiredError
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.services import schema_readiness

BATCH_COLUMNS = {
    'id', 'user_id', 'username', 'request_id', 'request_fingerprint', 'status',
    'corpus_root', 'source_version_policy', 'dedup_scope', 'duplicate_policy',
    'subject_id', 'tag_ids', 'total_items', 'succeeded_items', 'skipped_items',
    'failed_items', 'questions_expected', 'questions_imported', 'questions_skipped',
    'budget_snapshot', 'runtime_generation', 'claim_token', 'lease_until',
    'created_at', 'started_at', 'finished_at', 'error_code', 'auto_review', 'subject_map',
    'import_unknown_answers',
}
ITEM_COLUMNS = {
    'batch_id', 'ordinal', 'rel_path', 'abs_path', 'sha256', 'size_bytes', 'container',
    'status', 'skip_reason', 'skip_code', 'policy_decision', 'paired_with',
    'preview_questions', 'imported_questions', 'skipped_questions', 'unknown_answer_rows',
    'blocked_rows', 'numbering_markers', 'split_blocks', 'elapsed_sec', 'row_skip_codes',
    'session_id',
    'import_record_id', 'backup_id', 'error_code', 'error_message', 'subject_id',
}


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")

    @sa.event.listens_for(engine, 'connect')
    def _enable_fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()

    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO users(id,username,password_hash,role,created_at) "
            "VALUES (1,'admin','test-only','admin','2026-11-11 00:00:00')")
    yield engine
    engine.dispose()


def _batch_row(batch_id: str = 'a' * 32, **over):
    values = dict(
        id=batch_id, user_id=1, username='admin',
        # request_id 是幂等键：每个批次必须不同，否则撞 (user_id, request_id) 唯一约束
        request_id=batch_id, request_fingerprint='f' * 64, status='queued',
        corpus_root='E:/corpus',
        source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
        subject_id=1, tag_ids=[], total_items=0, succeeded_items=0, skipped_items=0,
        failed_items=0, questions_expected=0, questions_imported=0, questions_skipped=0,
        budget_snapshot={}, runtime_generation='g' * 32, created_at=datetime(2026, 11, 11),
    )
    values.update(over)
    return values


def _item_row(batch_id: str = 'a' * 32, ordinal: int = 1, sha: str = 'b' * 64, **over):
    values = dict(
        batch_id=batch_id, ordinal=ordinal, rel_path=f'x/{ordinal}.docx',
        abs_path=f'E:/corpus/x/{ordinal}.docx', sha256=sha, size_bytes=1024,
        container='docx', status='pending', preview_questions=0, imported_questions=0,
        skipped_questions=0, unknown_answer_rows=0, blocked_rows=0, numbering_markers=0,
        split_blocks=0, elapsed_sec=0.0, error_message=None,
    )
    values.update(over)
    return values


def test_batch_and_item_tables_exist_with_expected_columns(engine):
    inspector = sa.inspect(engine)
    assert {'import_batches', 'import_batch_items'} <= set(inspector.get_table_names())
    assert {c['name'] for c in inspector.get_columns('import_batches')} == BATCH_COLUMNS
    assert {c['name'] for c in inspector.get_columns('import_batch_items')} == ITEM_COLUMNS


def test_item_unique_keys_are_declared(engine):
    inspector = sa.inspect(engine)
    uniques = {tuple(sorted(u['column_names']))
               for u in inspector.get_unique_constraints('import_batch_items')}
    assert ('batch_id', 'ordinal') in uniques
    assert ('batch_id', 'sha256') not in uniques
    indexes = {tuple(sorted(i['column_names']))
               for i in inspector.get_indexes('import_batch_items')}
    assert ('batch_id', 'sha256') in indexes


def test_item_status_is_constrained(engine):
    with engine.begin() as conn:
        conn.execute(sa.insert(ImportBatch), _batch_row())
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatchItem), _item_row(status='done'))


def test_batch_status_is_constrained(engine):
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatch), _batch_row(status='paused'))


def test_same_sha256_may_appear_twice_as_byte_identical_copies(engine):
    """副本要能各占一行：唯一键会让"目录里有同字节文件"直接 500（复审 I-5）。"""
    with engine.begin() as conn:
        conn.execute(sa.insert(ImportBatch), _batch_row())
        conn.execute(sa.insert(ImportBatchItem), _item_row(ordinal=1))
        conn.execute(sa.insert(ImportBatchItem), _item_row(ordinal=2))
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(ImportBatchItem)).scalar() == 2


def test_same_sha256_in_different_batches_is_allowed(engine):
    with engine.begin() as conn:
        conn.execute(sa.insert(ImportBatch), _batch_row('a' * 32))
        conn.execute(sa.insert(ImportBatch), _batch_row('c' * 32))
        conn.execute(sa.insert(ImportBatchItem), _item_row('a' * 32, ordinal=1))
        conn.execute(sa.insert(ImportBatchItem), _item_row('c' * 32, ordinal=1))
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(ImportBatchItem)).scalar() == 2


def test_item_requires_existing_batch(engine):
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatchItem), _item_row(batch_id='d' * 32))


def test_same_user_and_request_id_cannot_create_two_batches(engine):
    """Task 3 的幂等创建依赖这条唯一键：同一 request_id 重复提交必须回到同一批次。"""
    shared = 's' * 32
    with engine.begin() as conn:
        conn.execute(sa.insert(ImportBatch), _batch_row('a' * 32, request_id=shared))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatch), _batch_row('e' * 32, request_id=shared))


def test_policy_and_decision_checks_are_enforced(engine):
    with engine.begin() as conn:
        conn.execute(sa.insert(ImportBatch), _batch_row())
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatch), _batch_row('f' * 32, source_version_policy='both'))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatchItem), _item_row(policy_decision='guess'))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.insert(ImportBatchItem), _item_row(ordinal=0))


def test_migration_head_chains_from_analysis_drafts():
    backend = Path(__file__).resolve().parents[1]
    revisions = {}
    for path in (backend / 'alembic' / 'versions').glob('*.py'):
        text = path.read_text(encoding='utf-8')
        rev = re.search(r"^revision(?::\s*str)?\s*=\s*['\"]([^'\"]+)", text, re.M)
        down = re.search(r"^down_revision(?:\s*:\s*[^=]+)?\s*=\s*['\"]?([^'\"\n]+)", text, re.M)
        if rev:
            revisions[rev[1]] = (down[1].strip("'\" ") if down and down[1] != 'None' else None)
    children = {v for v in revisions.values() if v}
    heads = [k for k, v in revisions.items() if k not in children]
    assert len(heads) == 1, f'迁移出现分叉 head: {heads}'
    # 台账这一步现在占三个 revision：形状冻结的 a8c0e2f4b6d8（已应用过，不可改）、
    # b7d9f1a3c5e7（逐行原因码 + 副本共存）与 c4e6a8b0d2f4（科目路由）。
    # 链必须单线接在解析草稿之后。
    assert revisions['a8c0e2f4b6d8'] == 'e4f6a8b0c2d3'
    assert revisions['b7d9f1a3c5e7'] == 'a8c0e2f4b6d8'
    assert revisions['c4e6a8b0d2f4'] == 'b7d9f1a3c5e7'
    # d5f7a9c1e3b2：答案未知的行也可以入库（每批次显式开关，默认关）。
    # e6a8b0c2d4f6：难度判档表（认知负荷 v2.4 的四维分/档位/依据）。
    assert revisions['d5f7a9c1e3b2'] == 'c4e6a8b0d2f4'
    assert revisions['e6a8b0c2d4f6'] == 'd5f7a9c1e3b2'
    # f7c1d3e5a9b2：收藏夹（个人收藏夹 + 收藏项）。
    assert revisions['f7c1d3e5a9b2'] == 'e6a8b0c2d4f6'
    # b2d4f6a8c0e1：收藏夹分享链接。
    assert revisions['b2d4f6a8c0e1'] == 'f7c1d3e5a9b2'
    # c7e9b1d3f5a7：标签合并台账（合并记录 + 撤销）。
    assert revisions['c7e9b1d3f5a7'] == 'b2d4f6a8c0e1'
    # c9d1e3f5a7b2：台账补记合并前 source 的完整题号（撤销要按它恢复交集题），
    # 并把该列为 NULL/空串的历史行归一成 '[]'。
    assert revisions['c9d1e3f5a7b2'] == 'c7e9b1d3f5a7'
    # f1a3c5e7b9d2：手动错题本表（与自动作答记录解耦）。
    assert revisions['f1a3c5e7b9d2'] == 'c9d1e3f5a7b2'
    assert heads == ['f1a3c5e7b9d2']


def test_schema_readiness_reports_missing_batch_tables(tmp_path):
    """缺批次台账唯一键时必须给出中文项名，而不是让恢复/启动裸奔。"""
    path = tmp_path / 'noindex.db'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE import_batch_items (batch_id TEXT, ordinal INTEGER, sha256 TEXT)')

    def execute(sql):
        with sqlite3.connect(path) as connection:
            return connection.execute(sql).fetchall()

    with pytest.raises(MigrationAuditRequiredError, match='缺少'):
        schema_readiness.require_sqlite_constraints(execute)