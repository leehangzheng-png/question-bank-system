"""生成小型真实图片，避免有效资产测试只使用 magic bytes。"""

from io import BytesIO

from PIL import Image


def make_image(format: str = "PNG", color: str = "red") -> bytes:
    output = BytesIO()
    with Image.new("RGB", (4, 4), color) as image:
        image.save(output, format=format)
    return output.getvalue()
