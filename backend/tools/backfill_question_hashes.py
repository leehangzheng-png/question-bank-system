"""Prepare/apply an auditable hash repair on a private offline SQLite copy."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.hash_backfill import prepare_hash_job, apply_hash_job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare', help='read offline source; create backup/candidate/plan')
    prepare.add_argument('source', type=Path)
    prepare.add_argument('--uploads', type=Path, required=True)
    prepare.add_argument('--job', type=Path, required=True)
    apply = commands.add_parser('apply', help='update only the job candidate; repeat to continue')
    apply.add_argument('job', type=Path)
    apply.add_argument('--batch-size', type=int, default=100)
    apply.add_argument('--max-batches', type=int)
    args = parser.parse_args()
    try:
        result = (prepare_hash_job(args.source, args.uploads, args.job) if args.command == 'prepare'
                  else apply_hash_job(args.job, batch_size=args.batch_size, max_batches=args.max_batches))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.DatabaseError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc), 'source_written': False}, ensure_ascii=False))
        return 1
    print(json.dumps({'ok': True, 'result': result, 'source_written': False}, ensure_ascii=False))
    return 0


if __name__ == '__main__': raise SystemExit(main())
