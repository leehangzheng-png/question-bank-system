"""Native PDF/OCR libraries are imported only after the protected GO handshake."""
import argparse
import json
import os
from pathlib import Path
import sys
import threading


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('work_dir')
    parser.add_argument('parent_pid', type=int)
    parser.add_argument('parent_identity')
    parser.add_argument('token')
    parser.add_argument('memory_bytes', type=int)
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args()
    timer = threading.Timer(5, lambda: os._exit(124))
    timer.daemon = True
    timer.start()
    try:
        if sys.platform == 'win32':
            from app.services.export_tasks.runtime_windows import guard_parent, process_identity
            guard_parent(args.parent_pid, args.parent_identity)
        elif sys.platform.startswith('linux'):
            from app.services.export_tasks.runtime_linux import guard_child, process_identity
            guard_child(args.parent_pid, args.parent_identity, args.memory_bytes)
        else:
            return 123
        print(json.dumps({'type': 'ready', 'pid': os.getpid(),
                          'created_identity': process_identity(os.getpid()), 'token': args.token}), flush=True)
        if sys.stdin.buffer.readline(128) != f'GO {args.token}\n'.encode('ascii'):
            return 125
        timer.cancel()
        # Native libraries may write diagnostics to OS descriptors. Never put
        # them on the readiness protocol or expose source text through logs.
        with open(os.devnull, 'w') as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        from .contracts import PdfLimits
        root = Path(args.work_dir)
        spec = root / 'spec.json'
        if spec.stat().st_size > 16384:
            return 126
        limits = PdfLimits.model_validate_json(spec.read_bytes())
        timer = threading.Timer(limits.timeout_seconds, lambda: os._exit(124))
        timer.daemon = True
        timer.start()
        if args.probe:
            from tests.pdf_process_probe import run
            run(root, limits)
        else:
            from .worker import run
            run(root, limits)
        return 0
    except MemoryError:
        (Path(args.work_dir) / 'result.json').write_bytes(
            b'{"state":"error","status_code":413,"message":"PDF memory budget exceeded"}')
        return 0
    except BaseException:
        # Coarse failure only: paths, credentials and source text stay private.
        return 127
    finally:
        timer.cancel()


if __name__ == '__main__':
    raise SystemExit(main())
