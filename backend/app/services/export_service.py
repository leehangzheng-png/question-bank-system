"""Ordinary exports are durable tasks; preview shares their scope contract."""
from sqlalchemy.ext.asyncio import AsyncSession
from app.schemas.export_task import ExportSelection
from app.services.export_tasks.selection import preview_export_count


async def preview_count(db: AsyncSession, selection: ExportSelection, user_id: int) -> int:
    return await preview_export_count(db, selection, user_id)
