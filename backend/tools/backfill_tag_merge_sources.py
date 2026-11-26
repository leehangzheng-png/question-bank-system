"""Recover full historical merge sources from a verified pre-merge SQLite backup.

Default is read-only. The baseline must predate every merge (empty ledger), and
the target must already contain source_question_ids. All merges must be active,
in their original order, with no intervening tag/relationship changes. Any
unprovable history refuses the whole operation. Back up and stop the application
before --apply; this tool does not run migrations or undo merges.

From backend, using the project's Python:
    python -X utf8 -S tools/backfill_tag_merge_sources.py --baseline BEFORE.db --target COPY.db
    python -X utf8 -S tools/backfill_tag_merge_sources.py --baseline BEFORE.db --target COPY.db --apply

The JSON report includes every reconstructed source set for review/archival.
Only the standard library is used; application settings are never loaded.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


class RecoveryRefused(ValueError):
    """Evidence is insufficient; no historical values may be guessed."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RecoveryRefused(message)


def _ids(raw: str, label: str) -> set[int]:
    try:
        values = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise RecoveryRefused(f'{label}: invalid JSON') from exc
    _require(isinstance(values, list), f'{label}: expected a JSON list')
    _require(all(type(value) is int and value > 0 for value in values),
             f'{label}: expected positive integer question IDs')
    _require(len(set(values)) == len(values), f'{label}: duplicate question IDs')
    return set(values)


def _columns(db: sqlite3.Connection, table: str, required: set[str]) -> None:
    actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
    _require(required <= actual, f'{table}: missing columns {sorted(required - actual)}; migrate first')


def _validate_database(db: sqlite3.Connection, *, target: bool) -> None:
    _require([row[0] for row in db.execute('PRAGMA integrity_check')] == ['ok'],
             'SQLite integrity_check failed')
    _require(not db.execute('PRAGMA foreign_key_check').fetchall(), 'foreign key violations')
    _columns(db, 'questions', {'id', 'created_at'})
    _columns(db, 'tags', {'id', 'name'})
    _columns(db, 'question_tags', {'question_id', 'tag_id'})
    columns = {'id', 'source_tag_id', 'source_name', 'target_tag_id', 'target_name',
               'question_ids', 'moved_count', 'created_at', 'undone_at'}
    if target:
        columns.add('source_question_ids')
    _columns(db, 'tag_merge_logs', columns)


def _state(db: sqlite3.Connection) -> tuple[dict, dict, set]:
    question_rows = db.execute('SELECT id,created_at FROM questions').fetchall()
    questions = dict(question_rows)
    _require(len(questions) == len(question_rows), 'duplicate question identities')
    _require(all(type(qid) is int and qid > 0 and created for qid, created in questions.items()),
             'invalid question identity')
    tag_rows = db.execute('SELECT id,name FROM tags').fetchall()
    tags = dict(tag_rows)
    _require(len(tags) == len(tag_rows), 'duplicate tag IDs')
    _require(all(type(tid) is int and tid > 0 and isinstance(name, str) and name
                 for tid, name in tags.items()), 'invalid tag identity')
    _require(len(set(tags.values())) == len(tags), 'duplicate tag names')
    rows = [tuple(row) for row in db.execute('SELECT question_id,tag_id FROM question_tags')]
    relations = set(rows)
    _require(len(rows) == len(relations), 'duplicate question/tag associations')
    _require(all(qid in questions and tid in tags for qid, tid in relations),
             'orphan question/tag associations')
    return questions, tags, relations


