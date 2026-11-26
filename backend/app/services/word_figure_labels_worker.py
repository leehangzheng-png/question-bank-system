"""Bounded offline figure-caption OCR inside the Office worker Job."""
import json
from pathlib import Path
import re
import sys


def footer_label(lines, height):
    captions = []
    for corners, text, confidence in lines or ():
        match = re.fullmatch(r'第\s*([1-9][0-9]{0,3})\s*题', text.strip())
        if match:
            if confidence < .98 or min(y for _, y in corners) < .65 * height:
                return None
            captions.append(int(match[1]))
    return captions[0] if len(captions) == 1 else None


def main():
    if sys.stdin.buffer.read(1) != b'G':
        return 125
    work, _, packages, count = sys.argv[1:]
    count = int(count)
    if not 1 <= count <= 16:
        return 126
    sys.path.insert(0, packages)
    import numpy as np
    from PIL import Image, ImageOps
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=2)
    labels = []
    for n in range(count):
        with Image.open(Path(work) / f'figure-{n}.png', formats=['PNG']) as picture:
            if picture.n_frames != 1 or max(picture.size) > 1000:
                labels.append(None)
                continue
            image = picture.convert('RGB').resize((2 * picture.width, 2 * picture.height))
            padded = ImageOps.expand(image, border=16, fill='white')
            lines, _ = engine(np.asarray(padded))
            labels.append(footer_label(lines, padded.height))
    (Path(work) / 'captions.json').write_text(json.dumps(labels), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
