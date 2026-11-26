"""No-network real-process probe, selected only by a test runtime subclass."""
import asyncio
import json
from pathlib import Path
import sys
import time


def run(spec):
    mode = spec.database_config.get('probe_mode', 'hang')
    if mode in ('wrong_total', 'phase_regression'):
        messages = [{'phase': 'reading', 'processed_count': 0, 'total_count': 2}] if mode == 'wrong_total' else [
            {'phase': 'finalizing', 'processed_count': 0, 'total_count': 1},
            {'phase': 'reading', 'processed_count': 0, 'total_count': 1}]
        for message in messages:
            print(json.dumps({'type': 'progress', 'data': message}), flush=True)
        return {'exit_code': 0, 'error_code': 'probe_exit'}
    if mode == 'exit':
        return {'exit_code': 0}
    if mode == 'oversized_message':
        print('x' * 20000, flush=True)
    blocks = []
    while True:
        with (spec.work_dir / 'heartbeat').open('ab') as stream:
            stream.write(b'.')
        if mode == 'memory':
            try:
                blocks.append(bytearray(32 * 1024**2))
            except MemoryError:
                return {'exit_code': 12, 'error_code': 'memory_budget'}
        time.sleep(0.05)


async def parent(spec_file, stage):
    from app.services.export_tasks.contracts import WorkerSpec
    from app.services.export_tasks.runtime import ExportProcessRuntime
    spec = WorkerSpec.model_validate_json(Path(spec_file).read_text(encoding='utf-8'))
    class ProbeRuntime(ExportProcessRuntime):
        def _command(self, *args):
            return super()._command(*args) + ['--probe']
        async def _before_guard(self, handle):
            if stage == 'before_guard':
                (spec.work_dir / 'observed.json').write_text(handle.identity.model_dump_json(), encoding='utf-8')
                await asyncio.Event().wait()
        async def _before_go(self, handle):
            if stage == 'before_go':
                (spec.work_dir / 'observed.json').write_text(handle.identity.model_dump_json(), encoding='utf-8')
                await asyncio.Event().wait()
    runtime = ProbeRuntime(spec.work_dir.parent, spec.limits)
    runtime.acquire_instance_lock()
    handle = await runtime.start(spec, asyncio.get_running_loop().time() + 120)
    (spec.work_dir / 'observed.json').write_text(handle.identity.model_dump_json(), encoding='utf-8')
    await runtime.wait(handle)


if __name__ == '__main__':
    asyncio.run(parent(sys.argv[1], sys.argv[2]))
