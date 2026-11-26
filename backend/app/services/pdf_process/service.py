"""Bounded admission, extraction and unpublished PDF staging ownership."""
import asyncio
from dataclasses import dataclass, field
from weakref import WeakKeyDictionary

from app.config import settings
from app.exceptions import BadRequestError
from app.services.document_image_budget import discard_unpublished_session
from app.services.export_tasks.async_cleanup import settle
from app.services.image_lifecycle import complete_thread
from app.services.smart_doc_parser import smart_doc_parser
from .contracts import PdfLimits
from .runtime import PdfProcessRuntime
from .recovery import recover_stale_directories


@dataclass
class Admission:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    recovery: asyncio.Lock = field(default_factory=asyncio.Lock)
    active: set = field(default_factory=set)
    owners: dict = field(default_factory=dict)
    pending: set = field(default_factory=set)
    recovering: asyncio.Task | None = None
    stopping: bool = False


_admission = WeakKeyDictionary()


def admission():
    loop = asyncio.get_running_loop()
    if loop not in _admission:
        _admission[loop] = Admission()
    return _admission[loop]


async def recover_pending(state):
    async with state.recovery:
        for runtime in tuple(state.pending):
            await settle(runtime.finish())
            state.pending.remove(runtime)
            state.lock.release()


async def parse_pdf_document(path, filename, *, deadline=None):
    state = admission()
    if state.stopping:
        raise BadRequestError('PDF解析服务正在关闭，请稍后重试')
    loop = asyncio.get_running_loop()
    limits = PdfLimits.from_settings(settings)
    deadline = min(deadline if deadline is not None else float('inf'), loop.time() + limits.timeout_seconds)
    if deadline <= loop.time():
        raise BadRequestError('PDF解析时间预算已耗尽，请拆分文件后重试')
    try:
        async with asyncio.timeout(min(2, deadline - loop.time())):
            if state.pending:
                if state.recovering is None or state.recovering.done():
                    state.recovering = asyncio.create_task(recover_pending(state))
                    state.recovering.add_done_callback(
                        lambda task: task.exception() if not task.cancelled() else None)
                await asyncio.shield(state.recovering)
            await state.lock.acquire()
    except TimeoutError as exc:
        raise BadRequestError('PDF解析正在处理其他文档，请稍后重试') from exc
    runtime = None
    created = {}
    try:
        if loop.time() >= deadline:
            raise BadRequestError('PDF解析时间预算已耗尽，请拆分文件后重试')
        runtime = PdfProcessRuntime(limits)
        state.active.add(runtime)
        state.owners[runtime] = asyncio.current_task()
        if state.stopping:
            raise BadRequestError('PDF解析服务正在关闭，请稍后重试')
        extracted = await runtime.extract(path, deadline=deadline)
        if state.stopping:
            raise BadRequestError('PDF解析服务正在关闭，请稍后重试')

        if loop.time() >= deadline:
            raise BadRequestError('PDF解析时间预算已耗尽，请拆分文件后重试')

        def stage():
            created['result'] = smart_doc_parser.stage_extracted(extracted, filename)
            return created['result']

        result = await complete_thread(stage)
        if loop.time() >= deadline:
            raise BadRequestError('PDF解析时间预算已耗尽，请拆分文件后重试')
        return result
    except BaseException:
        # complete_thread has settled any in-flight publishing before we look
        # at this result. A failed/colliding stage never owns another session.
        if 'result' in created:
            await settle(complete_thread(discard_unpublished_session, created['result']['session_id']))
        raise
    finally:
        state.active.discard(runtime)
        state.owners.pop(runtime, None)
        if runtime is not None and runtime.needs_recovery:
            state.pending.add(runtime)
        else:
            state.lock.release()


async def shutdown_pdf_workers():
    state = admission()
    state.stopping = True
    requests = [task for task in tuple(state.owners.values())
                if task is not asyncio.current_task()]
    for task in requests:
        task.cancel()
    # The owning request settles preparation, native exit, result reads and
    # staging compensation; shutdown must not outlive any of those operations.
    if requests:
        await settle(asyncio.gather(*requests, return_exceptions=True))
    for runtime in tuple(state.active):
        await settle(runtime.finish())
    await recover_pending(state)


async def startup_pdf_workers():
    state = admission()
    await recover_pending(state)
    if state.active:
        raise BadRequestError('上一PDF解析尚未结束，暂不能重新启动')
    await complete_thread(recover_stale_directories)
    state.stopping = False
