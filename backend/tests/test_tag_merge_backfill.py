"""Historical source recovery uses real SQLite copies; unsafe evidence never writes."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'backfill_tag_merge_sources.py'


def connect(path):
    return sqlite3.connect(path)


def query(path, sql):
    with connect(path) as db:
        return db.execute(sql).fetchall()


def change(path, sql):
    with connect(path) as db:
        db.executescript(sql)


@pytest.fixture
def history(tmp_path):
    baseline, target = tmp_path / 'before.db', tmp_path / 'target.db'
    change(baseline, '''
        CREATE TABLE questions (id INTEGER PRIMARY KEY, content TEXT, created_at TEXT);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
        CREATE TABLE question_tags (
            question_id INTEGER REFERENCES questions(id), tag_id INTEGER REFERENCES tags(id),
            PRIMARY KEY(question_id, tag_id));
        CREATE TABLE tag_merge_logs (
            id INTEGER PRIMARY KEY, source_tag_id INTEGER, source_name TEXT,
            target_tag_id INTEGER, target_name TEXT, question_ids TEXT,
            moved_count INTEGER, actor_id INTEGER, created_at TEXT, undone_at TEXT);
        INSERT INTO questions VALUES (1,'first','2026-11-01'),(2,'second','2026-11-01'),
            (3,'third','2026-11-01'),(4,'fourth','2026-11-01');
        INSERT INTO tags VALUES (10,'A'),(20,'B'),(30,'C');
        INSERT INTO question_tags VALUES (1,10),(2,10),(2,20),(3,20),(3,30),(4,30);
    ''')
    with connect(baseline) as source, connect(target) as destination:
        source.backup(destination)
    change(target, '''
        ALTER TABLE tag_merge_logs ADD COLUMN source_question_ids TEXT NOT NULL DEFAULT '[]';
        DELETE FROM question_tags;
        INSERT INTO question_tags VALUES (1,30),(2,30),(3,30),(4,30);
        DELETE FROM tags WHERE id IN (10,20);
        INSERT INTO tag_merge_logs VALUES
            (1,10,'A',20,'B','[1]',1,NULL,'2026-11-16 15:56:05',NULL,'[]'),
            (2,20,'B',30,'C','[1,2]',2,NULL,'2026-11-16 15:56:06',NULL,'[]');
    ''')
    return baseline, target


def run(history, *args):
    baseline, target = history
    return subprocess.run(
        [sys.executable, '-X', 'utf8', '-S', str(SCRIPT), '--baseline', str(baseline),
         '--target', str(target), *args], capture_output=True, text=True,
        encoding='utf-8', timeout=20,
    )


def test_default_dry_run_replays_chained_merges_without_writes(history):
    before = [path.read_bytes() for path in history]
    result = run(history)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['mode'] == 'dry-run'
    assert report['logs'] == report['would_update'] == 2
    assert report['overlap_associations'] == 2
    assert report['distinct_overlap_questions'] == 2
    assert report['relation_symmetric_difference'] == 0
    assert [row['source_question_ids'] for row in report['entries']] == [[1, 2], [1, 2, 3]]
    assert [row['overlap_question_ids'] for row in report['entries']] == [[2], [3]]
    assert [path.read_bytes() for path in history] == before


def test_apply_changes_only_complete_sources_and_is_idempotent(history):
    baseline, target = history
    baseline_bytes = baseline.read_bytes()
    unchanged_tables = {name: query(target, f'SELECT * FROM {name} ORDER BY 1,2')
                        for name in ('questions', 'tags', 'question_tags')}
    original_logs = query(target, 'SELECT id,question_ids,moved_count,created_at,undone_at FROM tag_merge_logs')
    first = run(history, '--apply')
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)['updated'] == 2
    assert query(target, 'SELECT source_question_ids FROM tag_merge_logs ORDER BY id') == [('[1,2]',), ('[1,2,3]',)]
    second = run(history, '--apply')
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)['updated'] == 0
    assert json.loads(second.stdout)['already_complete'] == 2
    assert baseline.read_bytes() == baseline_bytes
    assert query(target, 'SELECT id,question_ids,moved_count,created_at,undone_at FROM tag_merge_logs') == original_logs
    for name, rows in unchanged_tables.items():
        assert query(target, f'SELECT * FROM {name} ORDER BY 1,2') == rows


@pytest.mark.parametrize('sql', [
    "UPDATE tag_merge_logs SET undone_at='2026-11-18' WHERE id=2",
    "UPDATE tag_merge_logs SET created_at='2026-11-15 00:00:00' WHERE id=2",
    "UPDATE tag_merge_logs SET created_at='invalid' WHERE id=2",
    "UPDATE tag_merge_logs SET id=3 WHERE id=2",
    "UPDATE tag_merge_logs SET source_name='renamed' WHERE id=2",
    "UPDATE tag_merge_logs SET target_name='renamed' WHERE id=2",
    "UPDATE tag_merge_logs SET source_tag_id=10,source_name='A' WHERE id=2",
    "UPDATE tag_merge_logs SET target_tag_id=20 WHERE id=2",
    "UPDATE tag_merge_logs SET question_ids='[2,3]' WHERE id=2",
    "UPDATE tag_merge_logs SET moved_count=99 WHERE id=2",
    "UPDATE tag_merge_logs SET question_ids='[1,2,2]' WHERE id=2",
    "UPDATE tag_merge_logs SET question_ids='[true,2]' WHERE id=2",
    "UPDATE tag_merge_logs SET question_ids='null' WHERE id=2",
    "UPDATE tag_merge_logs SET source_question_ids='[1,2]' WHERE id=2",
    "UPDATE tag_merge_logs SET source_question_ids='[1,2,3,3]' WHERE id=2",
    "UPDATE tag_merge_logs SET source_question_ids='broken' WHERE id=2",
    "UPDATE tags SET name='modified' WHERE id=30",
    "DELETE FROM question_tags WHERE question_id=2",
    "INSERT INTO tags VALUES(99,'new tag')",
    "INSERT INTO questions VALUES(99,'new question','2026-11-18')",
    "UPDATE questions SET created_at='2026-11-18' WHERE id=2",
])
def test_unverifiable_history_fails_closed_without_partial_write(history, sql):
    change(history[1], sql)
    before = query(history[1], 'SELECT * FROM tag_merge_logs ORDER BY id')
    result = run(history, '--apply')
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert 'refused' in result.stderr.lower()
    assert query(history[1], 'SELECT * FROM tag_merge_logs ORDER BY id') == before


def test_nonempty_baseline_is_not_assumed_to_precede_all_merges(history):
    change(history[0], "INSERT INTO tag_merge_logs VALUES (1,1,'x',2,'y','[]',0,NULL,'2026-01-01',NULL)")
    result = run(history, '--apply')
    assert result.returncode == 2
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs') == [('[]',), ('[]',)]


def test_missing_source_column_requires_migration(history):
    change(history[1], 'ALTER TABLE tag_merge_logs DROP COLUMN source_question_ids')
    result = run(history, '--apply')
    assert result.returncode == 2
    assert 'source_question_ids' in result.stderr


@pytest.mark.parametrize('missing_index', [0, 1])
def test_nonexistent_database_is_never_created(history, missing_index):
    paths = list(history)
    paths[missing_index] = paths[missing_index].with_name('missing.db')
    result = run(paths, '--apply')
    assert result.returncode == 2
    assert not paths[missing_index].exists()


def test_same_file_is_refused(history):
    result = run((history[1], history[1]), '--apply')
    assert result.returncode == 2
    assert 'same' in result.stderr.lower()


def test_apply_and_dry_run_cannot_be_combined(history):
    result = run(history, '--apply', '--dry-run')
    assert result.returncode == 2
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs') == [('[]',), ('[]',)]


def test_failed_second_write_rolls_back_the_first(history):
    change(history[1], '''CREATE TRIGGER fail_second BEFORE UPDATE ON tag_merge_logs
        WHEN NEW.id=2 BEGIN SELECT RAISE(ABORT, 'second failed'); END;''')
    result = run(history, '--apply')
    assert result.returncode == 2
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs') == [('[]',), ('[]',)]


def test_trigger_cannot_silently_change_question_relations(history):
    change(history[1], '''CREATE TRIGGER damage AFTER UPDATE ON tag_merge_logs BEGIN
        DELETE FROM question_tags WHERE question_id=1; END;''')
    result = run(history, '--apply')
    assert result.returncode == 2
    assert query(history[1], 'SELECT question_id FROM question_tags ORDER BY question_id') == [(1,), (2,), (3,), (4,)]
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs') == [('[]',), ('[]',)]


def test_full_overlap_is_recovered_even_when_no_question_was_moved(history):
    change(history[0], 'INSERT INTO question_tags VALUES (1,20)')
    change(history[1], "UPDATE tag_merge_logs SET question_ids='[]',moved_count=0 WHERE id=1")
    result = run(history, '--apply')
    assert result.returncode == 0, result.stderr
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs WHERE id=1') == [('[1,2]',)]
    assert json.loads(result.stdout)['entries'][0]['overlap_question_ids'] == [1, 2]


def test_empty_source_can_be_valid_and_needs_no_write(history):
    change(history[0], "INSERT INTO tags VALUES (40,'empty')")
    change(history[1], '''INSERT INTO tag_merge_logs VALUES
        (3,40,'empty',30,'C','[]',0,NULL,'2026-11-16 15:56:07',NULL,'[]')''')
    result = run(history, '--apply')
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['updated'] == 2
    assert report['already_complete'] == 1
    assert report['entries'][2]['source_question_ids'] == []


def test_existing_full_set_with_different_order_is_preserved(history):
    change(history[1], "UPDATE tag_merge_logs SET source_question_ids='[2, 1]' WHERE id=1")
    result = run(history, '--apply')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['updated'] == 1
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs WHERE id=1') == [('[2, 1]',)]


def test_duplicate_log_is_not_replayed_a_second_time(history):
    change(history[1], '''INSERT INTO tag_merge_logs
        SELECT 3,source_tag_id,source_name,target_tag_id,target_name,question_ids,
               moved_count,actor_id,'2026-11-16 15:56:07',undone_at,source_question_ids
        FROM tag_merge_logs WHERE id=2''')
    result = run(history, '--apply')
    assert result.returncode == 2
    assert 'refused' in result.stderr.lower()
    assert query(history[1], 'SELECT source_question_ids FROM tag_merge_logs') == [('[]',), ('[]',), ('[]',)]
