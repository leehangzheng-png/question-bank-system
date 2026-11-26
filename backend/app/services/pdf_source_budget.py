"""只查元信息，在 PDF 位图解码/裁图/OCR 前检查文档级源像素。"""
import fitz

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError


def _pixels(width, height):
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise BadRequestError('PDF源图片尺寸无效，请重新导出文档')
    pixels = width * height
    if pixels > settings.IMAGE_MAX_FRAME_PIXELS:
        raise PayloadTooLargeError('PDF源图片像素超过解码预算，请缩小图片尺寸或拆分导入')
    return pixels


def _resource_mask_pixels(document, page, used_pixels, node_budget):
    """Read resource dictionaries, including transparency groups, without streams.

    PyMuPDF's high-level get_images omits ExtGState soft-mask groups. Its
    pinned MuPDF bindings let us enumerate direct and indirect dictionaries
    without serializing/parsing PDF syntax or constructing image decoders.
    """
    m = fitz.mupdf
    stack = []
    seen = set()
    mask_pixels = 0
    error = None
    pdf = root = obj = width = height = mask = entries = annots = state = None

    def enqueue(obj, role, depth):
        if m.pdf_is_null(obj) and not m.pdf_is_indirect(obj):
            return True
        node_budget[0] += 1
        if node_budget[0] > 10000 or depth > 32:
            return False
        stack.append((obj, role, depth))
        return True

    try:
        pdf = m.PdfDocument(document.this)
        root = m.pdf_load_object(pdf, page.xref)
        if not enqueue(m.pdf_dict_get_inheritable(root, m.PDF_ENUM_NAME_Resources), 'resources', 0):
            raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
        # Annotation appearance images are reported by get_image_info, but
        # their masks live outside the page's ordinary resource dictionary.
        annots = m.pdf_dict_gets(root, 'Annots')
        if not m.pdf_is_null(annots):
            if not m.pdf_is_array(annots):
                raise BadRequestError('PDF批注资源无效，请重新导出文档')
            for index in range(m.pdf_array_len(annots)):
                if not enqueue(m.pdf_array_get(annots, index), 'annotation', 1):
                    raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
        while stack:
            obj, role, depth = stack.pop()
            xref = m.pdf_to_num(obj)
            if xref:
                identity = (role, xref)
                if identity in seen:
                    continue
                seen.add(identity)
            obj = m.pdf_resolve_indirect(obj)
            # A null XObject/font entry has no stream to decode. Real scans
            # may retain dangling unused resource names after editing. Keep
            # masks/resources strict; only the optional object itself is null.
            if role == 'object' and m.pdf_is_null(obj):
                continue
            if not m.pdf_is_dict(obj):
                raise BadRequestError('PDF源图片/遮罩资源无效，请重新导出文档')
            if role == 'annotation':
                for name in ('N', 'R', 'D'):
                    state = m.pdf_dict_getp(obj, f'AP/{name}')
                    if m.pdf_is_null(state):
                        continue
                    state_role = 'object' if m.pdf_is_stream(state) else 'appearance_states'
                    if not enqueue(state, state_role, depth + 1):
                        raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
                continue
            if role == 'appearance_states':
                for index in range(m.pdf_dict_len(obj)):
                    if not enqueue(m.pdf_dict_get_val(obj, index), 'object', depth + 1):
                        raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
                continue
            if role == 'resources':
                for category in ('XObject', 'ExtGState', 'Pattern', 'Font'):
                    entries = m.pdf_dict_gets(obj, category)
                    if m.pdf_is_null(entries):
                        continue
                    if not m.pdf_is_dict(entries):
                        raise BadRequestError('PDF源图片资源无效，请重新导出文档')
                    for index in range(m.pdf_dict_len(entries)):
                        if not enqueue(m.pdf_dict_get_val(entries, index), 'object', depth + 1):
                            raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
                continue
            if role == 'mask' or m.pdf_to_name(m.pdf_dict_gets(obj, 'Subtype')) == 'Image':
                width = m.pdf_resolve_indirect(m.pdf_dict_gets(obj, 'Width'))
                height = m.pdf_resolve_indirect(m.pdf_dict_gets(obj, 'Height'))
                if not m.pdf_is_int(width) or not m.pdf_is_int(height):
                    raise BadRequestError('PDF源图片遮罩尺寸无效，请重新导出文档')
                pixels = _pixels(m.pdf_to_int64(width), m.pdf_to_int64(height))
                if role == 'mask':
                    mask_pixels += pixels
                    if (mask_pixels > settings.SMART_DOC_OCR_PAGE_PIXELS * 4
                            or used_pixels + mask_pixels > settings.SMART_DOC_OCR_TOTAL_PIXELS * 4):
                        raise PayloadTooLargeError('PDF源图片像素超过解码预算，请缩小图片尺寸或拆分导入')
                mask = m.pdf_dict_geta(obj, m.PDF_ENUM_NAME_SMask, m.PDF_ENUM_NAME_Mask)
                if not m.pdf_is_array(mask) and not m.pdf_is_name(mask):
                    if not enqueue(mask, 'mask', depth + 1):
                        raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
            if not enqueue(m.pdf_dict_gets(obj, 'Resources'), 'resources', depth + 1):
                raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
            if not enqueue(m.pdf_dict_getp(obj, 'SMask/G'), 'object', depth + 1):
                raise PayloadTooLargeError('PDF资源引用数量或深度超过预检预算，请拆分文档')
    except (ValueError, RuntimeError, m.FzErrorBase):
        error = BadRequestError('PDF源图片/遮罩资源无效，请重新导出文档')
    finally:
        # Tracebacks can retain borrowed MuPDF handles after Document.close(),
        # preventing the upload's finally block from unlinking it on Windows.
        # Do not keep native exceptions or native objects in the raised error.
        stack.clear()
        pdf = root = obj = width = height = mask = entries = annots = state = None
    if error is not None:
        raise error
    return mask_pixels


def check_pdf_source_budget(document):
    """Check every page before extraction; return displayed image counts."""
    total = 0
    counts = []
    node_budget = [0]
    for page in document:
        page_total = _resource_mask_pixels(document, page, total, node_budget)
        total += page_total
        infos = page.get_image_info()
        counts.append(len(infos))
        for info in infos:
            pixels = _pixels(info['width'], info['height'])
            total += pixels
            page_total += pixels
            if (page_total > settings.SMART_DOC_OCR_PAGE_PIXELS * 4
                    or total > settings.SMART_DOC_OCR_TOTAL_PIXELS * 4):
                raise PayloadTooLargeError('PDF源图片像素超过解码预算，请缩小图片尺寸或拆分导入')
    return counts
