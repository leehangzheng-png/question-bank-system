"""试卷导出的页面几何与图片尺寸：PDF / Word 共用的唯一来源。

改动这里的比例会同时改变 PDF 与 Word 的图片大小，避免两个导出器各写一套常量
（此前 PDF 是 430/220pt、Word 是 360/252pt，同一张图两边大小不同）。
"""
from __future__ import annotations

from dataclasses import dataclass

PT_PER_MM = 72 / 25.4


def mm_to_pt(value: float) -> float:
    """把毫米换算成 PDF/Word 使用的点（1pt = 1/72 英寸）。"""
    return value * PT_PER_MM


@dataclass(frozen=True)
class PageGeometry:
    """一张纸的尺寸与页边距（单位都是点）。"""

    page_width: float
    page_height: float
    margin_left: float
    margin_right: float
    margin_top: float
    margin_bottom: float

    @property
    def content_width(self) -> float:
        """版心宽度（去掉左右页边距）。"""
        return self.page_width - self.margin_left - self.margin_right

    @property
    def content_height(self) -> float:
        """版心高度（去掉上下页边距）。"""
        return self.page_height - self.margin_top - self.margin_bottom


# PDF 试卷：A4 + 左右 15mm / 上下 20mm（与 paper_pdf_exporter 的 SimpleDocTemplate 一致）
PDF_PAPER = PageGeometry(
    page_width=mm_to_pt(210), page_height=mm_to_pt(297),
    margin_left=mm_to_pt(15), margin_right=mm_to_pt(15),
    margin_top=mm_to_pt(20), margin_bottom=mm_to_pt(20),
)
# Word 试卷：A4 + 左右 25mm / 上下 20mm（与 paper_word_exporter 的 section 一致）
WORD_PAPER = PageGeometry(
    page_width=mm_to_pt(210), page_height=mm_to_pt(297),
    margin_left=mm_to_pt(25), margin_right=mm_to_pt(25),
    margin_top=mm_to_pt(20), margin_bottom=mm_to_pt(20),
)

# 图片上限：版心的宽/高比例。"question" 是题干/解析里的图，"option" 是选项里的图。
# 三档由试卷级设置选择（小/中/大），默认 medium。
IMAGE_RATIOS = {
    "small": {"question": (0.60, 0.12), "option": (0.34, 0.07)},
    "medium": {"question": (0.80, 0.20), "option": (0.45, 0.12)},
    "large": {"question": (0.90, 0.28), "option": (0.50, 0.16)},
}
IMAGE_SCALES = tuple(IMAGE_RATIOS)
DEFAULT_IMAGE_SCALE = "medium"
IMAGE_ROLES = ("question", "option")


def image_box(geometry: PageGeometry, role: str = "question", scale: str = DEFAULT_IMAGE_SCALE) -> tuple[float, float]:
    """返回该角色图片允许的最大 (宽, 高)，单位为点。scale 取 small/medium/large。"""
    if role not in IMAGE_ROLES:
        raise ValueError(f"unknown image role: {role}")
    if scale not in IMAGE_RATIOS:
        raise ValueError(f"unknown image scale: {scale}")
    width_ratio, height_ratio = IMAGE_RATIOS[scale][role]
    return (geometry.content_width * width_ratio, geometry.content_height * height_ratio)


def fit_image_size(width: float, height: float, max_width: float, max_height: float) -> tuple[float, float]:
    """等比缩放到上限之内；**绝不放大**小于上限的图（保持原尺寸）。"""
    if width <= 0 or height <= 0:
        raise ValueError("image size must be positive")
    if max_width <= 0 or max_height <= 0:
        raise ValueError("image box must be positive")
    factor = min(max_width / width, max_height / height, 1.0)
    return width * factor, height * factor