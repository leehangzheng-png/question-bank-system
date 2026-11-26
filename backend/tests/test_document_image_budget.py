"""累计暂存预算必须跨线程/进程串行，失败不得损伤已有图片。"""

from concurrent.futures import ThreadPoolExecutor
import importlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.exceptions import BadRequestError


MIB = 1024 * 1024


@pytest.fixture
def budget(tmp_path, monkeypatch):
    module = importlib.import_module('app.services.document_image_budget')
    config = Settings(_env_file=None, UPLOAD_DIR=str(tmp_path / 'uploads'),
                      SMART_DOC_TEMP_MAX_MB=2, SMART_DOC_TEMP_MAX_SESSIONS=2,
                      SMART_DOC_SESSION_MAX_MB=1)
    monkeypatch.setattr(module, 'settings', config)
    return module, config, tmp_path / 'uploads' / 'smart_doc'


def session(root, size=0, name=None):
    directory = root / (name or uuid.uuid4().hex)
    directory.mkdir(parents=True)
    (directory / 'original.png').write_bytes(b'x' * size)
    return directory


@pytest.mark.skipif(os.name != 'nt', reason='Windows mandatory byte-range lock')
def test_empty_lock_file_initialization_waits_for_existing_owner(budget, monkeypatch):
    import msvcrt
    from concurrent.futures import TimeoutError as FutureTimeout

    module, _, _ = budget
    root = module._controlled_root()
    path = root / '.budget.lock'
    path.write_bytes(b'')
    descriptor = os.open(path, os.O_RDWR)
    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    opened = threading.Event()
    original_open = os.open

    def observe_open(target, *args, **kwargs):
        result = original_open(target, *args, **kwargs)
        if Path(target) == path:
            opened.set()
        return result

    def contender():
        with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
            return True

    monkeypatch.setattr(module.os, 'open', observe_open)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(contender)
        try:
            assert opened.wait(timeout=2)
            # The empty first byte is already owned. Writing before admission
            # raises PermissionError instead of waiting for the current owner.
            with pytest.raises(FutureTimeout):
                future.result(timeout=.1)
        finally:
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            os.close(descriptor)
        assert future.result(timeout=2) is True
    assert path.read_bytes() == b'\0'


def test_settings_have_positive_temp_budget_defaults():
    config = Settings(_env_file=None)
    assert config.SMART_DOC_TEMP_MAX_MB == 1024
    assert config.SMART_DOC_TEMP_MAX_SESSIONS == 50
    assert config.SMART_DOC_SESSION_MAX_MB == 128
    for name in ('SMART_DOC_TEMP_MAX_MB', 'SMART_DOC_TEMP_MAX_SESSIONS',
                 'SMART_DOC_SESSION_MAX_MB'):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{name: 0})


def test_total_byte_limit_counts_unknown_directories(budget):
    module, config, root = budget
    session(root, 2 * MIB, 'unknown-legacy-draft')
    identifier = uuid.uuid4().hex
    with pytest.raises(BadRequestError, match='总容量'):
        with module.document_image_budget(identifier, 1, new_session=True):
            pytest.fail('超限不能进入写入阶段')
    assert not (root / identifier).exists()


def test_exact_total_and_session_boundaries_allowed(budget):
    module, config, root = budget
    session(root, MIB)
    identifier = uuid.uuid4().hex
    with module.document_image_budget(identifier, MIB, new_session=True) as directory:
        assert directory == root / identifier
        (directory / 'new.png').write_bytes(b'y' * MIB)
    assert (directory / 'new.png').stat().st_size == MIB


def test_session_count_counts_unknown_and_empty_directories(budget):
    module, config, root = budget
    session(root, name='unknown')
    (root / uuid.uuid4().hex).mkdir()
    with pytest.raises(BadRequestError, match='会话数'):
        with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
            pytest.fail('超限不能进入写入阶段')


def test_append_over_session_limit_preserves_original(budget):
    module, config, root = budget
    directory = session(root, MIB)
    with pytest.raises(BadRequestError, match='单会话'):
        with module.document_image_budget(directory.name, 1):
            (directory / 'crop.png').write_bytes(b'z')
    assert (directory / 'original.png').read_bytes() == b'x' * MIB
    assert list(directory.iterdir()) == [directory / 'original.png']


def test_append_at_session_count_limit_still_allowed(budget):
    module, config, root = budget
    directory = session(root)
    session(root)
    with module.document_image_budget(directory.name, 1) as target:
        (target / 'crop.png').write_bytes(b'z')
    assert (directory / 'crop.png').read_bytes() == b'z'


def test_append_total_limit_preserves_original(budget):
    module, config, root = budget
    directory = session(root, 1)
    session(root, 2 * MIB - 1)
    with pytest.raises(BadRequestError, match='总容量'):
        with module.document_image_budget(directory.name, 1):
            pytest.fail('超限不能进入写入阶段')
    assert (directory / 'original.png').read_bytes() == b'x'


def test_failed_new_session_removes_partial_files_and_releases_lock(budget):
    module, config, root = budget
    identifier = uuid.uuid4().hex
    with pytest.raises(OSError, match='disk full'):
        with module.document_image_budget(identifier, 2, new_session=True) as directory:
            (directory / 'partial.png').write_bytes(b'x')
            raise OSError('disk full')
    assert not (root / identifier).exists()
    with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
        pass


def test_rejected_budget_releases_lock(budget):
    module, config, root = budget
    with pytest.raises(BadRequestError):
        with module.document_image_budget(uuid.uuid4().hex, MIB + 1, new_session=True):
            pass
    with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
        pass


@pytest.mark.parametrize('identifier', ['../outside', '', 'invalid', str(uuid.uuid4())])
def test_noncanonical_session_ids_rejected(budget, identifier):
    module, config, root = budget
    with pytest.raises(BadRequestError):
        with module.document_image_budget(identifier, 0, new_session=True):
            pass


