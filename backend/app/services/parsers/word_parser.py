"""Word 解析器 — python-docx 读取，支持图片提取。

格式约定:
  - 题目之间用 `---`（单独一行）分隔
  - 每条题目内可包含多个段落
  - 首段格式: [题型] [难度] [科目ID] 内容
    或自由文本，由解析器尽力识别
  - 选项以 A. B. C. D. 开头
  - 答案以 "答案：" 或 "Answer:" 开头
  - 解析以 "解析：" 或 "Explanation:" 开头

图片通过 inline_shapes / relationships 提取。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loguru import logger

from app.services.parsers.base_parser import BaseParser, ParsedQuestion

try:
    from docx import Document
    from docx.oxml.ns import qn
except ImportError:
    Document = None  # type: ignore[assignment]


class WordParser(BaseParser):
    """Word (.docx) 文件解析器。

    按 `---` 分隔符切分题目块，每个块解析为一道题目。
    """

    def __init__(self) -> None:
        """初始化 Word 解析器。"""
        if Document is None:
            raise ImportError("请安装 python-docx: pip install python-docx")

    def parse(self, file_path: Path) -> list[ParsedQuestion]:
        """解析 Word 文件。

        Args:
            file_path: docx 文件路径。

        Returns:
            题目列表。
        """
        doc = Document(str(file_path))

        # 提取所有段落文本和嵌入图片
        blocks = self._extract_blocks(doc)

        # 按 --- 分隔符切分
        questions: list[ParsedQuestion] = []
        current_lines: list[str] = []
        current_images: list[bytes] = []
        row_index = 1

        for block_type, content in blocks:
            if block_type == "text":
                if content.strip() == "---":
                    if current_lines:
                        q = self._parse_block(current_lines, current_images, row_index)
                        if q and q.content:
                            questions.append(q)
                            row_index += 1
                    current_lines = []
                    current_images = []
                else:
                    current_lines.append(content)
            elif block_type == "image":
                current_images.append(content)

        # 处理最后一个块
        if current_lines:
            q = self._parse_block(current_lines, current_images, row_index)
            if q and q.content:
                questions.append(q)

        return questions

    # ----------------------------------------------------------------
    # 内部方法
    # ----------------------------------------------------------------

    def _extract_blocks(self, doc) -> list[tuple[str, Any]]:
        """从文档中提取文本段落和图片。

        通过遍历 document body 的 XML 元素，
        按顺序区分 <w:p>（段落）和 <w:drawing>（图片）。

        Args:
            doc: python-docx Document 对象。

        Returns:
            [("text", str) | ("image", bytes), ...]。
        """
        blocks: list[tuple[str, Any]] = []

        body = doc.element.body
        for child in body:
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag

            if tag == "p":
                text = self._get_paragraph_text(child)
                blocks.append(("text", text))

                # 检查段落内的图片 (inline shapes)
                # 注意：必须逐个 drawing 取其自身的 blip——一个段落含多张图时，
                # 每张图都要取到各自的 blob，否则会重复返回第一张（图片错配的根源）。
                drawings = child.findall(qn("w:r") + "/" + qn("w:drawing"))
                for drawing in drawings:
                    img_data = self._extract_image_from_drawing(doc, drawing)
                    if img_data:
                        blocks.append(("image", img_data))

            elif tag in ("tbl",):
                # 跳过表格
                pass

        return blocks

    def _get_paragraph_text(self, p_element) -> str:
        """从 <w:p> 元素提取纯文本。

        Args:
            p_element: lxml 段落元素。

        Returns:
            段落文本。
        """
        texts: list[str] = []
        for t in p_element.iter(qn("w:t")):
            if t.text:
                texts.append(t.text)
        return "".join(texts)

    def _extract_image_from_drawing(self, doc, drawing_element) -> bytes | None:
        """从单个 <w:drawing> 元素提取图片数据。

        通过 rId → rels → image part 获取。
        注意：python-docx 的 Relationship 没有 blob 属性，真实字节在
        rel.target_part.blob 上（旧代码 hasattr(rel, "blob") 恒为 False，
        导致 Word 文件导入从未成功提取过任何图片）。

        Args:
            doc: Document 对象。
            drawing_element: <w:drawing> lxml 元素。

        Returns:
            图片字节数据或 None。
        """
        try:
            blips = drawing_element.findall(".//" + qn("a:blip"))
            for blip in blips:
                r_embed = blip.get(qn("r:embed"))
                if r_embed:
                    rel = doc.part.rels.get(r_embed)
                    if rel is not None and rel.target_part is not None:
                        try:
                            return rel.target_part.blob
                        except Exception as exc:  # noqa: BLE001 - 单张坏图不该拖垮整篇
                            logger.warning('读取内嵌图片失败（rel={}）：{}', r_embed,
                                           type(exc).__name__)
                            continue
        except Exception as exc:  # noqa: BLE001 - 解析失败按"无图"继续，但要留痕
            logger.warning('解析 <w:drawing> 失败，按无图处理：{}', type(exc).__name__)
        return None

    def _parse_block(
        self,
        lines: list[str],
        images: list[bytes],
        row_index: int,
    ) -> ParsedQuestion | None:
        """解析一个题目块（`---` 分隔的文本+图片）。

        Args:
            lines: 文本行列表。
            images: 图片字节列表。
            row_index: 题目序号。

        Returns:
            ParsedQuestion 或 None。
        """
        full_text = "\n".join(lines).strip()
        if not full_text:
            return None

        qtype: int = 1
        difficulty: int = 3
        subject_id: int | None = None
        content_parts: list[str] = []
        options: list[str] = []
        answer: Any = ""
        explanation: str | None = None

        mode: str = "content"  # content | options | answer | explanation
        img_seq = 0

        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue

            # 答案行
            if stripped.startswith("答案：") or stripped.lower().startswith("answer:"):
                mode = "answer"
                ans_text = stripped.split("：", 1)[-1] if "：" in stripped else stripped.split(":", 1)[-1]
                answer = self.normalize_answer(ans_text.strip(), qtype)
                continue

            # 解析行
            if stripped.startswith("解析：") or stripped.lower().startswith("explanation:"):
                mode = "explanation"
                exp_text = stripped.split("：", 1)[-1] if "：" in stripped else stripped.split(":", 1)[-1]
                explanation = exp_text.strip()
                continue

            if mode == "answer" or mode == "explanation":
                # 续行
                if mode == "answer":
                    # 答案已捕获，忽略续行
                    pass
                else:
                    explanation = (explanation or "") + "\n" + stripped
                continue

            # 选项行（以 A. B. C. D. 等开头）
            if (len(stripped) >= 2 and stripped[0].isalpha()
                    and stripped[1] in (".", "．", "、", ")", "）")):
                mode = "options"
                options.append(stripped)
                continue

            if mode == "options":
                # 检查是否仍是选项续行
                if (len(stripped) >= 2 and stripped[0].isalpha()
                        and stripped[1] in (".", "．", "、", ")", "）")):
                    options.append(stripped)
                else:
                    content_parts.append(stripped)
                    mode = "content"
                continue

            # 内容行：尝试识别题型/难度前缀
            if mode == "content" and not content_parts:
                # 首段可能包含 [单选] [3] 等元信息
                line_copy = stripped
                # 提取题型
                for type_name, _type_val in self.TYPE_MAP.items():
                    if line_copy.startswith(f"[{type_name}]"):
                        qtype = _type_val
                        line_copy = line_copy[len(f"[{type_name}]"):].strip()
                        break
                # 提取难度
                import re
                diff_match = re.match(r"^\[(\d)\]\s*", line_copy)
                if diff_match:
                    difficulty = self.normalize_difficulty(int(diff_match.group(1)))
                    line_copy = line_copy[diff_match.end():].strip()

                stripped = line_copy

            content_parts.append(stripped)

        # 构建 content，插入图片占位符
        content = "\n".join(content_parts).strip()
        if images:
            for i, _img in enumerate(images):
                content += f"\n{{{{img:{i}}}}}"

        if not content:
            return None

        return ParsedQuestion(
            type=qtype,
            subject_id=subject_id,
            difficulty=difficulty,
            content=content,
            options=options if options else None,
            answer=answer if answer != "" else "",
            explanation=explanation,
            images=list(images),
            row_index=row_index,
        )
