"""Automatic difficulty judging must not run or write during maintenance."""
from __future__ import annotations

import pytest

from app.services import difficulty_service as difficulty
from app.services.maintenance_service import maintenance_coordinator


@pytest.mark.asyncio
async def test_judge_one_skips_model_call_and_write_during_maintenance(monkeypatch) -> None:
    called = False

    async def should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("judge_group must not run during maintenance")

    monkeypatch.setattr(difficulty, "judge_group", should_not_run)

    async with maintenance_coordinator.enter("backup_create", drain_timeout=1):
        assert await difficulty.judge_one(123456) is None

    assert called is False
