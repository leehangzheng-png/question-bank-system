"""矢量预览必须实际渲染并进入原有图片/复核链路。"""
from io import BytesIO
from pathlib import Path
import struct
import sys
import time

import pytest
from PIL import Image
from docx import Document
from docx.oxml import parse_xml

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_doc_parser import SmartDocParser
from app.services.word_metafile import MetafileRenderer
from tests.metafile_fixtures import wmf_line, emf_line
from tests.test_word_legacy_objects import NS, _image, _object, _save


native = pytest.mark.skipif(sys.platform != 'win32' or not hasattr(Image.core, 'drawwmf'),
                            reason='Requires existing Windows native metafile renderer')


@native
@pytest.mark.parametrize('width', [100, 110, 120, 130, 140])
def test_placeable_fractional_pixel_size_preserves_source_geometry(width):
    # Source: a line from (10,5) to (width-10,45) in a width-by-50 frame.
    # The old unframed native conversion stretches/crops it to the full canvas.
    # Check physical size and analytic source coordinates, independently of a
    # second call to the same native decoder.
    source = wmf_line(width=width)
    actual = MetafileRenderer().render(source)
    with Image.open(BytesIO(actual)) as decoded:
        size = ((width * 144 + 99) // 100, 72)
        assert decoded.size == size
        ink = decoded.convert('L').point(lambda value: 255 if value < 180 else 0)
        expected = (10 * size[0] / width, 5 * size[1] / 50,
                    (width-10) * size[0] / width, 45 * size[1] / 50)
        assert ink.getbbox() is not None
        # Bbox maxima are exclusive; native pen/coordinate quantization adds
        # another pixel. Two pixels still reject the old full-canvas crop.
        assert all(abs(actual - coordinate) <= 2 for actual, coordinate in zip(ink.getbbox(), expected))


def metafile_document(kind, placement='object'):
    data = {'wmf': wmf_line, 'emf': emf_line}[kind]()
    doc = Document()
    rid, _ = _image(doc, data, suffix=kind, content_type='image/x-' + kind)
    paragraph = doc.add_paragraph('1. 求公式')
    node = (_object(rid) if placement == 'object'
            else f'<w:drawing><a:blip r:embed="{rid}"/></w:drawing>')
    paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{node}</root>')[0])
    paragraph.add_run('的值。')
    return doc


@native
@pytest.mark.parametrize('kind', ['wmf', 'emf'])
@pytest.mark.parametrize('placement', ['object', 'drawing'])
def test_metafile_preview_renders_at_source_position(tmp_path, kind, placement):
    extracted = SmartDocParser()._parse_docx(_save(metafile_document(kind, placement), tmp_path))
    text, images = extracted
    assert text == '1. 求公式{{img:0}}的值。'
    assert len(images) == 1
    with Image.open(BytesIO(images[0])) as image:
        assert image.format == 'PNG'
        assert image.size == (144, 72)
        assert image.convert('L').getextrema()[0] < 200
    assert extracted.metadata['metafile_image_indices'] == [0]
    assert extracted.metadata['legacy_image_indices'] == [0]


@native
@pytest.mark.parametrize('kind', ['wmf', 'emf'])
def test_metafile_preview_is_persisted_as_png_and_requires_review(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    doc = SmartDocParser().parse(_save(metafile_document(kind), tmp_path))
    persisted = settings.upload_dir_path / 'smart_doc' / doc['session_id'] / 'img_0.png'
    assert persisted.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    result = prepare_document_preview(doc, {'mode': 'ai', 'questions': [
        {'type': 5, 'content_full': '求公式{{img:0}}的值。', 'options': None,
         'answer': None, 'explanation': '', 'uncertain': False}]})
    assert result['questions'][0]['uncertain'] is True
    assert 'PNG' in result['warning']


def changed(data, offset, fmt, value):
    result = bytearray(data)
    struct.pack_into(fmt, result, offset, value)
    return bytes(result)


@pytest.mark.parametrize('data', [
    wmf_line()[:20], changed(wmf_line(), 20, '<H', 0),
    changed(wmf_line(), 28, '<I', 99), changed(wmf_line(), 40, '<I', 999),
    changed(wmf_line(), len(wmf_line()) - 2, '<H', 1),
    emf_line()[:80], changed(emf_line(), 48, '<I', 99),
    changed(emf_line(), 52, '<I', 99), changed(emf_line(), 92, '<I', 999),
    changed(emf_line(), len(emf_line()) - 20, '<I', 54),
])
def test_damaged_metafile_rejected_without_launching_renderer(monkeypatch, data):
    from app.services import word_metafile as module
    def forbidden(*args, **kwargs):
        pytest.fail('Invalid container must not start a decoder')
    monkeypatch.setattr(module.subprocess, 'Popen', forbidden)
    with pytest.raises(BadRequestError, match='格式|损坏'):
        module.MetafileRenderer().render(data)


@pytest.mark.parametrize('data', [wmf_line(30000, 30000, 1),
                                  emf_line(frame_width=1_000_000_000, frame_height=1_000_000_000),
                                  emf_line(width=100000, height=100000)])
def test_metafile_source_and_target_pixels_rejected_before_decoder(monkeypatch, data):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.subprocess, 'Popen', lambda *a, **k: pytest.fail('No decoder before pixel guard'))
    with pytest.raises(PayloadTooLargeError, match='像素'):
        module.MetafileRenderer().render(data)


@pytest.mark.parametrize('budget', ['bytes', 'records'])
def test_encoded_and_record_budgets_precede_worker(monkeypatch, budget):
    from app.services import word_metafile as module
    monkeypatch.setattr(module, 'MAX_METAFILE_BYTES' if budget == 'bytes' else 'MAX_METAFILE_RECORDS', 1)
    monkeypatch.setattr(module.subprocess, 'Popen', lambda *a, **k: pytest.fail('No decoder before budget guard'))
    with pytest.raises(PayloadTooLargeError, match='超过上限'):
        module.MetafileRenderer().render(wmf_line())


def test_document_total_pixels_and_deadline_apply_across_previews(monkeypatch):
    from app.services import word_metafile as module
    calls = []
    monkeypatch.setattr(module, '_run_worker', lambda *args: calls.append(args) or b'png')
    monkeypatch.setattr(module.sys, 'platform', 'win32')
    monkeypatch.setattr(module.Image.core, 'drawwmf', None, raising=False)
    monkeypatch.setattr(settings, 'IMAGE_MAX_TOTAL_PIXELS', 15000)
    renderer = module.MetafileRenderer()
    assert renderer.render(wmf_line()) == b'png'
    with pytest.raises(PayloadTooLargeError, match='累计像素'):
        renderer.render(wmf_line())
    assert len(calls) == 1
    monkeypatch.setattr(settings, 'IMAGE_MAX_TOTAL_PIXELS', 100000)
    renderer.deadline = 0
    with pytest.raises(BadRequestError, match='总时间'):
        renderer.render(wmf_line())
    assert len(calls) == 1


def test_unavailable_platform_and_busy_renderer_are_explicit(monkeypatch):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    with pytest.raises(BadRequestError, match='平台'):
        module.MetafileRenderer().render(wmf_line())
    monkeypatch.setattr(module.sys, 'platform', 'win32')
    monkeypatch.setattr(module.Image.core, 'drawwmf', None, raising=False)
    class Busy:
        def acquire(self, **kwargs):
            return False
        def release(self):
            pytest.fail('No slot was acquired')
    monkeypatch.setattr(module, '_SLOT', Busy())
    with pytest.raises(BadRequestError, match='忙'):
        module.MetafileRenderer().render(wmf_line())


@native
@pytest.mark.parametrize('failure', ['timeout', 'memory', 'attach', 'job_create'])
def test_guarded_worker_failure_exits_and_cleans_temp_directory(tmp_path, monkeypatch, failure):
    from app.services import word_metafile as module
    from app.services.export_tasks import runtime_windows
    helper = tmp_path / 'worker-probe.py'
    output = BytesIO()
    Image.new('RGB', (1, 1), 'blue').save(output, format='PNG')
    helper.write_text("import sys,time\nif sys.stdin.buffer.read(1)==b'G':\n"
                      + (" x=bytearray(200*1024**2)\n from pathlib import Path\n"
                         f" Path(sys.argv[2]).write_bytes(bytes.fromhex('{output.getvalue().hex()}'))\n"
                         if failure == 'memory' else " time.sleep(30)\n"))
    monkeypatch.setattr(module, '_WORKER', helper)
    monkeypatch.setattr(module, 'WORKER_TIMEOUT', 0.2 if failure == 'timeout' else 3)
    monkeypatch.setattr(module, 'WORKER_MEMORY_BYTES', 64 * 1024**2)
    processes, directories = [], []
    popen, temporary = module.subprocess.Popen, module.tempfile.TemporaryDirectory
    def tracked_process(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process
    def tracked_directory(*args, **kwargs):
        directory = temporary(*args, **kwargs, dir=tmp_path)
        directories.append(Path(directory.name))
        return directory
    monkeypatch.setattr(module.subprocess, 'Popen', tracked_process)
    monkeypatch.setattr(module.tempfile, 'TemporaryDirectory', tracked_directory)
    def denied(*args, **kwargs):
        raise OSError('Guard unavailable')
    if failure == 'attach':
        monkeypatch.setattr(runtime_windows.WindowsJob, 'attach', denied)
    if failure == 'job_create':
        monkeypatch.setattr(runtime_windows, 'WindowsJob', denied)
    started = time.monotonic()
    with pytest.raises(BadRequestError, match='WMF/EMF'):
        module.MetafileRenderer().render(wmf_line())
    if failure == 'timeout':
        assert time.monotonic() - started < 5
    assert all(process.returncode is not None for process in processes)
    assert all(not directory.exists() for directory in directories)
    assert module._SLOT.acquire(blocking=False)
    module._SLOT.release()