def _fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def _plan(baseline: sqlite3.Connection, target: sqlite3.Connection) -> dict:
    _validate_database(baseline, target=False)
    _validate_database(target, target=True)
    _require(baseline.execute('SELECT count(*) FROM tag_merge_logs').fetchone()[0] == 0,
             'baseline must precede all merges (its ledger must be empty)')
    questions, tags, relations = _state(baseline)
    current_questions, current_tags, current_relations = _state(target)
    _require(questions == current_questions, 'question identities changed since baseline')
    baseline_fingerprint = _fingerprint([sorted(questions.items()), sorted(tags.items()), sorted(relations)])
    by_tag = {tid: set() for tid in tags}
    for qid, tid in relations:
        by_tag[tid].add(qid)
    logs = [dict(row) for row in target.execute('SELECT * FROM tag_merge_logs ORDER BY id')]
    entries = []
    previous_time = None
    for expected_id, row in enumerate(logs, start=1):
        log_id = row['id']
        prefix = f'log {log_id}'
        _require(log_id == expected_id, f'{prefix}: non-contiguous log order')
        _require(row['undone_at'] is None, f'{prefix}: already undone')
        try:
            timestamp = datetime.fromisoformat(row['created_at'])
            if timestamp.tzinfo is not None:
                timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError) as exc:
            raise RecoveryRefused(f'{prefix}: invalid created_at') from exc
        _require(previous_time is None or timestamp >= previous_time,
                 f'{prefix}: created_at disagrees with ID order')
        previous_time = timestamp
        source, destination = row['source_tag_id'], row['target_tag_id']
        _require(source != destination, f'{prefix}: self merge')
        _require(source in tags and destination in tags,
                 f'{prefix}: missing/reused source or target identity')
        _require(tags[source] == row['source_name'] and tags[destination] == row['target_name'],
                 f'{prefix}: tag name/ID identity mismatch')
        full_source = by_tag[source].copy()
        moved = full_source - by_tag[destination]
        stored = _ids(row['question_ids'], f'{prefix}.question_ids')
        _require(stored == moved, f'{prefix}: recorded difference does not match replay')
        _require(type(row['moved_count']) is int and row['moved_count'] == len(moved),
                 f'{prefix}: moved_count does not match replay')
        existing = _ids(row['source_question_ids'], f'{prefix}.source_question_ids')
        _require(not existing or existing == full_source,
                 f'{prefix}: existing source_question_ids conflicts with replay')
        entries.append({'log_id': log_id, 'source_tag_id': source, 'source_name': tags[source],
                        'target_tag_id': destination, 'target_name': tags[destination],
                        'source_question_ids': sorted(full_source), 'moved_count': len(moved),
                        'overlap_count': len(full_source - moved),
                        'overlap_question_ids': sorted(full_source - moved),
                        'action': 'skip' if existing == full_source else 'update'})
        by_tag[destination].update(full_source)
        del by_tag[source]
        del tags[source]
    replay_relations = {(qid, tid) for tid, ids in by_tag.items() for qid in ids}
    _require(tags == current_tags, 'final tag identities do not match replay')
    difference = len(replay_relations ^ current_relations)
    _require(difference == 0, f'final question/tag associations differ from replay ({difference})')
    return {'logs': len(logs), 'would_update': sum(e['action'] == 'update' for e in entries),
            'already_complete': sum(e['action'] == 'skip' for e in entries),
            'logs_with_overlap': sum(e['overlap_count'] > 0 for e in entries),
            'overlap_associations': sum(e['overlap_count'] for e in entries),
            'distinct_overlap_questions': len({qid for e in entries for qid in e['overlap_question_ids']}),
            'relation_symmetric_difference': difference,
            'baseline_state_sha256': baseline_fingerprint,
            'target_relations_sha256': _fingerprint(sorted(current_relations)),
            'ledger_before_sha256': _fingerprint(logs), 'entries': entries}


def _authorize_write(action, table, column, database, trigger):
    # Triggers cannot modify relationships, other ledger fields, or other rows.
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if (action == sqlite3.SQLITE_UPDATE and table == 'tag_merge_logs'
                and column == 'source_question_ids' and database == 'main' and trigger is None):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def recover(baseline: Path, target: Path, *, apply: bool = False) -> dict:
    baseline, target = baseline.resolve(), target.resolve()
    _require(baseline.is_file(), f'baseline file does not exist: {baseline}')
    _require(target.is_file(), f'target file does not exist: {target}')
    _require(not baseline.samefile(target), 'baseline and target are the same file')
    # mode=ro/rw never creates a mistyped path; baseline is never writable.
    with closing(sqlite3.connect(baseline.as_uri() + '?mode=ro', uri=True)) as before, \
            closing(sqlite3.connect(target.as_uri() + ('?mode=rw' if apply else '?mode=ro'),
                                    uri=True, timeout=5)) as after:
        before.row_factory = after.row_factory = sqlite3.Row
        before.execute('PRAGMA query_only=ON')
        before.execute('BEGIN')
        after.execute('PRAGMA foreign_keys=ON')
        after.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        try:
            report = _plan(before, after)
            report.update(mode='apply' if apply else 'dry-run', baseline=str(baseline),
                          target=str(target), updated=0)
            if apply:
                after.set_authorizer(_authorize_write)
                for entry in report['entries']:
                    if entry['action'] == 'update':
                        updated = after.execute(
                            'UPDATE tag_merge_logs SET source_question_ids=? WHERE id=?',
                            (json.dumps(entry['source_question_ids'], separators=(',', ':')), entry['log_id']))
                        _require(updated.rowcount == 1, f"log {entry['log_id']}: update did not affect one row")
                verified = _plan(before, after)
                _require(verified['would_update'] == 0, 'post-write verification failed')
                after.commit()
                report['updated'] = report['would_update']
            else:
                after.rollback()
            return report
        except BaseException:
            after.rollback()
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--target', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='Write verified source sets in one transaction')
    mode.add_argument('--dry-run', action='store_true', help='Read-only replay (the default)')
    args = parser.parse_args(argv)
    try:
        report = recover(args.baseline, args.target, apply=args.apply)
    except (RecoveryRefused, sqlite3.Error, OSError) as exc:
        print(f'Recovery refused: {exc}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
