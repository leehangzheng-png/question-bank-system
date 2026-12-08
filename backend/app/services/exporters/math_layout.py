"""Bounded offline formula artwork. Never silently print unsupported source."""
from collections import OrderedDict
from dataclasses import dataclass
import math
from threading import RLock
import xml.etree.ElementTree as ET

from .render_error import ExportRenderError
from .math_validation import checked_mathml

MAX_PIXELS = 4_000_000
MAX_DOCUMENT_PIXELS = 64_000_000
MAX_FORMULAS = 2000
MAX_PNG = 4 * 1024**2
MAX_CACHE_BYTES = 16 * 1024**2
_render_lock = RLock()  # Pinned font libraries use mutable glyph caches.


@dataclass(frozen=True)
class Formula:
    png: bytes
    width: float
    height: float
    baseline: float
    pixels: int
    source: str


def rasterize(source, size, display):
    import fitz
    import ziamath
    with _render_lock:
        try:
            mathml = checked_mathml(source, display, size)
        except ExportRenderError:
            raise
        except Exception as exc:
            # latex2mathml 对残缺写法会抛自己的异常（如 MissingEndError）：
            # 统一收敛成 formula_rendering，导出层才好按同一套规则降级。
            raise ExportRenderError('formula_rendering') from exc
        formula = ziamath.Math(mathml, size=size, margin=1)
        nodes, count = [formula.node], 0
        while nodes:
            node = nodes.pop()
            count += 1
            if count > 8192:
                raise ExportRenderError('formula_budget')
            if getattr(getattr(node, 'glyph', None), 'index', None) == 0:
                raise ExportRenderError('formula_rendering')
            nodes.extend(getattr(node, 'nodes', []))
        width, height = (value + 2 for value in formula.getsize())
        if (not all(math.isfinite(value) and value > 0 for value in (width, height))
                or width > 8192 / 3 or height > 400):
            raise ExportRenderError('formula_budget')
        pixels = math.ceil(width * 3) * math.ceil(height * 3)
        if pixels > MAX_PIXELS:
            raise ExportRenderError('formula_budget')
        # MuPDF does not render every SVG2 <use href> glyph. Compatibility
        # mode emits standalone paths; restore the pinned library's setting.
        previous = ziamath.config.svg2
        try:
            ziamath.config.svg2 = False
            svg = formula.svgxml()
        finally:
            ziamath.config.svg2 = previous
        # SVG has physical point dimensions; its viewBox stays in math units.
        svg.set('width', f'{width}pt')
        svg.set('height', f'{height}pt')
        encoded = ET.tostring(svg)
        if len(encoded) > MAX_PNG:
            raise ExportRenderError('formula_budget')
        with fitz.open(stream=encoded, filetype='svg') as vector:
            pdf = vector.convert_to_pdf()
        with fitz.open(stream=pdf, filetype='pdf') as document:
            png = document[0].get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False).tobytes('png')
        if len(png) > MAX_PNG:
            raise ExportRenderError('formula_budget')
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(png)) as image:
            if image.convert('L').getextrema()[0] == 255:
                raise ExportRenderError('formula_rendering')
        return Formula(png, width, height, formula.getyofst() - 1, pixels, source)


class MathRenderer:
    """A single export owns budgets and a bounded formula cache."""
    def __init__(self):
        self.count = self.pixels = self.cache_bytes = 0
        self.cache = OrderedDict()

    def render(self, source, *, size=11, display=False, max_width=430):
        self.count += 1
        if self.count > MAX_FORMULAS:
            raise ExportRenderError('formula_budget')
        try:
            key = (source, size, display)
            result = self.cache.get(key)
            if result is None:
                result = rasterize(source, size, display)
                self.cache[key] = result
                self.cache_bytes += len(result.png)
                while len(self.cache) > 128 or self.cache_bytes > MAX_CACHE_BYTES:
                    _, removed = self.cache.popitem(last=False)
                    self.cache_bytes -= len(removed.png)
            else:
                self.cache.move_to_end(key)
            self.pixels += result.pixels
            factor = min(1., max_width / result.width)
            if self.pixels > MAX_DOCUMENT_PIXELS or size * factor < 7:
                raise ExportRenderError('formula_budget')
            return Formula(result.png, result.width * factor, result.height * factor,
                           result.baseline * factor, result.pixels, result.source)
        except ExportRenderError:
            raise
        except Exception as exc:
            raise ExportRenderError('formula_rendering') from exc