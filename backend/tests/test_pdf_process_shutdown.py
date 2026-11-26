import asyncio
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['pdf', 'export', 'sessions'])
async def test_pdf_shutdown_error_does_not_skip_other_resources(monkeypatch, failure):
    from app import main
    from app.services.pdf_process import service
    calls = []

    def operation(name):
        async def run():
            calls.append(name)
            if name == failure:
                raise RuntimeError(name)
        return run

    monkeypatch.setattr(service, 'shutdown_pdf_workers', operation('pdf'))
    monkeypatch.setattr(main, '_cleanup_smart_doc_sessions', operation('sessions'))
    monkeypatch.setattr(main, 'close_db', operation('database'))
    cleanup = asyncio.create_task(asyncio.Event().wait())
    with pytest.raises(RuntimeError, match=failure):
        await main._shutdown_services(SimpleNamespace(shutdown=operation('export')), cleanup)
    assert cleanup.cancelled()
    assert calls == ['pdf', 'export', 'sessions', 'database']
