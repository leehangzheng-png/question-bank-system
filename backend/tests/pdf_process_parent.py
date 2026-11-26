"""Test-only parent killed at selected real PDF worker lifecycle stages."""
import asyncio
import json
from pathlib import Path
import sys

from tests.test_pdf_process_runtime import runtime_and_source, wait_for_worker


async def run(root, stage):
    runtime, source = runtime_and_source(root, timeout=30.)

    def ready():
        (root / 'observed.json').write_text(json.dumps({
            'directory': str(runtime.work_dir), 'child': runtime.identity.model_dump(),
        }), encoding='utf-8')

    async def hold():
        ready()
        await asyncio.Event().wait()

    if stage == 'before_guard':
        runtime._before_guard = hold
    elif stage == 'before_go':
        runtime._before_go = hold
    task = asyncio.create_task(runtime.extract(source))
    if stage == 'running':
        await wait_for_worker(runtime)
        ready()
    await task


if __name__ == '__main__':
    asyncio.run(run(Path(sys.argv[1]), sys.argv[2]))
