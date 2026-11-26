"""Offline build of the pinned public-domain SQLite source for Linux Python."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

VERSION = '3.53.4'
SHA3 = '628a44cfe82c66aed1ccbbe85a562d2e33ebe64b3288981ed76285612227934e'
MEMBER_ROOT = 'sqlite-amalgamation-3530400'
DEFAULT_ARCHIVE = Path(__file__).resolve().parents[1] / 'vendor/sqlite/sqlite-amalgamation-3530400.zip'


def verified_source(archive):
    digest = hashlib.sha3_256()
    with Path(archive).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != SHA3:
        raise ValueError('SQLite source checksum mismatch')
    with zipfile.ZipFile(archive) as package:
        source = package.read(f'{MEMBER_ROOT}/sqlite3.c')
        header = package.read(f'{MEMBER_ROOT}/sqlite3.h')
    if f'#define SQLITE_VERSION        "{VERSION}"'.encode() not in header:
        raise ValueError('SQLite source version mismatch')
    return source, header


def build(archive, output, compiler):
    source, header = verified_source(archive)
    if sys.platform != 'linux':
        raise ValueError('Linux SQLite build requires Linux; use --verify-only on other platforms')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='qbank-sqlite-', dir=output) as temporary:
        work = Path(temporary)
        (work / 'sqlite3.c').write_bytes(source)
        (work / 'sqlite3.h').write_bytes(header)
        library = work / 'libsqlite3.so.0'
        subprocess.run([compiler, '-shared', '-fPIC', '-O2', '-DSQLITE_THREADSAFE=1',
            '-DSQLITE_USE_URI=1', '-DSQLITE_ENABLE_COLUMN_METADATA', '-DSQLITE_ENABLE_FTS5',
            '-DSQLITE_ENABLE_RTREE', '-Wl,-soname,libsqlite3.so.0', str(work / 'sqlite3.c'),
            '-o', str(library), '-lm', '-ldl', '-pthread'], check=True)
        library.chmod(0o755)
        os.replace(library, output / library.name)
    return output / 'libsqlite3.so.0'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--compiler', default='gcc')
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    try:
        result = {'version': VERSION, 'sha3_256': SHA3}
        if args.verify_only:
            verified_source(args.archive)
        else:
            if args.output is None:
                parser.error('--output is required for a build')
            result['library'] = str(build(args.archive, args.output, args.compiler))
        print(json.dumps(result))
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{type(error).__name__}: {error}\n')


if __name__ == '__main__':
    main()
