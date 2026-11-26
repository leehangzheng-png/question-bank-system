"""Consistent CJK registration for ordinary and paper PDF output."""
from pathlib import Path
from threading import RLock

from loguru import logger

from .render_error import ExportRenderError

FONT_PATHS = (
    'C:/Windows/Fonts/simhei.ttf', 'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/simsun.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf',
    '/System/Library/Fonts/PingFang.ttc',
)
_font_lock = RLock()


def register_chinese_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    with _font_lock:
        for candidate in FONT_PATHS:
            if not Path(candidate).is_file():
                continue
            try:
                pdfmetrics.registerFont(TTFont('QBankChinese', candidate, subfontIndex=0))
                return 'QBankChinese'
            except Exception as exc:
                logger.warning('PDF中文字体候选不可用：{}', type(exc).__name__)
        try:
            pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
            return 'STSong-Light'
        except Exception as exc:
            raise ExportRenderError('font_rendering') from exc
