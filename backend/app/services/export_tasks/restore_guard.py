"""A durable restore intent keeps ambiguous database swaps fail closed."""
import asyncio
from datetime import datetime, timezone
import json
from .files import HEX_ID, check_path
from .reader import prepare_export_database
from .runtime import ExportRuntimeSafetyError


class ExportRestoreGuard:
    def __init__(self, files, repository):
        self.files, self.repository = files, repository
        self.intent_path = files.root / '.restore-intent.json'

    def check_startup(self):
        check_path(self.intent_path, must_exist=False)
        if self.intent_path.exists():
            raise ExportRuntimeSafetyError('存在未完成的导出还原对账，拒绝恢复调度')

    def _begin(self, operation_id):
        if not isinstance(operation_id, str) or not HEX_ID.fullmatch(operation_id):
            raise ExportRuntimeSafetyError('还原操作标识无效')
        self.check_startup()
        data = {'version': 1, 'operation_id': operation_id, 'generation': self.files.generation}
        self.files._write_atomic(self.intent_path, json.dumps(data).encode('ascii'))

    def _intent(self, operation_id):
        check_path(self.intent_path)
        if self.intent_path.stat().st_size > 1024:
            raise ExportRuntimeSafetyError('导出还原意图无效')
        data = json.loads(self.intent_path.read_text(encoding='ascii'))
        if (not isinstance(data, dict) or set(data) != {'version', 'operation_id', 'generation'}
            or data['version'] != 1 or data['operation_id'] != operation_id
            or not isinstance(data['generation'], str) or not HEX_ID.fullmatch(data['generation'])):
            raise ExportRuntimeSafetyError('导出还原意图无效')
        return data

    async def begin(self, operation_id):
        await asyncio.to_thread(self._begin, operation_id)

    async def commit_restored(self, operation_id):
        await asyncio.to_thread(self._intent, operation_id)
        generation = await asyncio.to_thread(self.files.rotate_generation)
        await prepare_export_database(self.repository.session_factory)
        await self.repository.revoke_after_restore(generation, datetime.now(timezone.utc).replace(tzinfo=None))
        from app.services.image_lifecycle import revoke_after_restore
        await revoke_after_restore(self.repository.session_factory)
        await asyncio.to_thread(self.intent_path.unlink)

    async def rollback_verified(self, operation_id):
        intent = await asyncio.to_thread(self._intent, operation_id)
        if self.files.generation != intent['generation']:
            raise ExportRuntimeSafetyError('还原代际已变更，不能恢复原队列')
        await prepare_export_database(self.repository.session_factory)
        await asyncio.to_thread(self.intent_path.unlink)
