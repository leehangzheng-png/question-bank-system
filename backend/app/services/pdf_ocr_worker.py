"""本地OCR子进程：只处理父进程指定的PDF，超时可整体终止。"""
import json
from pathlib import Path
import sys
import fitz


def recognize_pdf(source, max_page_pixels, max_total_pixels, math_model_root=None):
    from rapidocr_onnxruntime import RapidOCR
    if math_model_root:
        from app.services.math_ocr import create_engine
        engine = create_engine(math_model_root)
    else:
        engine = RapidOCR(det_limit_side_len=2000, max_side_len=2400,
                          intra_op_num_threads=2, inter_op_num_threads=2)
    pages = []
    total_pixels = 0
    in_choice = False
    with fitz.open(source) as document:
        for index, page in enumerate(document):
            scale = min(2.0, (max_page_pixels / (page.rect.width * page.rect.height)) ** 0.5 * 0.99)
            width, height = int(page.rect.width * scale + 1), int(page.rect.height * scale + 1)
            total_pixels += width * height
            if width * height > max_page_pixels or total_pixels > max_total_pixels:
                raise ValueError('OCR render pixel budget exceeded')
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            stats = None
            if math_model_root:
                from PIL import Image, ImageOps
                from app.services.math_ocr import merge_lines, ENGINE
                image = Image.frombytes('RGB', [pix.width,pix.height], pix.samples)
                source_image = image
                # Recognition-only copy removes pale scan watermarks. Source
                # crops below still come from the unmodified original PDF.
                image = ImageOps.grayscale(image).point(lambda p:255 if p>190 else 0).convert('RGB')
                pieces = engine.recognize(image,mfr_batch_size=4,return_text=False)
                from app.services.math_ocr import supplement_options, _section, _box
                pieces, graphic_options = supplement_options(engine,source_image,pieces,in_choice)
                for part in sorted(pieces,key=lambda p:_box(p)[1]):
                    mode = _section(part['text'].strip())
                    if mode is not None:
                        in_choice = mode
                result, stats = merge_lines(pieces,pix.width,pix.height)
            else:
                result, _ = engine(pix.tobytes('png'))
            fitz.TOOLS.store_shrink(100)
            pages.append({'page': index+1, 'width':pix.width, 'height':pix.height,
                          'scale':scale, 'lines':result or []})
            if stats is not None:
                pages[-1]['math_ocr'] = {'engine':ENGINE, **stats}
                pages[-1]['graphic_options'] = graphic_options
    return pages


def main():
    source, destination, max_page_pixels, max_total_pixels = sys.argv[1:]
    pages = recognize_pdf(source, int(max_page_pixels), int(max_total_pixels))
    Path(destination).write_text(json.dumps(pages, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main()
