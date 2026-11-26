"""Only stdlib/platform protection is imported before GO. No database access."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import threading

def emit(message):
    text = json.dumps(message, ensure_ascii=False, separators=(',', ':'))
    if len(text.encode('utf-8')) > 16384:
        raise RuntimeError('worker message too large')
    print(text, flush=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('spec_file')
    parser.add_argument('parent_pid', type=int)
    parser.add_argument('parent_identity')
    parser.add_argument('token')
    parser.add_argument('memory_bytes', type=int)
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args()
    try:
        if sys.platform == 'win32':
            from .runtime_windows import guard_parent, process_identity
            guard_parent(args.parent_pid, args.parent_identity)
        elif sys.platform.startswith('linux'):
            from .runtime_linux import guard_child, process_identity
            guard_child(args.parent_pid, args.parent_identity, args.memory_bytes)
        else:
            return 123
        timer = threading.Timer(5, lambda: os._exit(124))
        timer.daemon = True
        timer.start()
        emit({'type': 'ready', 'pid': os.getpid(), 'created_identity': process_identity(os.getpid()),
              'runtime_token': args.token})
        command = sys.stdin.buffer.readline(128)
        if command != f'GO {args.token}\n'.encode('ascii'):
            return 125
        timer.cancel()
        # The parent has installed the Job (Windows); Linux protection is already active.
        from .contracts import WorkerSpec, WorkerOutcome
        path = Path(args.spec_file)
        if path.stat().st_size > 32 * 1024**2:
            return 126
        spec = WorkerSpec.model_validate_json(path.read_bytes())
        if args.probe:
            from tests.export_worker_probe import run
            outcome = WorkerOutcome.model_validate(run(spec))
        else:
            from .worker import run_export_worker
            outcome = asyncio.run(run_export_worker(spec))
        emit({'type': 'outcome', 'data': outcome.model_dump(mode='json')})
        return outcome.exit_code
    except BaseException:
        # Errors are deliberately coarse; never print credentials, input rows or paths.
        emit({'type': 'failure', 'error_code': 'worker_failed'})
        return 127

if __name__ == '__main__':
    raise SystemExit(main())
