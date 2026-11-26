"""批次台账迁移：从上一 head 升上来即得两表与约束；降级必须拒绝（台账是历史）。"""
import asyncio
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import settings

BACKEND = Path(__file__).resolve().parents[1]
PREVIOUS_HEAD = 'e4f6a8b0c2d3'
MIDDLE_HEAD = 'a8c0e2f4b6d8'
NEW_HEAD = 'c4e6a8b0d2f4'
UNKNOWN_HEAD = 'd5f7a9c1e3b2'
DIFFICULTY_HEAD = 'e6a8b0c2d4f6'
FAVORITES_HEAD = 'f7c1d3e5a9b2'
LATEST_HEAD = 'f1a3c5e7b9d2'
ROW_CODES_HEAD = 'b7d9f1a3c5e7'


def _config(tmp_path, db_path):
    config = Config(str(BACKEND / 'alembic.ini'))
    config.set_main_option('script_location', str(BACKEND / 'alembic'))
    config.set_main_option('sqlalchemy.url', f'sqlite:///{db_path}')
    return config


def _seed_old_rows(db_path):
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users(id,username,password_hash,role,created_at) "
            "VALUES (1,'old-admin','test-only','admin','2026-11-01 00:00:00')")
        connection.execute(
            "INSERT INTO subjects(id,name,parent_id,sort,created_at) "
            "VALUES (1,'旧科目',NULL,0,'2026-11-01 00:00:00')")
        connection.commit()


