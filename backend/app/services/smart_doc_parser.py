"""文档智能解析 — Word/PDF 提取文本+图片，暂存供预览"""

from __future__ import annotations

import io
import re
import shutil
import uuid
from pathlib import Path
from app.exceptions import BadRequestError, ValidationError
from typing import Any

from docx import Document
from docx.oxml.ns import qn
import fitz

from app.config import settings
from app.services.document_image_budget import document_image_budget
from app.services.image_validation import validate_image
from app.services.omml_math import omml_to_latex
from app.services.pdf_text_repair import restore_truncated_astral
from app.services.word_symbol_fonts import symbol_to_text


class ExtractedDocument(tuple):
    """保留旧的text/images二元解包，同时携带本次提取的来源信息。"""
    def __new__(cls, text, images, metadata):
        result = super().__new__(cls, (text, images))
        result.metadata = metadata
        return result


class SmartDocParser:
    """文档解析 + 图片暂存。

    流程:
      1. 解析文档 → 提取文本和图片字节
      2. 图片暂存到 uploads/smart_doc/{session_id}/
      3. 文本中图片位置替换为可访问的 URL
      4. DeepSeek 解析文本后，题目预览表带图片 URL
    """

    def __init__(self, max_images: int | None = None) -> None:
        self.MAX_IMAGES = max_images if max_images is not None else settings.SMART_DOC_MAX_IMAGES

    def _raise_image_limit(self) -> None:
        raise BadRequestError(
            f"文档图片数量超过上限 {self.MAX_IMAGES}；请分批导入或调整 SMART_DOC_MAX_IMAGES"
        )

    def parse(self, file_path: str | Path, filename: str = "") -> dict[str, Any]:
        """解析文档，暂存图片，返回文本+图片URLs。"""
        file_path = Path(file_path)
        suffix = file_path.suffix.lower()

        if suffix == ".doc":
            from app.services.office_conversion import converted_docx
            with converted_docx(file_path) as converted:
                extracted = self._parse_docx(converted)
        elif suffix == ".docx":
            extracted = self._parse_docx(file_path)
        elif suffix == ".pdf":
            extracted = self._parse_pdf(file_path)
        else:
            raise BadRequestError(f"不支持的格式: {suffix}")

        return self.stage_extracted(extracted, filename or file_path.name)

    def stage_extracted(self, extracted, filename: str) -> dict[str, Any]:
        """Validate and publish extraction output through the shared disk budget."""
        text, images = extracted
        metadata = getattr(extracted, "metadata", {})

        # 暂存图片到 session 目录
        session_id = uuid.uuid4().hex
        img_urls: list[str] = []
        # 校验在预算锁前完成；锁覆盖目录创建、全部写入和失败清理。
        for img_bytes in images:
            validate_image(img_bytes)
        with document_image_budget(
            session_id, sum(len(image) for image in images), new_session=True,
        ) as upload_dir:
            for i, img_bytes in enumerate(images):
                img_path = upload_dir / f"img_{i}.png"
                img_path.write_bytes(img_bytes)
                img_urls.append(f"/uploads/smart_doc/{session_id}/img_{i}.png")

        from app.services.import_batch.preview_rows import numbering_markers
        metadata = dict(metadata)
        # 独立观测计数器：字面题号标记数，与产品切题规则无关，供批次台账比对。
        metadata.setdefault('numbering_markers', numbering_markers(text))
        return {
            "text": text,
            "image_urls": img_urls,
            "image_count": len(img_urls),
            "session_id": session_id,
            "filename": filename,
            "extraction": metadata,
        }

    # ----------------------------------------------------------------
    # Word
    # ----------------------------------------------------------------

    def _parse_docx(self, file_path: Path) -> tuple[str, list[bytes]]:
        """解析 docx：按文档真实顺序输出文字与图片占位符。

        - 图片占位符插在其所在 run 的位置（图在文中哪，占位符就在哪），
          而不是集中堆在段落文字之前——否则 AI 会把图归属到错误的题目。
        - 表格按其在文档中的位置插入（此前整体挪到文末会打乱题序导致漏题/错配）。
        - 图片超过配置上限时明确拒绝整份文档，不返回残缺题目。
        """
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(str(file_path))
        from app.services.word_numbering import WordNumbering
        from app.services.question_blocks import CHINESE_DOT_NUMBER
        from app.services.word_legacy import image_sources, read_preview, select_alternative
        from app.services.word_metafile import MetafileRenderer
        from app.services.word_drawings import WordDrawingRenderer
        from app.services.word_figure_pairs import PAIR, drawing_caption
        from app.services.word_equations import read_equation
        from app.services.word_run_scripts import WordRunScripts
        numbering = WordNumbering(doc)
        run_scripts = WordRunScripts(doc)
        metafile_renderer = MetafileRenderer()
        drawing_renderer = WordDrawingRenderer(doc.element.body,max_images=self.MAX_IMAGES,
            budget=metafile_renderer.budget,part=doc.part)
        images: list[bytes] = []
        text_parts: list[str] = []
        legacy_indices: list[int] = []
        metafile_indices: list[int] = []
        drawing_indices: list[int] = []
        drawing_labels: dict[int, int] = {}
        figure_rows = {}
        formula_count = 0
        mtef_formula_count = 0
        run_script_formula_count = 0

        def _collect_images_from_element(element, paragraph_parts) -> None:
            """收集元素内的图片，按位置插入占位符（超限即拒绝）。

            DrawingML/VML 共用关系校验，只读取选定兼容分支中的可显示预览。
            """
            nonlocal formula_count, mtef_formula_count
            if element.tag == qn('w:object'):
                equation = read_equation(doc.part, element)
                if equation is not None:
                    paragraph_parts.append('$' + equation + '$')
                    formula_count += 1
                    mtef_formula_count += 1
                    return
            if drawing_renderer.contains(element):
                if len(images) >= self.MAX_IMAGES:
                    self._raise_image_limit()
                images.append(drawing_renderer.image(element))
                index=len(images)-1
                legacy_indices.append(index)
                drawing_indices.append(index)
                label = drawing_caption(element)
                if label is not None:
                    drawing_labels[index] = label
                paragraph_parts.append(f"{{{{img:{index}}}}}")
                return
            references = list(image_sources(element))
            if not references:
                raise BadRequestError('Word对象没有可读取的图片预览；请转为原生公式或PNG图片后导入')
            for rel_id, legacy, source_element in references:
                if len(images) >= self.MAX_IMAGES:
                    self._raise_image_limit()
                img_data, converted = read_preview(doc.part, rel_id, metafile_renderer, source_element)
                images.append(img_data)
                index = len(images) - 1
                if legacy or converted or element.tag == qn('w:object'):
                    legacy_indices.append(index)
                if converted:
                    metafile_indices.append(index)
                paragraph_parts.append(f"{{{{img:{index}}}}}")

        def _emit_math(element, paragraph_parts):
            nonlocal formula_count
            paragraph_parts.append('$' + omml_to_latex(element) + '$')
            formula_count += len(list(element.iter(qn('m:oMath'))))

        def _emit_alternative(element, paragraph_parts):
            before = len(paragraph_parts)
            _emit_children(select_alternative(element), paragraph_parts)
            if not ''.join(paragraph_parts[before:]).strip():
                raise BadRequestError('Word兼容对象没有可读取的预览；请转为原生公式或PNG图片后导入')

        def _emit_run(run_element, paragraph_parts) -> None:
            """按 run 内子元素的真实顺序输出：文字与图片占位符交错。

            同一 run 中 drawing 位于 w:t 之后时，占位符必须在文字之后，
            否则图片会归属到错误的题目。
            """
            nonlocal formula_count, run_script_formula_count
            for child in run_element:
                tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if tag == "t":
                    text, scripted = run_scripts.render(run_element, child.text or '')
                    if scripted:
                        run_scripts.append(paragraph_parts, text)
                    else:
                        paragraph_parts.append(text)
                    formula_count += int(scripted)
                    run_script_formula_count += int(scripted)
                elif tag == 'sym':
                    paragraph_parts.append(symbol_to_text(
                        child.get(qn('w:font')) or '', child.get(qn('w:char')) or ''))
                elif tag in ("drawing", "pict", "object"):
                    _collect_images_from_element(child, paragraph_parts)
                elif tag == 'AlternateContent':
                    _emit_alternative(child, paragraph_parts)
                elif tag in ("br", "cr"):
                    paragraph_parts.append("\n")
                elif tag == "tab":
                    paragraph_parts.append("\t")
                elif tag in ("oMath", "oMathPara"):
                    _emit_math(child, paragraph_parts)

        def _emit_children(element, paragraph_parts):
            for child in element:
                tag = child.tag.split('}')[-1]
                if tag == 'r':
                    _emit_run(child, paragraph_parts)
                elif tag == 'oMath':
                    _emit_math(child, paragraph_parts)
                elif tag in ('drawing', 'pict', 'object'):
                    _collect_images_from_element(child, paragraph_parts)
                elif tag == 'AlternateContent':
                    _emit_alternative(child, paragraph_parts)
                elif tag in ('oMathPara', 'hyperlink', 'sdt', 'sdtContent', 'ins'):
                    _emit_children(child, paragraph_parts)

        def _expose_picture_question_number(text):
            # Floating drawings may precede the written number inside its
            # own paragraph. Keep those pictures with that question. Only
            # unambiguous prefixes are moved; circled/Chinese steps stay put.
            leading = re.match(r'^(?P<images>(?:\{\{img:\d+\}\}[ \t]*)+)(?P<body>.+)$', text, re.S)
            if leading:
                from app.services.question_blocks import START
                numbered = leading['body']
                start = START.match(numbered)
                if (start and re.match(r'^\s*(?:\d|【|Q\d|第\s*\d)', numbered)
                        and not re.match(r'^\s*\d+[.．]\d', numbered)):
                    return numbered[:start.end()] + leading['images'].rstrip() + numbered[start.end():]
            return text

        def _emit_paragraph(para) -> None:
            """按 run 顺序输出段落内容。"""
            label = numbering.label(para)
            first_image = len(images)
            paragraph_parts = [label]
            _emit_children(para._p, paragraph_parts)
            body = "".join(paragraph_parts[1:])
            text = (label + body).strip()
            if re.fullmatch(r'\s*\d{1,3}[.．]', label) and body[:1].isdecimal():
                raise BadRequestError('自动题号与正文数字缺少间隔；请在Word编号后添加空格或制表符')
            if re.fullmatch(rf'\s*(?:\d{{4}}|{CHINESE_DOT_NUMBER})[.．]', label) and body[:1].isdecimal():
                raise BadRequestError('四位或中文自动题号与正文数字缺少间隔；请在Word编号后添加空格或制表符')
            if re.fullmatch(r'\s*Q\d{1,4}', label) and body[:1].isdecimal():
                raise BadRequestError('Q自动题号与正文数字缺少间隔；请在Word编号后添加标点、空格或制表符')
            if text:
                text_parts.append(text)
                if para._p.getparent() is doc.element.body and len(images) == first_image + 2:
                    match = PAIR.fullmatch(text)
                    pair = (first_image, first_image + 1)
                    if match and tuple(map(int, match.groups())) == pair:
                        native = {i:drawing_labels[i] for i in pair if i in drawing_labels}
                        if native:
                            figure_rows[text] = (pair, native)

        # 按文档 body 的真实顺序遍历段落与表格
        for child in doc.element.body.iterchildren():
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            if tag == "p":
                _emit_paragraph(Paragraph(child, doc))
            elif tag == "tbl":
                # 表格单元格中的图片也必须沿用段落/run 级遍历；只读取
                # cell.text 会吞掉 drawing，造成选项图片遗漏。合并单元格会在
                # row.cells 中重复出现，因此按 XML 单元格去重。
                # 保留 XML 元素本身；临时 Python 代理的 id 会复用，可能误跳过后续单元格。
                seen_cells: set[Any] = set()
                for row in Table(child, doc).rows:
                    for cell in row.cells:
                        cell_identity = cell._tc
                        if cell_identity in seen_cells:
                            continue
                        seen_cells.add(cell_identity)
                        for paragraph in cell.paragraphs:
                            _emit_paragraph(paragraph)

        from app.services.word_solution_merge import merge_word_sections
        text_parts = run_scripts.finish_answer_lines(text_parts)
        text,section_metadata = merge_word_sections("\n".join(text_parts), figure_rows=figure_rows, images=images)
        if not section_metadata.get('merged_solution_sections'):
            # Pair independent answer sections first: that merger understands
            # pictures before numeric solution labels and preserves ownership.
            # Other documents still expose proof questions, even when their
            # text begins with "证明：" or another solution-like word.
            text = "\n".join(_expose_picture_question_number(part) for part in text_parts)
        return ExtractedDocument(text, images, {
            **section_metadata,
            "method": "native_word", "formula_count": formula_count,
            "mtef_formula_count": mtef_formula_count,
            "run_script_formula_count": run_script_formula_count,
            "run_script_degraded_count": run_scripts.degraded,
            "legacy_image_indices": legacy_indices,
            "metafile_image_indices": metafile_indices,
            "office_drawing_image_indices": drawing_indices,
            "warnings": (['旧式对象已保留来源预览图，未转换为可编辑公式，请核对公式内容及归属。'] if legacy_indices else [])
                        + (['WMF/EMF来源预览已由本机渲染为PNG，请核对字体、公式内容及归属。'] if metafile_indices else [])
                        + (['Word组合图已由本机兼容引擎渲染为PNG，请核对图形与题目归属。'] if drawing_indices else [])
                        + ([f'Word上下标中的非数学文字（中文、全角标点与符号）已按原文降级为普通文字（{run_scripts.degraded} 处），请人工核对排版语义。'] if run_scripts.degraded else []),
        })

    # ----------------------------------------------------------------
    # PDF
    # ----------------------------------------------------------------

    def _parse_pdf(self, file_path: Path) -> tuple[str, list[bytes]]:
        pdf = fitz.open(str(file_path))
        images: list[bytes] = []
        text_parts: list[str] = []

        try:
            if len(pdf) > settings.SMART_DOC_MAX_PAGES:
                raise ValidationError(
                    f"PDF 页数超过上限 {settings.SMART_DOC_MAX_PAGES}；请拆分文档后导入"
                )
            from app.services.pdf_source_budget import check_pdf_source_budget
            image_counts = check_pdf_source_budget(pdf)
            from app.services.pdf_ocr import requires_ocr, extract_scan_document
            if requires_ocr(pdf):
                return ExtractedDocument(*extract_scan_document(file_path, pdf))
            from app.services.pdf_vectors import vector_regions, check_vector_budget, render_vector
            # get_text("dict") materializes embedded image bytes. Admit the
            # entire document's bitmap/vector count and render budget first.
            image_count = sum(image_counts)
            if image_count > self.MAX_IMAGES:
                self._raise_image_limit()
            page_regions = []
            all_regions = []
            for page in pdf:
                regions = vector_regions(page)
                image_count += len(regions)
                if image_count > self.MAX_IMAGES:
                    self._raise_image_limit()
                page_regions.append(regions)
                all_regions.extend(regions)
            check_vector_budget(all_regions)
            sources = []
            for page, regions in zip(pdf, page_regions):
                blocks = []
                for block in page.get_text("dict").get("blocks", []):
                    if block.get('type') == 0:
                        # 一个文本块可能含连续两题；必须逐行与图交错。
                        blocks.extend({'type': 0, 'bbox': line['bbox'], 'lines': [line]}
                                      for line in block.get('lines', []))
                    else:
                        blocks.append(block)
                vector_blocks = [{'type': 'vector', 'bbox': tuple(rect), 'rect': rect} for rect in regions]
                # 按阅读顺序遍历块：图片块与文本块天然交错，
                # 使 {{img:N}} 占位符落在其实际所属题目附近，AI 才能正确归属。
                for block in sorted([*blocks, *vector_blocks], key=lambda b: (b['bbox'][1], b['bbox'][0])):
                    if block.get('type') == 'vector':
                        images.append(render_vector(page, block['rect']))
                        sources.append({'image_index': len(images) - 1, 'page': page.number + 1,
                                        'kind': 'vector', 'bbox': list(block['rect'])})
                        text_parts.append(f"{{{{img:{len(images) - 1}}}}}")
                    elif block.get("type") == 1:  # 图片块
                        # 图片块自带 image 字节（block["number"] 并非可靠的 xref，
                        # 用 extract_image(number) 会抛 bad xref）
                        img_bytes = block.get("image")
                        if not img_bytes:
                            continue
                        if len(images) >= self.MAX_IMAGES:
                            self._raise_image_limit()
                        images.append(img_bytes)
                        text_parts.append(f"{{{{img:{len(images) - 1}}}}}")
                    elif block.get("type") == 0:  # 文本块
                        block_text = "\n".join(
                            "".join(span.get("text", "") for span in line.get("spans", []))
                            for line in block.get("lines", [])
                        ).strip()
                        if block_text:
                            text_parts.append(block_text)
        finally:
            pdf.close()
        text, repaired = restore_truncated_astral("\n".join(text_parts))
        warnings = (['矢量图已按源位置裁图，请核对分离图注、跨栏及跨题图形的归属。'] if sources else [])
        if repaired:
            warnings.append(f'PDF文本层有 {repaired} 处数学字母被截断成谚文码点，已按高字节补回；请核对字母与希腊字母内容。')
        return ExtractedDocument(text, images, {
            'method': 'native_pdf', 'vector_image_count': len(sources), 'source_regions': sources,
            'astral_repaired_count': repaired,
            'warnings': warnings,
        })


smart_doc_parser = SmartDocParser()
