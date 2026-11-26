"""Portable package integrity and bounded container regressions."""
import copy
import hashlib
import io
import json
import struct
import zipfile

import pytest
from PIL import Image


def sample():
    image = io.BytesIO()
    Image.new('RGB', (2, 2), 'red').save(image, format='PNG')
    data = image.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    questions = []
    for number, answer in enumerate(['A', ['A', 'B'], False, '填空', '解答'], 1):
        questions.append(dict(id=number, type=number, subject_id=2, difficulty=3,
            content=f'题目 {number} {{' + '{img:0}}', options=['甲', '乙'] if number < 3 else None,
            answer=answer, answer_status='confirmed', answer_review_original=None,
            explanation='解析 {{img:0}}', tags=['标签'], images=[digest]))
    questions.append(dict(questions[-1], id=6, answer=None, answer_status='unknown', answer_review_original='待核验原值'))
    return dict(format='question-bank-exchange', version=1,
        subjects=[dict(id=1, name='数学', parent_id=None, sort=0), dict(id=2, name='第一章', parent_id=1, sort=2)],
        questions=questions, assets=[dict(sha256=digest, size=len(data))]), {digest: data}


def archive(manifest, assets, *, extra=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
        for digest, data in assets.items():
            z.writestr(f'assets/{digest}', data)
        if extra:
            z.writestr(*extra)
    return out.getvalue()


def test_export_task_accepts_package_format():
    from app.schemas.export_task import ExportTaskInput
    from uuid import uuid4
    task = ExportTaskInput(request_id=uuid4(), format='qbank', selection={'scope': 'all'})
    assert task.format == 'qbank'


def test_package_reads_five_types_unknown_and_shared_image():
    from app.services.exchange_package import read_package
    manifest, assets = sample()
    parsed = read_package(archive(manifest, assets))
    assert parsed.manifest.model_dump() == manifest
    assert parsed.assets == assets


@pytest.mark.parametrize('corruption', ['version', 'extra-field', 'cycle', 'orphan', 'duplicate-id',
    'missing-asset', 'bad-digest', 'extra-member', 'traversal', 'duplicate-member', 'bad-slot', 'unknown-answer'])
def test_invalid_package_rejected(corruption):
    from app.services.exchange_package import read_package
    from app.exceptions import BadRequestError
    manifest, assets = sample()
    extra = None
    if corruption == 'version': manifest['version'] = 2
    elif corruption == 'extra-field': manifest['server_password'] = 'unexpected'
    elif corruption == 'cycle': manifest['subjects'][0]['parent_id'] = 2
    elif corruption == 'orphan': manifest['questions'][0]['subject_id'] = 999
    elif corruption == 'duplicate-id': manifest['questions'][1]['id'] = 1
    elif corruption == 'missing-asset': assets.clear()
    elif corruption == 'bad-digest': assets[next(iter(assets))] = b'corrupt'
    elif corruption == 'extra-member': extra = ('unlisted', 'unexpected')
    elif corruption == 'traversal': extra = ('../outside.png', 'unexpected')
    elif corruption == 'duplicate-member': extra = ('manifest.json', '{}')
    elif corruption == 'bad-slot': manifest['questions'][0]['content'] = '{{img:1}}'
    elif corruption == 'unknown-answer': manifest['questions'][-1]['answer'] = 'must remain unknown'
    with pytest.raises(BadRequestError):
        read_package(archive(manifest, assets, extra=extra))


def test_package_rejects_duplicate_json_keys():
    from app.services.exchange_package import read_package
    from app.exceptions import BadRequestError
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('manifest.json', '{"version":2,"version":1}')
    with pytest.raises(BadRequestError):
        read_package(out.getvalue())


def test_package_exporter_preserves_all_fields(tmp_path):
    from app.services.exporters.package_exporter import PackageExporter
    from app.services.exchange_package import read_package
    manifest, assets = sample()
    rows = []
    for q in manifest['questions']:
        row = copy.deepcopy(q)
        row['subject_path'] = manifest['subjects']
        row['images'] = ['q/1/picture.png']
        rows.append(row)
    path = tmp_path / 'q/1/picture.png'
    path.parent.mkdir(parents=True)
    path.write_bytes(next(iter(assets.values())))
    out = io.BytesIO()
    PackageExporter(tmp_path).export_to_file(rows, out)
    parsed = read_package(out.getvalue())
    assert parsed.manifest.model_dump() == manifest
    assert parsed.assets == assets


@pytest.mark.parametrize('kind', ['archive', 'unpacked', 'manifest', 'entries'])
def test_package_resource_budgets(kind, monkeypatch):
    from app.services import exchange_package
    from app.exceptions import PayloadTooLargeError
    manifest, assets = sample()
    payload = archive(manifest, assets)
    setting = {'archive': 'MAX_ARCHIVE_BYTES', 'unpacked': 'MAX_UNPACKED_BYTES',
        'manifest': 'MAX_MANIFEST_BYTES', 'entries': 'MAX_ENTRIES'}[kind]
    monkeypatch.setattr(exchange_package, setting, 1)
    with pytest.raises(PayloadTooLargeError):
        exchange_package.read_package(payload)


def test_package_rejects_symlink_and_nonfinite_json():
    from app.services.exchange_package import read_package
    from app.exceptions import BadRequestError
    manifest, assets = sample()
    for kind in ('symlink', 'overflow'):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            raw = json.dumps(manifest).replace('"待核验原值"', '1e9999') if kind == 'overflow' else json.dumps(manifest)
            if kind == 'overflow':
                raw = json.dumps(manifest, ensure_ascii=False).replace('"待核验原值"', '1e9999')
            z.writestr('manifest.json', raw)
            for digest, data in assets.items():
                info = zipfile.ZipInfo(f'assets/{digest}')
                if kind == 'symlink': info.external_attr = 0o120777 << 16
                z.writestr(info, data)
        with pytest.raises(BadRequestError):
            read_package(out.getvalue())


def test_forged_directory_count_is_rejected_before_zip_allocation(monkeypatch):
    from app.services import exchange_package
    from app.exceptions import PayloadTooLargeError
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for index in range(4):
            z.writestr(str(index), b'')
    payload = bytearray(out.getvalue())
    marker = payload.rfind(b'PK\x05\x06')
    struct.pack_into('<HH', payload, marker + 8, 1, 1)
    monkeypatch.setattr(exchange_package, 'MAX_ENTRIES', 3)
    def forbidden(*args, **kwargs):
        pytest.fail('ZipFile must not allocate members before the directory budget check')
    monkeypatch.setattr(exchange_package.zipfile, 'ZipFile', forbidden)
    with pytest.raises(PayloadTooLargeError):
        exchange_package.read_package(bytes(payload))


@pytest.mark.parametrize('member', ['manifest', 'asset'])
def test_nul_member_suffix_is_rejected(member):
    from app.services.exchange_package import read_package
    from app.exceptions import BadRequestError
    manifest, assets = sample()
    target = 'manifest.json' if member == 'manifest' else 'assets/' + next(iter(assets))
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('manifest.json' + ('Xsuffix' if member == 'manifest' else ''), json.dumps(manifest))
        for digest, data in assets.items():
            z.writestr('assets/' + digest + ('Xsuffix' if member == 'asset' else ''), data)
    payload = out.getvalue().replace((target + 'Xsuffix').encode(), (target + '\x00suffix').encode())
    with pytest.raises(BadRequestError):
        read_package(payload)
