"""A changed dependency declaration or lock must invalidate offline verification."""
import importlib.util
from pathlib import Path
import shutil

BACKEND = Path(__file__).resolve().parents[1]


def checker():
    path = BACKEND / 'tools/lock_dependencies.py'
    assert path.is_file(), 'Dependency locks need a project verification entry point'
    spec = importlib.util.spec_from_file_location('dependency_lock', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check


def copy_locks(target):
    shutil.copytree(BACKEND / 'requirements', target / 'requirements')
    for name in ('requirements.txt', 'requirements-dev.txt', 'requirements-math-ocr.txt'):
        shutil.copy2(BACKEND / name, target / name)


def test_committed_dependency_lock_is_current():
    assert checker()(BACKEND) == []


def test_changed_input_requires_regeneration(tmp_path):
    check = checker()
    copy_locks(tmp_path)
    source = tmp_path / 'requirements/runtime.in'
    source.write_text(source.read_text(encoding='utf-8') + '\nhttpx==0.26.0\n', encoding='utf-8')
    assert any('runtime.in' in error for error in check(tmp_path))


def test_tampered_distribution_hash_is_rejected(tmp_path):
    check = checker()
    copy_locks(tmp_path)
    source = tmp_path / 'requirements.txt'
    text = source.read_text(encoding='utf-8')
    source.write_text(text.replace('--hash=sha256:', '--hash=sha256:0', 1), encoding='utf-8')
    assert any('requirements.txt' in error for error in check(tmp_path))


def test_missing_lock_fails_with_filename(tmp_path):
    check = checker()
    copy_locks(tmp_path)
    (tmp_path / 'requirements-dev.txt').unlink()
    assert any('requirements-dev.txt' in error for error in check(tmp_path))


def test_math_ocr_input_and_lock_are_verified(tmp_path):
    check = checker()
    copy_locks(tmp_path)
    source = tmp_path / 'requirements/math-ocr.in'
    source.write_text(source.read_text(encoding='utf-8') + '\n# changed\n', encoding='utf-8')
    assert any('math-ocr.in' in error for error in check(tmp_path))
    (tmp_path / 'requirements-math-ocr.txt').unlink()
    assert any('requirements-math-ocr.txt' in error for error in check(tmp_path))


def test_windows_checkout_line_endings_do_not_change_lock_identity(tmp_path):
    check = checker()
    copy_locks(tmp_path)
    for path in [*(tmp_path / 'requirements').glob('*.in'),
                 tmp_path / 'requirements.txt', tmp_path / 'requirements-dev.txt']:
        path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
    assert check(tmp_path) == []
