"""Native extraction and inline OCR execute only after OS protection is active."""
import os
from pathlib import Path
import threading

from app.config import settings
from app.exceptions import AppError, PayloadTooLargeError
from .contracts import MANIFEST_BYTES, PdfManifest


def run(root: Path, limits):
    for name, value in limits.budget_settings.items():
        setattr(settings, name, value)
    from app.services import pdf_ocr

    def inline_ocr(path):
        # A second process would escape Linux's single-process RLIMIT and is
        # forbidden by the one-process Windows Job. OCR shares this worker.
        timer = threading.Timer(settings.SMART_DOC_OCR_TIMEOUT_SECONDS, lambda: os._exit(124))
        timer.daemon = True
        timer.start()
        try:
            from app.services.pdf_ocr_worker import recognize_pdf
            return recognize_pdf(path, settings.SMART_DOC_OCR_PAGE_PIXELS,
                                 settings.SMART_DOC_OCR_TOTAL_PIXELS, limits.math_model_root)
        finally:
            timer.cancel()

    pdf_ocr.recognize_pages = inline_ocr
    try:
        from app.services.smart_doc_parser import SmartDocParser
        extracted = SmartDocParser()._parse_pdf(root / 'source.pdf')
        text, images = extracted
        if len(images) > 100:
            raise PayloadTooLargeError('PDF提取图片数量超过输出预算，请拆分文档')
        total = 0
        for index, data in enumerate(images):
            total += len(data)
            if (len(data) > settings.MAX_UPLOAD_SIZE_MB * 1024**2
                    or total > settings.SMART_DOC_SESSION_MAX_MB * 1024**2):
                raise PayloadTooLargeError('PDF提取图片字节超过输出预算，请拆分文档')
            with (root / f'image-{index}.bin').open('xb') as stream:
                stream.write(data)
        result = PdfManifest(state='ok', text=text, image_count=len(images),
                             metadata=getattr(extracted, 'metadata', {}))
        encoded = result.model_dump_json().encode('utf-8')
        if len(encoded) > MANIFEST_BYTES:
            raise PayloadTooLargeError('PDF文字和来源信息超过输出预算，请拆分文档')
    except MemoryError:
        result = PdfManifest(state='error', status_code=413, message='PDF解析超过内存预算，请拆分文档')
        encoded = result.model_dump_json().encode('utf-8')
    except AppError as exc:
        result = PdfManifest(state='error', status_code=exc.status_code if exc.status_code in (400, 413, 422) else 400,
                             message=exc.detail[:500])
        encoded = result.model_dump_json().encode('utf-8')
    except Exception:
        result = PdfManifest(state='error', status_code=400, message='PDF解析失败，请检查文件或拆分后重试')
        encoded = result.model_dump_json().encode('utf-8')
    with (root / 'result.json').open('xb') as stream:
        stream.write(encoded)