@pytest.mark.asyncio
async def test_upgrade_from_previous_head_creates_ledger_tables(tmp_path, monkeypatch):
    db_path = tmp_path / 'p3.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, PREVIOUS_HEAD)
    await asyncio.to_thread(_seed_old_rows, db_path)

    await asyncio.to_thread(command.upgrade, config, 'head')

    with sqlite3.connect(db_path) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'import_batches', 'import_batch_items'} <= tables
        assert connection.execute('SELECT version_num FROM alembic_version').fetchone()[0] == LATEST_HEAD
        assert connection.execute('SELECT username FROM users WHERE id=1').fetchone() == ('old-admin',)

        columns = {row[1] for row in connection.execute('PRAGMA table_info(import_batch_items)')}
        assert {'policy_decision', 'paired_with', 'backup_id', 'numbering_markers',
                'row_skip_codes', 'error_code'} <= columns
        indexes = {row[1] for row in connection.execute(
            "PRAGMA index_list(import_batch_items)")}
        assert 'ix_import_batch_item_digest' in indexes

        # CHECK 与唯一键在迁移后的库里真实生效
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO import_batches(id,user_id,username,request_id,request_fingerprint,"
                "status,corpus_root,source_version_policy,dedup_scope,duplicate_policy,subject_id,"
                "tag_ids,total_items,succeeded_items,skipped_items,failed_items,questions_expected,"
                "questions_imported,questions_skipped,budget_snapshot,runtime_generation,created_at) "
                "VALUES ('a'*32,1,'old-admin','r','f','paused','E:/c','analysis_only','global','skip',"
                "1,'[]',0,0,0,0,0,0,0,'{}','g','2026-11-11 00:00:00')")
        connection.execute(
            "INSERT INTO import_batches(id,user_id,username,request_id,request_fingerprint,"
            "status,corpus_root,source_version_policy,dedup_scope,duplicate_policy,subject_id,"
            "tag_ids,total_items,succeeded_items,skipped_items,failed_items,questions_expected,"
            "questions_imported,questions_skipped,budget_snapshot,runtime_generation,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ('b' * 32, 1, 'old-admin', 'b' * 32, 'f' * 64, 'queued', 'E:/c', 'analysis_only',
             'global', 'skip', 1, '[]', 0, 0, 0, 0, 0, 0, 0, '{}', 'g' * 32, '2026-11-11 00:00:00'))
        item = ("INSERT INTO import_batch_items(batch_id,ordinal,rel_path,abs_path,sha256,"
                "size_bytes,container,status,policy_decision,preview_questions,imported_questions,"
                "skipped_questions,unknown_answer_rows,blocked_rows,numbering_markers,split_blocks,"
                "elapsed_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        connection.execute(item, ('b' * 32, 1, 'x/1.docx', 'E:/c/x/1.docx', 'c' * 64, 10, 'docx',
                                  'pending', 'include', 0, 0, 0, 0, 0, 0, 0, 0.0))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(item, ('b' * 32, 1, 'x/1.docx', 'E:/c/x/1.docx', 'd' * 64, 10, 'docx',
                                      'pending', 'include', 0, 0, 0, 0, 0, 0, 0, 0.0))
        # (batch_id, sha256) 不再是唯一键：目录里两份逐字节相同的原件要各占一行
        # （复审 I-5），副本由计划器聚合成 duplicate_bytes 跳过。
        connection.execute(item, ('b' * 32, 2, 'x/2.docx', 'E:/c/x/2.docx', 'c' * 64, 10, 'docx',
                                  'skipped', 'duplicate_bytes', 0, 0, 0, 0, 0, 0, 0, 0.0))
        connection.commit()

    # 重复 upgrade 必须幂等
    await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM import_batches').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_downgrade_allows_empty_ledger_but_refuses_real_history(tmp_path, monkeypatch):
    """空台账可降级（迁移演练、离线副本预演需要）；一旦有内容就必须拒绝丢弃。"""
    db_path = tmp_path / 'p3-down.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, 'head')

    await asyncio.to_thread(command.downgrade, config, PREVIOUS_HEAD)
    with sqlite3.connect(db_path) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert 'import_batches' not in tables and 'import_batch_items' not in tables

    await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO import_batches(id,user_id,username,request_id,request_fingerprint,"
            "status,corpus_root,source_version_policy,dedup_scope,duplicate_policy,subject_id,"
            "tag_ids,total_items,succeeded_items,skipped_items,failed_items,questions_expected,"
            "questions_imported,questions_skipped,budget_snapshot,runtime_generation,created_at,"
            "auto_review) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ('b' * 32, 1, 'admin', 'r' * 32, 'f' * 64, 'completed', 'E:/c', 'analysis_only',
             'global', 'skip', 1, '[]', 0, 0, 0, 0, 0, 0, 0, '{}', 'g' * 32,
             '2026-11-11 00:00:00', 1))
        connection.commit()

    with pytest.raises(RuntimeError, match='ledger'):
        await asyncio.to_thread(command.downgrade, config, PREVIOUS_HEAD)
    with sqlite3.connect(db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM import_batches').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_frozen_shape_upgrades_to_row_codes_without_losing_rows(tmp_path, monkeypatch):
    """停在 a8c0e2f4b6d8 的库必须能一路升到当前 head（row_skip_codes 由 b7d9f1a3c5e7 引入），
    且台账行不丢。

    复审 N-5 的实质问题不是"这次有没有丢数据"，而是"旧形状有没有出路"。
    """
    db_path = tmp_path / 'p3-old-shape.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, MIDDLE_HEAD)

    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at)"
                           " VALUES (1,'old-admin','x','admin','2026-11-11 00:00:00')")
        columns = {row[1] for row in connection.execute(
            'PRAGMA table_info(import_batch_items)')}
        assert 'row_skip_codes' not in columns, '前置条件：停在冻结形状'
        uniques = _unique_index_columns(connection, 'import_batch_items')
        assert ('batch_id', 'sha256') in uniques, '前置条件：旧形状带摘要唯一键'
        connection.execute(_BATCH_INSERT, ('a' * 32, 1, 'old-admin', 'r' * 32, 'f' * 64,
                                           'completed', 'E:/c', 'analysis_only', 'global',
                                           'skip', 1, '[]', 1, 1, 0, 0, 3, 3, 0, '{}',
                                           'g' * 32, '2026-11-11 00:00:00', 1))
        connection.execute(
            "INSERT INTO import_batch_items(batch_id,ordinal,rel_path,abs_path,sha256,"
            "size_bytes,container,status,policy_decision,preview_questions,imported_questions,"
            "skipped_questions,unknown_answer_rows,blocked_rows,numbering_markers,split_blocks,"
            "elapsed_sec,import_record_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ('a' * 32, 1, 'x/1.docx', 'E:/c/x/1.docx', 'c' * 64, 10, 'docx', 'imported',
             'include', 3, 3, 0, 0, 0, 3, 3, 1.5, 7))
        connection.commit()

    await asyncio.to_thread(command.upgrade, config, NEW_HEAD)

    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT rel_path, import_record_id, row_skip_codes FROM import_batch_items").fetchone()
        assert row == ('x/1.docx', 7, '{}'), '升级必须把原行原样搬过来'
        types = {r[1]: r[2] for r in connection.execute('PRAGMA table_info(import_batch_items)')}
        assert types['skip_code'].upper().startswith('VARCHAR(40)')
        uniques = _unique_index_columns(connection, 'import_batch_items')
        assert ('batch_id', 'sha256') not in uniques, f'摘要唯一键没被去掉：{uniques}'
        indexes = {tuple(sorted(_index_columns(connection, name)))
                   for name in _index_names(connection, 'import_batch_items')}
        assert ('batch_id', 'sha256') in indexes
        # CHECK 现在要接受 duplicate_bytes，副本行才记得下来
        connection.execute(
            "INSERT INTO import_batch_items(batch_id,ordinal,rel_path,abs_path,sha256,"
            "size_bytes,container,status,policy_decision,preview_questions,imported_questions,"
            "skipped_questions,unknown_answer_rows,blocked_rows,numbering_markers,split_blocks,"
            "elapsed_sec,skip_code) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ('a' * 32, 2, 'x/2.docx', 'E:/c/x/2.docx', 'c' * 64, 10, 'docx', 'skipped',
             'duplicate_bytes', 0, 0, 0, 0, 0, 0, 0, 0.0, 'pair_merge_not_implemented'))
        connection.commit()


