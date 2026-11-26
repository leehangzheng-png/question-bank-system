"""Guard production filesystem and CI persistence acceptance wiring."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_compose_backend_has_read_only_root_and_temporary_scratch():
    source = yaml.safe_load((ROOT / 'docker-compose.yml').read_text(encoding='utf-8'))
    backend = source['services']['backend']
    assert backend.get('read_only') is True
    assert '/tmp:rw,noexec,nosuid,size=256m,mode=1777' in backend['tmpfs']
    assert set(backend['volumes']) == {
        'backend_data:/app/data', 'backend_uploads:/app/uploads',
        'backend_backups:/app/backups', 'backend_logs:/app/logs',
    }


def test_ci_checks_permissions_and_recreation_in_real_container():
    source = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert '--read-only' in source and '--tmpfs /tmp:' in source
    for name in ('data', 'uploads', 'backups', 'logs'):
        assert f'qbank-smoke-{name}:/app/{name}' in source
    assert 'assert os.geteuid() != 0' in source
    assert 'application directory unexpectedly writable' in source
    assert 'Recreate backend and verify persisted state' in source
    assert 'ci-volume-proof' in source
    assert 'post("/api/backups/",' in source
    assert 'backup["verification_state"]' in source
    assert 'docker volume rm' in source
