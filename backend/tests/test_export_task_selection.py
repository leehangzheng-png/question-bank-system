"""Public selection semantics: a missing selection never expands to all questions."""
import pytest
from app.exceptions import AppError
from app.schemas.export_task import ExportSelection
from tests.export_task_support import export_db


@pytest.mark.asyncio
async def test_500_accepted_501_rejected(export_db):
    from app.services.export_tasks.selection import resolve_export_ids
    async with export_db.factory() as db:
        selected = ExportSelection(scope='selected', question_ids=list(range(1, 501)))
        assert len(await resolve_export_ids(db, selected, 500)) == 500
        with pytest.raises(AppError) as error:
            await resolve_export_ids(db, ExportSelection(scope='all'), 500)
        assert error.value.status_code == 413


@pytest.mark.asyncio
async def test_selected_missing_never_falls_back_and_duplicates_are_collapsed(export_db):
    from app.services.export_tasks.selection import resolve_export_ids
    async with export_db.factory() as db:
        assert await resolve_export_ids(db, ExportSelection(scope='selected', question_ids=[3, 1, 3]), 500) == (1, 3)
        with pytest.raises(AppError) as error:
            await resolve_export_ids(db, ExportSelection(scope='selected', question_ids=[1, 9999]), 500)
        assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_preview_and_filtered_selection_share_semantics(export_db):
    from app.services.export_tasks.selection import preview_export_count, resolve_export_ids
    selection = ExportSelection(scope='filtered', filters={'keyword': '不存在', 'difficulty': [3]})
    async with export_db.factory() as db:
        assert await preview_export_count(db, selection) == 0
        with pytest.raises(AppError) as error:
            await resolve_export_ids(db, selection, 500)
        assert error.value.status_code == 422