@pytest.mark.asyncio
async def test_replaying_head_on_the_already_new_shape_is_a_no_op(tmp_path, monkeypatch):
    """本机正式库被就地重放过新形状：再跑一次 upgrade head 不得改表、不得报错。"""
    db_path = tmp_path / 'p3-new-shape.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, DIFFICULTY_HEAD)
    with sqlite3.connect(db_path) as connection:
        before = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='import_batch_items'").fetchone()[0]
    await asyncio.to_thread(command.upgrade, config, DIFFICULTY_HEAD)
    with sqlite3.connect(db_path) as connection:
        after = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='import_batch_items'").fetchone()[0]
        assert connection.execute('SELECT version_num FROM alembic_version').fetchone()[0]             == DIFFICULTY_HEAD
    assert before == after


@pytest.mark.asyncio
async def test_row_codes_shape_upgrades_to_subject_routing(tmp_path, monkeypatch):
    """停在 b7d9f1a3c5e7 的库必须能升到 c4e6a8b0d2f4，且原行原样、重放 no-op。

    这不是假想场景：本机正式库现在就是 b7d9f1a3c5e7。同时钉三件容易漏的事——
    旧形状的库升级后新列要有默认值（老 INSERT 语句不带新列也不能炸）、
    已有台账行的 subject_id 必须是 NULL（不能凭空编造「当初进了哪个科目」）、
    路由事实一旦落下就不许降级。
    """
    db_path = tmp_path / 'routing.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, ROW_CODES_HEAD)

    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at)"
                           " VALUES (1,'admin','x','admin','2026-11-11 00:00:00')")
        batches = {row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
        items = {row[1] for row in connection.execute('PRAGMA table_info(import_batch_items)')}
        assert 'subject_map' not in batches and 'subject_id' not in items, '前置条件：停在 row_skip_codes 形状'
        connection.execute(_BATCH_INSERT, ('a' * 32, 1, 'admin', 'r' * 32, 'f' * 64, 'completed',
                                           'E:/c', 'analysis_only', 'global', 'skip', 1, '[]',
                                           1, 1, 0, 0, 3, 3, 0, '{}', 'g' * 32,
                                           '2026-11-11 00:00:00', 1))
        connection.execute(
            "INSERT INTO import_batch_items(batch_id,ordinal,rel_path,abs_path,sha256,"
            "size_bytes,container,status,policy_decision,preview_questions,imported_questions,"
            "skipped_questions,unknown_answer_rows,blocked_rows,numbering_markers,split_blocks,"
            "elapsed_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ('a' * 32, 1, '培优专题/专题1.1 甲.docx', 'E:/c/甲.docx', 'c' * 64, 10, 'docx',
             'imported', 'include', 3, 3, 0, 0, 0, 3, 3, 1.5))
        connection.commit()

    await asyncio.to_thread(command.upgrade, config, NEW_HEAD)

    with sqlite3.connect(db_path) as connection:
        batches = {row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
        items = {row[1] for row in connection.execute('PRAGMA table_info(import_batch_items)')}
        assert {'subject_map'} <= batches and {'subject_id'} <= items
        assert connection.execute('SELECT subject_map FROM import_batches').fetchone() == ('{}',)
        assert connection.execute('SELECT subject_id FROM import_batch_items').fetchone() == (None,), \
            '旧行不能凭空获得科目归属'
        # 老 INSERT 语句不带新列也必须能插入：subject_map 要有 server_default
        connection.execute(_BATCH_INSERT, ('b' * 32, 1, 'admin', 'q' * 32, 'f' * 64, 'queued',
                                           'E:/c', 'analysis_only', 'global', 'skip', 1, '[]',
                                           0, 0, 0, 0, 0, 0, 0, '{}', 'h' * 32,
                                           '2026-11-11 00:00:00', 1))
        connection.commit()

    await asyncio.to_thread(command.upgrade, config, NEW_HEAD)
    with sqlite3.connect(db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM import_batches').fetchone()[0] == 2

    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE import_batch_items SET subject_id=1")
        connection.execute("UPDATE import_batches SET subject_map='{\"培优专题\":1}'")
        connection.commit()
    with pytest.raises(RuntimeError, match='路由事实'):
        await asyncio.to_thread(command.downgrade, config, ROW_CODES_HEAD)
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE import_batch_items SET subject_id=NULL")
        connection.execute("UPDATE import_batches SET subject_map='{}'")
        connection.commit()
    await asyncio.to_thread(command.downgrade, config, ROW_CODES_HEAD)
    with sqlite3.connect(db_path) as connection:
        assert 'subject_map' not in {row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
        assert 'subject_id' not in {row[1] for row in connection.execute('PRAGMA table_info(import_batch_items)')}


@pytest.mark.asyncio
async def test_downgrade_refuses_when_copies_would_collide(tmp_path, monkeypatch):
    db_path = tmp_path / 'p3-down-dup.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, NEW_HEAD)
    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at)"
                           " VALUES (1,'admin','x','admin','2026-11-11 00:00:00')")
        connection.execute(_BATCH_INSERT, ('a' * 32, 1, 'admin', 'r' * 32, 'f' * 64,
                                           'completed', 'E:/c', 'analysis_only', 'global',
                                           'skip', 1, '[]', 2, 1, 1, 0, 2, 2, 0, '{}',
                                           'g' * 32, '2026-11-11 00:00:00', 1))
        for ordinal in (1, 2):
            connection.execute(
                "INSERT INTO import_batch_items(batch_id,ordinal,rel_path,abs_path,sha256,"
                "size_bytes,container,status,policy_decision,preview_questions,"
                "imported_questions,skipped_questions,unknown_answer_rows,blocked_rows,"
                "numbering_markers,split_blocks,elapsed_sec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ('a' * 32, ordinal, f'x/{ordinal}.docx', f'E:/c/x/{ordinal}.docx', 'c' * 64,
                 10, 'docx', 'imported' if ordinal == 1 else 'skipped',
                 'include' if ordinal == 1 else 'duplicate_bytes', 0, 0, 0, 0, 0, 0, 0, 0.0))
        connection.commit()

    with pytest.raises(RuntimeError, match='uniqueness'):
        await asyncio.to_thread(command.downgrade, config, MIDDLE_HEAD)


