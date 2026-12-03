"""字体回退：把主字体缺字的字符单独用备用字体渲染。

题库内容里混着从 PDF/Word 抄来的符号（如 U+2022 •、≥、≈），
SimHei/SimSun 的 cmap 里未必有，ReportLab 会画成方框（tofu）。
这里在生成 Paragraph 前把这些字符包进 <font name="QBFallback">…</font>，
用系统里确定包含它们的字体（微软雅黑 / 宋体）显示。
"""
from __future__ import annotations

import logging
from xml.sax.saxutils import escape

from .symbol_normalize import normalize_export_text
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

logger = logging.getLogger(__name__)

FALLBACK_FONT_NAME = "QBFallback"
_CANDIDATES = (
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simsun.ttc",
    # Linux CI / 服务器：DejaVu 几乎必装，且有 •、 等符号
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
)
_registered: str | None = None
_attempted = False


def ensure_fallback_font() -> str | None:
    """注册备用字体；失败只记日志，调用方退回主字体。"""
    global _registered, _attempted
    if _attempted:
        return _registered
    _attempted = True
    for path in _CANDIDATES:
        try:
            pdfmetrics.registerFont(TTFont(FALLBACK_FONT_NAME, path))
            _registered = FALLBACK_FONT_NAME
            return _registered
        except Exception as exc:  # 缺文件、字体损坏都退回主字体
            logger.warning("fallback font unavailable: %s (%s)", path, exc)
    return None


def _primary_face(font_name: str):
    """取主字体的 cmap；内置字体（Helvetica 等）没有 cmap，返回 None。"""
    try:
        face = pdfmetrics.getFont(font_name).face
    except Exception:
        return None
    return face if getattr(face, "charToGlyph", None) else None


def escape_with_fallback(text: str, font_name: str) -> str:
    """转义并给主字体缺字的字符套上备用字体（不改变文字内容）。"""
    text = normalize_export_text(text)
    fallback = ensure_fallback_font()
    face = _primary_face(font_name)
    if not text:
        return ""
    if fallback is None or face is None:
        return escape(text)

    out: list[str] = []
    pending: list[str] = []

    def flush():
        if pending:
            out.append(f'<font name="{fallback}">{escape("".join(pending))}</font>')
            pending.clear()

    for char in text:
        if char == "\n":
            flush()
            out.append("<br/>")
            continue
        missing = ord(char) > 0x7E and ord(char) not in face.charToGlyph
        if missing:
            pending.append(char)
        else:
            flush()
            out.append(escape(char))
    flush()
    return "".join(out)