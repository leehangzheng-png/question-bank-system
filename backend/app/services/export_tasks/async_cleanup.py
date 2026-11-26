"""Finish owned cleanup despite repeated request cancellation."""
import asyncio
import anyio


async def settle(awaitable):
    task = asyncio.ensure_future(awaitable)
    with anyio.CancelScope(shield=True):
        while True:
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