def _index_names(connection, table):
    return [row[1] for row in connection.execute(f'PRAGMA index_list({table})')]


def _unique_index_columns(connection, table):
    """只看 PRAGMA index_list 里 unique=1 的那些：普通索引不算唯一键。"""
    out = set()
    for name, unique in ((row[1], row[2]) for row in
                         connection.execute(f'PRAGMA index_list({table})')):
        if unique:
            out.add(tuple(sorted(row[2] for row in
                                 connection.execute(f'PRAGMA index_info({name!r})'))))
    return out


def _index_columns(connection, name):
    return [row[2] for row in connection.execute(f'PRAGMA index_info({name!r})')]


_BATCH_INSERT = (
    "INSERT INTO import_batches(id,user_id,username,request_id,request_fingerprint,status,"
    "corpus_root,source_version_policy,dedup_scope,duplicate_policy,subject_id,tag_ids,"
    "total_items,succeeded_items,skipped_items,failed_items,questions_expected,"
    "questions_imported,questions_skipped,budget_snapshot,runtime_generation,created_at,"
    "auto_review) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")

@pytest.mark.asyncio
async def test_routing_shape_upgrades_to_unknown_answer_switch(tmp_path, monkeypatch):
    """停在 c4e6a8b0d2f4 的库升到 d5f7a9c1e3b2：新列默认 False，老行保持 False，重放 no-op。

    这不是假想场景：本机正式库现在就是 c4e6a8b0d2f4。开关本身是"要不要把答案未知的行
    也收进库"，默认必须等于 P3 语义（False），旧批次更不能因为升级凭空变成 True。
    """
    db_path = tmp_path / 'unknown.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(db_path))
    config = _config(tmp_path, db_path)
    await asyncio.to_thread(command.upgrade, config, NEW_HEAD)

    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO users(id,username,password_hash,role,created_at)"
                           " VALUES (1,'admin','x','admin','2026-11-11 00:00:00')")
        batches = {row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
        assert 'import_unknown_answers' not in batches, '前置条件：停在科目路由形状'
        connection.execute(_BATCH_INSERT, ('a' * 32, 1, 'admin', 'r' * 32, 'f' * 64, 'completed',
                                           'E:/c', 'analysis_only', 'global', 'skip', 1, '[]',
                                           1, 1, 0, 0, 3, 3, 0, '{}', 'g' * 32,
                                           '2026-11-11 00:00:00', 1))
        connection.commit()

    await asyncio.to_thread(command.upgrade, config, UNKNOWN_HEAD)
    with sqlite3.connect(db_path) as connection:
        columns = {row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
        assert 'import_unknown_answers' in columns
        assert connection.execute('SELECT import_unknown_answers FROM import_batches').fetchone() == (0,), \
            '旧批次不能因为升级变成"答案未知也入库"'
        # 老 INSERT 语句不带新列也必须能插入：要有 server_default
        connection.execute(_BATCH_INSERT, ('b' * 32, 1, 'admin', 'q' * 32, 'f' * 64, 'queued',
                                           'E:/c', 'analysis_only', 'global', 'skip', 1, '[]',
                                           0, 0, 0, 0, 0, 0, 0, '{}', 'h' * 32,
                                           '2026-11-12 00:00:00', 1))
        connection.commit()

    with sqlite3.connect(db_path) as connection:
        before = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='import_batches'").fetchone()[0]
    await asyncio.to_thread(command.upgrade, config, UNKNOWN_HEAD)
    with sqlite3.connect(db_path) as connection:
        after = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='import_batches'").fetchone()[0]
        assert connection.execute('SELECT version_num FROM alembic_version').fetchone()[0] == UNKNOWN_HEAD
    assert before == after, '已是新形状时必须整体跳过'

    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE import_batches SET import_unknown_answers=1 WHERE id=?", ('b' * 32,))
        connection.commit()
    with pytest.raises(RuntimeError, match='答案未知的行也入库'):
        await asyncio.to_thread(command.downgrade, config, NEW_HEAD)
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE import_batches SET import_unknown_answers=0")
        connection.commit()
    await asyncio.to_thread(command.downgrade, config, NEW_HEAD)
    with sqlite3.connect(db_path) as connection:
        assert 'import_unknown_answers' not in {
            row[1] for row in connection.execute('PRAGMA table_info(import_batches)')}
