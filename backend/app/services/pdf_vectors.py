"""原生 PDF 矢量路径按源位置裁图，预检所有裁图后再渲染。"""
import math

import fitz

from app.config import settings
from app.exceptions import BadRequestError


def vector_regions(page):
    drawings = page.get_drawings()
    if len(drawings) > 10000:
        raise BadRequestError('PDF 单页矢量路径数量超过上限；请拆分或转为扫描 PDF 后导入')
    if not drawings:
        return []
    # 先扩展线宽再裁到可见页，保留跨页边缘的路径及零高度数轴。
    bounds = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height)
    paint_bounds = page.get_bboxlog()
    visible = []
    for drawing in drawings:
        rect = drawing['rect']
        width = abs(drawing.get('width') or 0)
        # 多段折线的尖角最多按 PDF 默认 miter limit=10 留边。
        extension = width * (5 if len(drawing.get('items', [])) > 1 and drawing.get('lineJoin') == 0 else .5)
        if 2 in (drawing.get('lineCap') or ()):
            # 方形端帽沿切向和法向均伸出半个线宽，45°时坐标外扩最大。
            extension = max(extension, width / math.sqrt(2))
        padding = max(12, extension + 2)
        if not all(math.isfinite(v) for v in (*rect, padding)):
            raise BadRequestError('PDF 矢量图坐标无效；请重新导出文档')
        rect = fitz.Rect(rect.x0 - padding, rect.y0 - padding, rect.x1 + padding, rect.y1 + padding)
        if 's' in drawing['type']:
            # 中心路径的 rect 不含端帽/尖角；MuPDF 绘制边界考虑实际 graphics
            # state（含自定义 miter limit），用它兜底，不假定 limit 恒为10。
            seqno = drawing['seqno']
            if 0 <= seqno < len(paint_bounds) and paint_bounds[seqno][0] == 'stroke-path':
                rect |= fitz.Rect(paint_bounds[seqno][1])
            else:
                rect = fitz.Rect(bounds)
        rect &= bounds
        if not rect.is_empty:
            visible.append({**drawing, 'rect': rect})
    return page.cluster_drawings(drawings=visible, clip=bounds, final_filter=False)


def check_vector_budget(regions):
    total = 0
    for rect in regions:
        pixels = (math.ceil(rect.x1 * 2) - math.floor(rect.x0 * 2)) * (math.ceil(rect.y1 * 2) - math.floor(rect.y0 * 2))
        total += pixels
        if pixels > settings.SMART_DOC_OCR_PAGE_PIXELS or total > settings.SMART_DOC_OCR_TOTAL_PIXELS:
            raise BadRequestError('PDF 矢量图渲染像素预算超过上限；请拆分文档后导入')


def render_vector(page, rect):
    # 文本/路径坐标未旋转；get_pixmap 的 clip 使用旋转后的页面坐标。
    clip = rect * page.rotation_matrix
    return page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False).tobytes('png')
