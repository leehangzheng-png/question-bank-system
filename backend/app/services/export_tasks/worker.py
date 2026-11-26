"""Read a fixed snapshot into bounded private input, then render directly to a file."""
import asyncio
import json
import os
from pathlib import Path
import time
from loguru import logger
from app.exceptions import AppError, PayloadTooLargeError
from app.services.asset_paths import UnsafeImagePath, resolve_image_path, validate_image_reference
from app.services.image_validation import read_image_limited, validate_image
from app.services.exporters.budgeted_output import BudgetedOutput
from app.services.exporters.render_error import ExportRenderError
from .bootstrap import emit
from .contracts import ExportProgress, ExportResult, WorkerOutcome, WorkerSpec
from .files import CONTENT_TYPES, ExportTaskFiles, check_path, file_digest
from .reader import ExportReadError, read_export_batches
from .runtime import atomic_write

class WorkerFailure(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)

class ProgressWriter:
    def __init__(self, spec):
        self.spec = spec
        self.last_time = 0
        self.last_phase = None

    def report(self, phase, processed, *, force=False):
        clock = time.monotonic()
        if not force and phase == self.last_phase and clock - self.last_time < 1:
            return
        progress = ExportProgress(phase=phase, processed_count=processed,
                                  total_count=len(self.spec.claim.question_ids))
        encoded = progress.model_dump_json().encode('utf-8')
        if len(encoded) > 16384:
            raise WorkerFailure('worker_protocol')
        atomic_write(self.spec.work_dir / '.progress.json', encoded)
        emit({'type': 'progress', 'data': progress.model_dump(mode='json')})
        self.last_time, self.last_phase = clock, phase

def append_input(spec, rows, previous_bytes, copied_images, previous_images):
    total_bytes, image_bytes = previous_bytes, previous_images
    images_root = spec.work_dir / 'images'
    with (spec.work_dir / '.input.jsonl').open('ab') as target:
        for row in rows:
            encoded = (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
            total_bytes += len(encoded)
            if total_bytes > spec.limits.input_bytes:
                raise WorkerFailure('input_budget')
            if spec.claim.format in ('docx', 'pdf', 'pptx', 'qbank'):
                images = row['images'] or []
                if not isinstance(images, list):
                    raise WorkerFailure('image_unavailable')
                for reference in images:
                    if not isinstance(reference, str):
                        raise WorkerFailure('image_unavailable')
                    if reference in copied_images:
                        continue
                    try:
                        validate_image_reference(reference)
                        check_path(spec.upload_root / reference)
                        source = resolve_image_path(spec.upload_root, reference)
                        with source.open('rb') as image:
                            data = read_image_limited(image)
                        image_bytes += len(data)
                        if image_bytes > spec.limits.images_bytes:
                            raise WorkerFailure('image_budget')
                        validate_image(data)
                        destination = images_root / reference
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with destination.open('xb') as image:
                            image.write(data)
                        copied_images.add(reference)
                    except PayloadTooLargeError as error:
                        raise WorkerFailure('image_budget') from error
                    except (AppError, OSError, UnsafeImagePath) as error:
                        raise WorkerFailure('image_unavailable') from error
            target.write(encoded)
    return total_bytes, image_bytes

def render(spec, progress):
    # Imports happen only after bootstrap protection and complete input validation.
    from app.services.exporters.csv_exporter import CsvExporter
    from app.services.exporters.json_exporter import JsonExporter
    from app.services.exporters.excel_exporter import ExcelExporter
    from app.services.exporters.word_exporter import WordExporter
    from app.services.exporters.pdf_exporter import PdfExporter
    from app.services.exporters.ppt_exporter import PptExporter
    from app.services.exporters.package_exporter import PackageExporter
    image_root = spec.work_dir / 'images'
    exporters = {'csv': CsvExporter, 'json': JsonExporter, 'xlsx': ExcelExporter,
                 'docx': lambda: WordExporter(image_root, strict=True), 'pdf': lambda: PdfExporter(image_root, strict=True),
                 'pptx': lambda: PptExporter(image_root, strict=True),
                 'qbank': lambda: PackageExporter(image_root)}
    def rows():
        with (spec.work_dir / '.input.jsonl').open('rb') as source:
            for count, line in enumerate(source, 1):
                yield json.loads(line)
                progress.report('rendering', count)
    partial = spec.work_dir / f'result.{spec.claim.format}.part'
    with partial.open('xb') as raw:
        target = BudgetedOutput(raw, spec.limits.output_bytes)
        options = {'watermark': spec.claim.watermark, 'username': spec.claim.username} if spec.claim.format in ('pdf', 'pptx') else {}
        exporters[spec.claim.format]().export_to_file(rows(), target, **options)
        raw.flush()
        os.fsync(raw.fileno())
    progress.report('finalizing', len(spec.claim.question_ids), force=True)
    return ExportResult(relative_name=f'{spec.claim.task_id}/result.{spec.claim.format}',
        size_bytes=partial.stat().st_size, sha256=file_digest(partial),
        content_type=CONTENT_TYPES[spec.claim.format], filename=f'question_export_{spec.claim.task_id[:8]}.{spec.claim.format}')

async def run_export_worker(spec: WorkerSpec) -> WorkerOutcome:
    partial = spec.work_dir / f'result.{spec.claim.format}.part'
    try:
        check_path(spec.work_dir)
        private = ExportTaskFiles(spec.work_dir.parent, spec.limits)
        if private.initialize() != spec.claim.runtime_generation:
            raise WorkerFailure('generation_changed')
        # Redundant in-process defaults also cover isolated direct worker tests.
        import tempfile
        tempfile.tempdir = str(spec.work_dir)
        progress = ProgressWriter(spec)
        await asyncio.to_thread(progress.report, 'reading', 0, force=True)
        def initialize_input():
            with (spec.work_dir / '.input.jsonl').open('xb'):
                pass
        await asyncio.to_thread(initialize_input)
        total_bytes = image_bytes = 0
        copied_images = set()
        read_options = {'include_exchange': True} if spec.claim.format == 'qbank' else {}
        async for batch in read_export_batches(spec.database_config, spec.claim.question_ids, spec.limits.batch_size, **read_options):
            total_bytes, image_bytes = await asyncio.to_thread(append_input, spec, batch,
                total_bytes, copied_images, image_bytes)
        await asyncio.to_thread(progress.report, 'rendering', 0, force=True)
        result = await asyncio.to_thread(render, spec, progress)
        if await asyncio.to_thread(private.usage_bytes) > spec.limits.disk_bytes:
            raise WorkerFailure('disk_budget')
        return WorkerOutcome(exit_code=0, result=result)
    except ExportReadError:
        code = 'question_changed'
    except WorkerFailure as error:
        code = error.code
    except ExportRenderError as error:
        code = error.code
    except PayloadTooLargeError:
        code = 'output_budget'
    except MemoryError:
        code = 'memory_budget'
    except Exception as error:
        logger.warning('导出工作进程失败 task={} error={}', spec.claim.task_id, type(error).__name__)
        code = 'worker_failed'
    try:
        await asyncio.to_thread(partial.unlink, missing_ok=True)
    except OSError as error:
        logger.warning('导出部分文件清理失败 task={} error={}', spec.claim.task_id, type(error).__name__)
    return WorkerOutcome(exit_code=10, error_code=code)
