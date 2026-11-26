"""Read-only SQLite -> actual frontend KaTeX check. Exit 0 clean, 2 findings, 1 failure."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys


def fields_from_database(path: Path) -> list[dict]:
    if not path.is_file():
        raise ValueError('数据库不存在或不是文件')
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        rows = db.execute('SELECT id,content,options,answer,explanation FROM questions ORDER BY id').fetchall()
    fields = []
    for qid, content, raw_options, raw_answer, explanation in rows:
        options = json.loads(raw_options) if raw_options else None
        answer = json.loads(raw_answer) if raw_answer else None
        for name, value in [('content', content), ('option', options), ('answer', answer), ('explanation', explanation)]:
            for text in value if isinstance(value, list) else [value]:
                if isinstance(text, str) and text:
                    fields.append({'id': qid, 'field': name, 'text': text})
    return fields


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--node', default='node', help='Node executable; uses existing frontend dependencies')
    args = parser.parse_args(argv)
    try:
        fields = fields_from_database(args.database)
        script = Path(__file__).resolve().parents[2] / 'frontend/scripts/audit-formulas.mjs'
        result = subprocess.run([args.node, str(script)], input=json.dumps(fields, ensure_ascii=False),
                                text=True, encoding='utf-8', capture_output=True, timeout=180)
        if result.returncode not in (0, 2):
            raise RuntimeError(result.stderr.strip() or 'KaTeX check failed')
        json.loads(result.stdout)  # Do not mistake a runtime failure for a clean report.
        print(result.stdout, end='')
        return result.returncode
    except (OSError, ValueError, sqlite3.Error, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
