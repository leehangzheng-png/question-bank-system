"""Bounded, offline process probes selected only by a test runtime subclass."""
import json
import os
from pathlib import Path
import time


def result(root, **values):
    if values.get('state') == 'ok':
        values.setdefault('metadata', {'method': 'native_pdf', 'vector_image_count': 0,
                                      'source_regions': [], 'warnings': []})
    (root / 'result.json').write_text(json.dumps(values), encoding='utf-8')


def run(root, limits):
    selector = root / 'probe-mode'
    mode = (selector.read_text(encoding='ascii') if selector.exists()
            else (root / 'source.pdf').read_text(encoding='ascii').splitlines()[-1])
    (root / 'pid').write_text(str(os.getpid()), encoding='ascii')
    if mode == 'ocr_timeout':
        from app.services import pdf_ocr_worker
        from app.services.pdf_process import worker
        def hang(*args):
            time.sleep(10)
            return []
        pdf_ocr_worker.recognize_pdf = hang
        worker.run(root, limits)
        return
    if mode == 'bad_manifest':
        (root / 'result.json').write_text('{', encoding='ascii')
        return
    if mode == 'oversized_manifest':
        (root / 'result.json').write_bytes(b'x' * (4 * 1024**2 + 1))
        return
    if mode == 'missing_image':
        result(root, state='ok', text='missing image', image_count=1)
        return
    if mode == 'exit':
        result(root, state='ok', text='probe complete')
        return
    if mode == 'invalid_metadata':
        result(root, state='ok', text='bad metadata', metadata={
            'method': 'native_pdf', 'vector_image_count': 0, 'source_regions': [], 'warnings': [1]})
        return
    if mode in ('image_exact', 'image_over', 'total_over', 'hardlink_image'):
        data = b'a' * (1024**2 + (mode == 'image_over'))
        (root / 'image-0.bin').write_bytes(data)
        count = 1
        if mode == 'total_over':
            (root / 'image-1.bin').write_bytes(b'b')
            count = 2
        if mode == 'hardlink_image':
            os.link(root / 'image-0.bin', root / 'alias.bin')
        result(root, state='ok', text='bounded output', image_count=count)
        return
    blocks = []
    for _ in range(200):
        with (root / 'heartbeat').open('ab') as stream:
            stream.write(b'.')
        if mode == 'memory':
            try:
                blocks.append(bytearray(16 * 1024**2))
            except MemoryError:
                result(root, state='error', status_code=413, message='PDF memory budget exceeded')
                return
            if len(blocks) == 16:
                result(root, state='ok', text='memory limit was not enforced')
                return
        time.sleep(.05)
    result(root, state='ok', text='hang probe ended')
