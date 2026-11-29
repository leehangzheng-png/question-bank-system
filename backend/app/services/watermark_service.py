"""水印服务 — PDF 页面水印 + 图片水印叠加。

支持 reportlab PDF 画布水印（对角线文字 + 底部信息行）
和 Pillow 图片水印（半透明文字叠加）。
"""

from __future__ import annotations

import math
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage


def local_timestamp(now: datetime | None = None) -> str:
    """水印上的时间用**本地墙钟**，因为它是印给人看的。

    这与库内"统一存 UTC、由前端换算"是两件事：导出文件离开系统后没人再换算，
    印 UTC 只会让人看不懂。局域网/容器部署时以**服务器时区**为准，需要时把容器
    时区对齐到使用者时区即可（本函数不接收 tz 参数，避免出现两套时间口径）。
    """
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M")


class WatermarkService:
    """PDF / 图片水印服务。

    用法:
        ws = WatermarkService(username="admin")
        # PDF: doc.build(story, onFirstPage=ws.on_pdf_page, onLaterPages=ws.on_pdf_page)
        # 图片: watermarked = ws.apply_to_image(pil_image)
    """

    def __init__(
        self,
        username: str = "",
        text: str = "",
        opacity: float = 0.08,
        font_size: int = 10,
        enabled: bool = True,
        pdf_font: str = "Helvetica",
    ) -> None:
        """初始化水印服务。

        Args:
            username: 当前用户名。
            text: 自定义水印文字（留空则自动生成 "{username} | {timestamp}"）。
            opacity: 透明度 0.0–1.0（PDF 用 fillAlpha，图片用 alpha 合成）。
            font_size: 水印字号。
            enabled: 是否启用水印。
            pdf_font: PDF 水印使用的字体名（含中文时应传入已注册的中文字体，
                否则中文会渲染为乱码/黑块）。
        """
        self.username = username
        self.opacity = max(0.0, min(1.0, opacity))
        self.font_size = font_size
        self.enabled = enabled
        self.pdf_font = pdf_font

        if text:
            self.text = text
        else:
            ts = local_timestamp()
            self.text = f"{username} | {ts}" if username else ts

    # ----------------------------------------------------------------
    # PDF 水印
    # ----------------------------------------------------------------

    def on_pdf_page(self, canvas, doc) -> None:
        """reportlab onPage 回调 — 在每页叠加水印。

        用法:
            doc.build(story, onFirstPage=ws.on_pdf_page, onLaterPages=ws.on_pdf_page)

        Args:
            canvas: reportlab Canvas 对象。
            doc: reportlab Document 对象。
        """
        if not self.enabled:
            return

        from reportlab.lib.colors import HexColor

        page_w, page_h = doc.pagesize
        cx, cy = page_w / 2, page_h / 2

        canvas.saveState()

        # 1. 对角线文字（大号，居中，旋转 30°）
        canvas.setFillAlpha(min(1.0, self.opacity))
        canvas.setFillColor(HexColor("#000000"))
        canvas.setFont(self.pdf_font, self.font_size * 3)

        # 计算旋转后的文字尺寸（近似；中文字符按全宽 0.9 估算更准）
        has_cjk = any('\u4e00' <= ch <= '\u9fff' for ch in self.text)
        char_width = 0.9 if has_cjk else 0.45
        angle = math.radians(30)
        text_w_est = len(self.text) * self.font_size * 3 * char_width
        text_h_est = self.font_size * 3

        # 居中旋转
        canvas.translate(cx, cy)
        canvas.rotate(30)
        canvas.drawString(-text_w_est / 2, -text_h_est / 2, self.text)
        canvas.rotate(-30)
        canvas.translate(-cx, -cy)

        # 2. 底部水印行（小号，不旋转，靠右下）
        canvas.setFont(self.pdf_font, self.font_size)
        canvas.setFillAlpha(min(1.0, self.opacity * 1.5))  # 略深一点
        canvas.drawString(page_w * 0.08, page_h * 0.04, self.text)

        canvas.restoreState()

    # ----------------------------------------------------------------
    # 图片水印
    # ----------------------------------------------------------------

    def apply_to_image(self, image: "PILImage") -> "PILImage":
        """给 Pillow Image 叠加半透明水印文字。

        返回新 Image（不修改原图），RGBA 模式。

        Args:
            image: Pillow Image 对象。

        Returns:
            叠加水印后的 Image（RGBA）。
        """
        if not self.enabled:
            return image.convert("RGBA") if image.mode != "RGBA" else image

        try:
            from PIL import ImageDraw, ImageFont
        except ImportError:
            return image

        # 确保 RGBA
        if image.mode != "RGBA":
            base = image.convert("RGBA")
        else:
            base = image.copy()

        w, h = base.size
        overlay = ImageDraw.Draw(base, "RGBA")

        # 字号：图片宽度的 4%（最小 12px）
        font_size = max(12, int(w * 0.04))
        alpha = int(255 * self.opacity * 1.5)  # 比 PDF 略深
        alpha = max(10, min(255, alpha))

        # 尝试加载中文字体，降级默认字体
        font = self._load_font(font_size)

        # 底部居中
        bbox = overlay.textbbox((0, 0), self.text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x = (w - tw) / 2
        y = h - th - max(10, int(h * 0.03))

        # 先画暗色轮廓（增强可读性）
        overlay.text((x + 1, y + 1), self.text, font=font, fill=(0, 0, 0, alpha // 2))
        # 再画白色半透明
        overlay.text((x, y), self.text, font=font, fill=(255, 255, 255, alpha))

        return base

    @staticmethod
    def _load_font(size: int):
        """加载可用于 Pillow 的字体。"""
        try:
            from PIL import ImageFont

            # Windows 中文字体
            candidates = [
                "C:/Windows/Fonts/msyh.ttc",
                "C:/Windows/Fonts/simhei.ttf",
                "C:/Windows/Fonts/simsun.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                "/System/Library/Fonts/PingFang.ttc",
            ]
            for fp in candidates:
                if not Path(fp).exists():
                    continue
                try:
                    return ImageFont.truetype(fp, size)
                except Exception as exc:  # noqa: BLE001 - 单个候选坏了就换下一个
                    logger.warning('加载中文字体失败，回退默认字体：{}', type(exc).__name__)
            # 一个候选都不存在同样是降级：不写日志的话，"水印没有中文"这类
            # 部署问题在容器/CI 里完全无从查起。
            logger.warning('未找到可用中文字体，回退默认字体')
        except Exception as exc:  # noqa: BLE001 - 字体坏了要降级，但不能静默
            logger.warning('加载中文字体失败，回退默认字体：{}', type(exc).__name__)

        # 降级默认字体
        try:
            from PIL import ImageFont
            return ImageFont.load_default()
        except Exception:
            return None

    # ----------------------------------------------------------------
    # 图片字节接口（便捷方法）
    # ----------------------------------------------------------------

    def apply_to_image_bytes(self, data: bytes) -> bytes:
        """给图片字节数据叠加水印，返回水印后的字节。

        Args:
            data: 原始图片字节（PNG/JPEG/等）。

        Returns:
            水印后的 PNG 字节。
        """
        if not self.enabled:
            return data

        try:
            from PIL import Image
        except ImportError:
            return data

        img = Image.open(BytesIO(data))
        result = self.apply_to_image(img)
        out = BytesIO()
        result.save(out, format="PNG")
        return out.getvalue()
