"""IMP-15 protected PDF extraction and unpublished preview ownership."""

import asyncio
import time
from io import BytesIO
from unittest.mock import AsyncMock

import fitz
from fastapi import UploadFile
from PIL import Image
import pytest

from app.api import imports
from app.services import document_vision
from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner


def pdf_bytes():
    stream = BytesIO()
    with Image.new("RGB", (4, 4), "red") as image:
        image.save(stream, format="PNG")
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Read the diagram and explain your answer.")
        page.insert_image(fitz.Rect(30, 60, 50, 80), stream=stream.getvalue())
        return document.tobytes()


async def heuristic_result(text, timeout):
    questions = [SmartParseService._to_dict(question, index)
                 for index, question in enumerate(_heuristic_parse(text))]
    return {"questions": questions, "total_count": len(questions),
            "expected_count": len(questions), "mode": "heuristic", "warning": ""}


@pytest.mark.asyncio
async def test_pdf_native_parser_never_runs_in_api_process(smart_doc_env, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("native PDF extraction executed inside the API process")

    monkeypatch.setattr(imports.smart_doc_parser, "_parse_pdf", forbidden)
    monkeypatch.setattr(document_vision, "parse_document_text", heuristic_result)
    monkeypatch.setattr(document_vision, "vision_configured", lambda: False)
    response = await imports.smart_doc_import(
        UploadFile(filename="native.pdf", file=BytesIO(pdf_bytes())), _owner(),
    )
    assert response.data["total_count"] == 1
    assert response.data["image_count"] == 1


@pytest.mark.asyncio
async def test_pdf_cancellation_during_ai_discards_unpublished_images(smart_doc_env, monkeypatch):
    _, upload_root, _ = smart_doc_env
    entered = asyncio.Event()

    async def hold(text, timeout):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(document_vision, "parse_document_text", hold)
    task = asyncio.create_task(imports.smart_doc_import(
        UploadFile(filename="cancel.pdf", file=BytesIO(pdf_bytes())), _owner(),
    ))
    try:
        await asyncio.wait_for(entered.wait(), 15)
        assert list(upload_root.rglob("img_*.png"))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list(upload_root.rglob("img_*.png"))
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_real_native_worker_preserves_text_image_bytes_and_metadata(tmp_path):
    from app.config import settings
    from app.services.pdf_process.contracts import PdfLimits
    from app.services.pdf_process.runtime import PdfProcessRuntime
    from app.services.smart_doc_parser import SmartDocParser
    source = tmp_path / 'native.pdf'
    source.write_bytes(pdf_bytes())
    expected = SmartDocParser()._parse_pdf(source)
    runtime = PdfProcessRuntime(PdfLimits.from_settings(settings), temp_root=tmp_path)
    actual = await runtime.extract(source)
    assert actual == expected
    assert actual.metadata == expected.metadata
    assert runtime.process.returncode == 0
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_real_scanned_pdf_ocr_runs_inside_the_same_guarded_worker(tmp_path):
    from PIL import ImageDraw, ImageFont
    from app.config import settings
    from app.services.pdf_process.contracts import PdfLimits
    from app.services.pdf_process.runtime import PdfProcessRuntime
    image = Image.new('RGB', (600, 800), 'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=32)
    draw.text((40, 120), '1. What is 2 plus 2?', font=font, fill='black')
    draw.text((40, 180), 'A. 4    B. 5', font=font, fill='black')
    draw.text((40, 380), '2. What is 3 plus 3?', font=font, fill='black')
    output = BytesIO()
    image.save(output, format='PNG')
    image.close()
    source = tmp_path / 'scan.pdf'
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_image(page.rect, stream=output.getvalue())
        document.save(source)
    runtime = PdfProcessRuntime(PdfLimits.from_settings(settings), temp_root=tmp_path)
    actual = await runtime.extract(source)
    assert actual.metadata['method'] == 'local_ocr'
    assert actual.metadata['question_count'] == 2
    assert len(actual[1]) == 2
    assert '2 plus 2' in actual[0] and '3 plus 3' in actual[0]
    assert runtime.process.returncode == 0
    assert not runtime.needs_recovery


@pytest.mark.asyncio
async def test_inline_ocr_has_its_own_hard_timeout(tmp_path):
    from app.config import settings
    from app.exceptions import BadRequestError
    from app.services.pdf_process.contracts import PdfLimits
    from tests.test_pdf_process_runtime import ProbeRuntime

    class HungOcr(ProbeRuntime):
        def _prepare(self, source):
            super()._prepare(source)
            (self.work_dir / 'probe-mode').write_text('ocr_timeout', encoding='ascii')

    source = tmp_path / 'scan.pdf'
    with fitz.open() as document:
        page = document.new_page()
        output = BytesIO()
        Image.new('RGB', (30, 40), 'white').save(output, format='PNG')
        page.insert_image(page.rect, stream=output.getvalue())
        document.save(source)
    limits = PdfLimits.from_settings(settings).model_copy(update={'timeout_seconds': 8.})
    limits.budget_settings['SMART_DOC_OCR_TIMEOUT_SECONDS'] = 1
    runtime = HungOcr(limits, temp_root=tmp_path)
    started = time.monotonic()
    with pytest.raises(BadRequestError, match='超时'):
        await runtime.extract(source)
    assert time.monotonic() - started < 4.5  # PDF timer8s cannot satisfy this assertion.
    assert runtime.process.returncode == 124 and not runtime.needs_recovery
