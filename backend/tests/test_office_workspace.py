"""Sequential nested conversions share one slot and retain unsafe work."""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from app.exceptions import BadRequestError
from app.services import office_conversion as office


@pytest.fixture
def isolated_office(tmp_path, monkeypatch):
    engine = tmp_path / 'soffice.com'
    engine.write_bytes(b'')
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(office, 'resolve_engine', lambda: engine)
    monkeypatch.setattr(office, '_SLOT', slot)
    monkeypatch.setattr(office, '_LOCAL', threading.local(), raising=False)
    return engine, slot


def test_nested_workspace_keeps_distinct_profiles_and_outer_input(isolated_office):
    engine, slot = isolated_office
    with office.office_workspace() as (first_engine, first):
        (first / 'source.doc').write_bytes(b'outer remains owned')
        with office.office_workspace(prefix='qbank-drawing-') as (second_engine, second):
            assert first_engine == second_engine == engine
            assert first != second
            assert (first / 'source.doc').read_bytes() == b'outer remains owned'
            assert (second / 'output').is_dir()
            config = (second / 'profile/user/registrymodifications.xcu').read_text(encoding='utf-8')
            assert 'DisableMacrosExecution' in config and '<value>true</value>' in config
            assert not slot.acquire(blocking=False)
        assert not second.exists() and first.exists()
    assert not first.exists()
    assert slot.acquire(blocking=False)
    slot.release()


def test_legacy_context_can_render_another_document_without_releasing_source(tmp_path, monkeypatch, isolated_office):
    from tests.test_office_conversion import legacy_word, converted_bytes
    source = tmp_path / '原卷.doc'
    source.write_bytes(legacy_word())
    def convert(engine, work, timeout):
        (work / 'output/source.docx').write_bytes(converted_bytes())
    monkeypatch.setattr(office, 'run_office', convert)
    with office.converted_docx(source) as converted:
        with office.office_workspace() as (_, nested):
            assert converted.is_file() and nested.is_dir()
        assert converted.is_file()
    assert not converted.exists()


def test_other_thread_cannot_inherit_an_active_workspace(isolated_office):
    results = []
    def contender():
        try:
            with office.office_workspace():
                results.append('unexpected entry')
        except BadRequestError as exc:
            results.append(exc.detail)
    with office.office_workspace():
        thread = threading.Thread(target=contender)
        thread.start();thread.join(timeout=4)
        assert not thread.is_alive()
    assert len(results) == 1 and '忙' in results[0]


def test_inner_unconfirmed_exit_retains_all_directories_and_slot(isolated_office):
    _, slot = isolated_office
    paths = []
    with pytest.raises(office.OfficeRuntimeSafetyError):
        with office.office_workspace() as (_, first):
            paths.append(first)
            with office.office_workspace() as (_, second):
                paths.append(second)
                raise office.OfficeRuntimeSafetyError('native exit unconfirmed')
    assert all(path.is_dir() for path in paths)
    assert not slot.acquire(blocking=False)


def test_inner_cleanup_failure_retains_outer_and_never_releases_slot(monkeypatch, isolated_office):
    _, slot = isolated_office
    calls = []
    def denied(path):
        calls.append(path)
        raise OSError('private file location')
    monkeypatch.setattr(office, 'shutil', SimpleNamespace(rmtree=denied))
    paths = []
    with pytest.raises(office.OfficeRuntimeSafetyError) as error:
        with office.office_workspace() as (_, first):
            paths.append(first)
            with office.office_workspace() as (_, second):
                paths.append(second)
    assert calls == [second]
    assert all(path.is_dir() for path in paths)
    assert not slot.acquire(blocking=False)
    assert 'private file location' not in error.value.detail


def test_workspace_setup_failure_releases_slot(monkeypatch, isolated_office):
    _, slot = isolated_office
    def failed(**kwargs):
        raise OSError('cannot create owned work')
    monkeypatch.setattr(office.tempfile, 'mkdtemp', failed)
    with pytest.raises(OSError):
        with office.office_workspace():
            pytest.fail('setup cannot enter')
    assert slot.acquire(blocking=False)
    slot.release()


def test_caught_inner_safety_error_still_rejects_outer_success(isolated_office):
    _, slot = isolated_office
    with pytest.raises(office.OfficeRuntimeSafetyError):
        with office.office_workspace():
            try:
                with office.office_workspace():
                    raise office.OfficeRuntimeSafetyError('exit unconfirmed')
            except office.OfficeRuntimeSafetyError:
                pass  # A caller cannot turn an unsafe native exit into success.
            with pytest.raises(office.OfficeRuntimeSafetyError):
                with office.office_workspace():
                    pytest.fail('poisoned lease cannot run again')
    assert not slot.acquire(blocking=False)


def test_caught_ordinary_validation_error_does_not_poison_lease(isolated_office):
    _, slot = isolated_office
    with office.office_workspace():
        with pytest.raises(BadRequestError):
            with office.office_workspace():
                raise BadRequestError('unsupported source')
        with office.office_workspace() as (_, work):
            assert work.is_dir()
    assert slot.acquire(blocking=False)
    slot.release()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Job integration')
def test_alternative_worker_receives_only_owned_args_after_go(tmp_path):
    worker = tmp_path / 'worker.py'
    worker.write_text("import sys\nfrom pathlib import Path\nif sys.stdin.buffer.read(1)!=b'G':raise SystemExit(125)\n(Path(sys.argv[1])/'received.txt').write_text(sys.argv[3],encoding='utf-8')\n", encoding='utf-8')
    office.run_office(Path(sys.executable), tmp_path, 10, worker=worker, extra_args=('中文 % argument',))
    assert (tmp_path / 'received.txt').read_text(encoding='utf-8') == '中文 % argument'