@pytest.mark.parametrize('added', [-1, 1.5, True])
def test_invalid_added_bytes_rejected(budget, added):
    module, config, root = budget
    with pytest.raises(BadRequestError):
        with module.document_image_budget(uuid.uuid4().hex, added, new_session=True):
            pass


def test_existing_session_cannot_be_claimed_as_new(budget):
    module, config, root = budget
    directory = session(root, 3)
    with pytest.raises(BadRequestError):
        with module.document_image_budget(directory.name, 0, new_session=True):
            pass
    assert (directory / 'original.png').read_bytes() == b'xxx'


def test_missing_append_session_rejected(budget):
    module, config, root = budget
    with pytest.raises(BadRequestError):
        with module.document_image_budget(uuid.uuid4().hex, 0):
            pass


def test_two_threads_cannot_both_take_last_session_slot(budget):
    module, config, root = budget
    config.SMART_DOC_TEMP_MAX_SESSIONS = 1
    start = threading.Barrier(2)
    def write():
        start.wait(timeout=3)
        try:
            with module.document_image_budget(uuid.uuid4().hex, 1, new_session=True) as directory:
                time.sleep(0.1)
                (directory / 'image.png').write_bytes(b'x')
            return 'ok'
        except BadRequestError:
            return 'denied'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: write(), range(2))) == ['denied', 'ok']
    assert len([p for p in root.iterdir() if p.is_dir()]) == 1


def test_two_processes_cannot_both_take_last_session_slot(budget, tmp_path):
    module, config, root = budget
    gate = tmp_path / 'start'
    code = '''
import sys, time, uuid
from pathlib import Path
from app.services.document_image_budget import document_image_budget
from app.exceptions import BadRequestError
deadline = time.monotonic() + 10
while not Path(sys.argv[1]).exists():
    if time.monotonic() > deadline: raise RuntimeError('start timeout')
    time.sleep(0.01)
try:
    with document_image_budget(uuid.uuid4().hex, 1, new_session=True) as directory:
        time.sleep(0.2)
        (directory / 'image.png').write_bytes(b'x')
    print('ok')
except BadRequestError:
    print('denied')
'''
    env = dict(os.environ, UPLOAD_DIR=config.UPLOAD_DIR, SMART_DOC_TEMP_MAX_SESSIONS='1',
               SMART_DOC_TEMP_MAX_MB='2', SMART_DOC_SESSION_MAX_MB='1')
    children = [subprocess.Popen([sys.executable, '-c', code, str(gate)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True) for _ in range(2)]
    try:
        gate.write_text('go')
        results = [child.communicate(timeout=20) for child in children]
        assert all(child.returncode == 0 for child in children), results
        assert sorted(stdout.strip() for stdout, stderr in results) == ['denied', 'ok']
        assert len([p for p in root.iterdir() if p.is_dir()]) == 1
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def test_lock_timeout_is_bounded_and_next_writer_recovers(budget, monkeypatch):
    module, config, root = budget
    monkeypatch.setattr(module, 'LOCK_TIMEOUT_SECONDS', 0.1)
    def blocked():
        with pytest.raises(BadRequestError, match='繁忙'):
            with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
                pass
    with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(blocked).result(timeout=3)
    with module.document_image_budget(uuid.uuid4().hex, 0, new_session=True):
        pass


@pytest.mark.parametrize('location', ['root', 'session', 'lock', 'unknown'])
def test_symlinks_are_rejected(budget, tmp_path, location):
    module, config, root = budget
    root.mkdir(parents=True)
    identifier = uuid.uuid4().hex
    outside = tmp_path / 'outside'
    outside.mkdir()
    target = {'root': root, 'session': root / identifier,
              'lock': root / '.budget.lock', 'unknown': root / 'unknown'}[location]
    if location == 'root':
        root.rmdir()
    try:
        target.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('当前账户不能创建符号链接')
    with pytest.raises(BadRequestError):
        with module.document_image_budget(identifier, 0, new_session=location != 'session'):
            pass
    assert list(outside.iterdir()) == []


def test_parser_budget_denial_creates_no_session(budget, monkeypatch, tmp_path):
    module, config, root = budget
    parser_module = importlib.import_module('app.services.smart_doc_parser')
    monkeypatch.setattr(parser_module, 'settings', config)
    parser = parser_module.SmartDocParser()
    monkeypatch.setattr(parser, '_parse_pdf', lambda _: ('text', [b'x' * (MIB + 1)]))
    monkeypatch.setattr(parser_module, 'validate_image', lambda _: None)
    with pytest.raises(BadRequestError, match='单会话'):
        parser.parse(tmp_path / 'source.pdf')
    assert not root.exists() or not any(p.is_dir() for p in root.iterdir())


def test_parser_io_failure_removes_entire_new_session(budget, monkeypatch, tmp_path):
    module, config, root = budget
    parser_module = importlib.import_module('app.services.smart_doc_parser')
    monkeypatch.setattr(parser_module, 'settings', config)
    parser = parser_module.SmartDocParser()
    monkeypatch.setattr(parser, '_parse_pdf', lambda _: ('text', [b'x', b'y']))
    monkeypatch.setattr(parser_module, 'validate_image', lambda _: None)
    write_bytes = Path.write_bytes
    def fail_second(path, content):
        if path.name == 'img_1.png':
            raise OSError('disk full')
        return write_bytes(path, content)
    monkeypatch.setattr(Path, 'write_bytes', fail_second)
    with pytest.raises(OSError, match='disk full'):
        parser.parse(tmp_path / 'source.pdf')
    assert not any(p.is_dir() for p in root.iterdir())
