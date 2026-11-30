"""Generate pinned pip-compatible locks, or verify their recorded inputs offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

UV_VERSION = '0.13.5'
FILES = ('requirements/runtime.in', 'requirements/dev.in', 'requirements/math-ocr.in',
         'requirements.txt', 'requirements-dev.txt', 'requirements-math-ocr.txt')
METADATA = 'requirements/lock-metadata.json'


def digest(path: Path) -> str:
    # Git may check text out as CRLF on Windows and LF on Linux.
    return hashlib.sha256(path.read_text(encoding='utf-8').encode('utf-8')).hexdigest()


def check(root: Path) -> list[str]:
    try:
        metadata = json.loads((root / METADATA).read_text(encoding='utf-8'))
        if metadata.get('uv') != UV_VERSION or metadata.get('python') != '3.12':
            return ['Lock tool/Python version changed; regenerate locks']
        recorded = metadata['sha256']
    except (OSError, ValueError, KeyError):
        return [f'Missing or invalid {METADATA}; regenerate locks']
    return [f'{name}: missing or changed; regenerate locks' for name in FILES
            if not (root / name).is_file() or recorded.get(name) != digest(root / name)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Offline input/output integrity check')
    parser.add_argument('--uv', default='uv', help=f'Path to uv {UV_VERSION}')
    parser.add_argument('--constraint', help='Optional initial versions constraint; never an override')
    parser.add_argument('--upgrade', action='store_true',
                        help='安全刷新：把每个包抬到允许范围内最新（默认沿用现有锁，避免无谓变动）')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.check:
        errors = check(root)
        print('\n'.join(errors) if errors else 'Dependency lock inputs and outputs match.')
        return bool(errors)
    version = subprocess.check_output([args.uv, '--version'], text=True).split()[1]
    if version != UV_VERSION:
        parser.error(f'Expected uv {UV_VERSION}, got {version}')
    for source, output in [('requirements/runtime.in', 'requirements.txt'),
                           ('requirements/dev.in', 'requirements-dev.txt'),
                           ('requirements/math-ocr.in', 'requirements-math-ocr.txt')]:
        command = [args.uv, 'pip', 'compile', source, '--python-version', '3.12',
                   '--universal', '--generate-hashes', '--no-annotate',
                   '--custom-compile-command', 'python tools/lock_dependencies.py', '-o', output]
        if args.upgrade:
            command.append('--upgrade')
        if args.constraint:
            command += ['-c', str(Path(args.constraint).resolve())]
        if output != 'requirements.txt':
            command += ['-c', 'requirements.txt']
        subprocess.run(command, cwd=root, check=True, stdout=subprocess.DEVNULL)
    metadata = {'uv': UV_VERSION, 'python': '3.12',
                'sha256': {name: digest(root / name) for name in FILES}}
    (root / METADATA).write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
    print('Runtime, development and optional math OCR locks generated; no installed environment changed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
