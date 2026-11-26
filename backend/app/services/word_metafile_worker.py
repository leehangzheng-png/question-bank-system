"""GO 前只载入标准库；父进程挂接 Windows Job 后才读取并渲染内嵌预览。"""
import os
from pathlib import Path
import sys
import threading


def main():
    timer = threading.Timer(5, lambda: os._exit(124))
    timer.daemon = True
    timer.start()
    if sys.stdin.buffer.read(1) != b'G':
        return 125
    timer.cancel()
    source, destination, dpi, width, height = sys.argv[1:]
    if not (0 < int(width) <= 65535 and 0 < int(height) <= 65535):
        return 126
    from PIL import Image, ImageChops
    if Path(source).suffix == '.wmf':
        from word_metafile_gdi import framed_wmf_to_emf
        width, height = int(width), int(height)
        emf = framed_wmf_to_emf(Path(source).read_bytes(), width, height, int(dpi))
        pixels = Image.core.drawwmf(emf, (width, height), (0, 0, width, height))
        rgb = Image.frombytes('RGB', (width, height), pixels, 'raw', 'BGR', (width * 3 + 3) & -4, -1)
    else:
        with Image.open(source, formats=['WMF']) as image:
            image.load(dpi=int(dpi))
            if not (0 < image.width <= int(width) and 0 < image.height <= int(height)):
                return 126
            rgb = image.convert('RGB')
    if ImageChops.difference(rgb, Image.new('RGB', rgb.size, 'white')).getbbox() is None:
        return 127
    rgb.save(Path(destination), format='PNG')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
