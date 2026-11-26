"""Use real bounded subprocesses without requiring a MySQL server."""
import asyncio
import gzip
from pathlib import Path
import time

import pytest

from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.mysql_dump import dump_to_gzip
from tests.subprocess_support import python_process


def run_dump(tmp_path, code, **overrides):
    python, environment = python_process()
    options = dict(timeout=5, max_raw_bytes=2**20, max_archive_bytes=2**20)
    options.update(overrides)
    destination = tmp_path / 'dump.gz'
    dump_to_gzip([python, '-S', '-c', code], environment, destination, **options)
    return destination


def test_binary_sql_roundtrip_is_lossless(tmp_path):
    path = run_dump(tmp_path, "import sys; sys.stdout.buffer.write(b'SELECT 1;\\n' * 20000 + b'\\xff\\x00')")
    assert gzip.decompress(path.read_bytes()) == b'SELECT 1;\n' * 20000 + b'\xff\x00'


@pytest.mark.parametrize('code', [
    "import sys; sys.stderr.write('secret-password'); sys.exit(2)",
    "import sys; sys.stdout.write('partial'); sys.stderr.write('secret-password'); sys.exit(2)",
    "pass",
])
def test_failed_or_empty_dump_is_not_published(tmp_path, code):
    with pytest.raises(BadRequestError) as error:
        run_dump(tmp_path, code)
    assert 'secret-password' not in str(error.value)
    assert not (tmp_path / 'dump.gz').exists()


def test_raw_budget_stops_compressible_flood(tmp_path):
    with pytest.raises(PayloadTooLargeError):
        run_dump(tmp_path, "import sys; sys.stdout.buffer.write(b'x' * 1000000)", max_raw_bytes=4096)
    assert not (tmp_path / 'dump.gz').exists()


def test_archive_budget_stops_incompressible_output(tmp_path):
    with pytest.raises(PayloadTooLargeError):
        run_dump(tmp_path, "import os,sys; sys.stdout.buffer.write(os.urandom(100000))", max_archive_bytes=4096)
    assert not (tmp_path / 'dump.gz').exists()


def test_timeout_kills_silent_child_and_cleans_output(tmp_path):
    started = time.monotonic()
    with pytest.raises(BadRequestError, match='超时'):
        run_dump(tmp_path, 'import time; time.sleep(30)', timeout=.2)
    assert time.monotonic() - started < 5
    assert not (tmp_path / 'dump.gz').exists()


def test_existing_target_is_never_touched(tmp_path):
    target = tmp_path / 'dump.gz'
    target.write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        run_dump(tmp_path, "raise Exception('should not start')")
    assert target.read_bytes() == b'keep'


def test_missing_client_is_a_safe_business_error(tmp_path):
    with pytest.raises(BadRequestError, match='客户端不可用'):
        dump_to_gzip([str(tmp_path / 'missing-secret-client')], {}, tmp_path / 'dump.gz',
                     timeout=1, max_raw_bytes=1024, max_archive_bytes=1024)
    assert not (tmp_path / 'dump.gz').exists()


async def test_service_preserves_cancel_until_dump_thread_settles(tmp_path, monkeypatch):
    import threading
    from app.services import backup_service as module
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def dump(*args, **kwargs):
        entered.set()
        release.wait(5)
        finished.set()
    monkeypatch.setattr(module, 'dump_to_gzip', dump)
    task = asyncio.create_task(module.BackupService()._backup_mysql(tmp_path / 'dump.gz'))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and finished.is_set()
