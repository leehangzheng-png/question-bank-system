"""Task 7（已批）：文档导入图片配额 512 与校验上限 600 的落地铁证。

用户 2026-11-11 决定：批 SMART_DOC_MAX_IMAGES 到 **512**（不是 400），le 留 **600**；
**不批** SMART_DOC_SESSION_MAX_MB（保持 128）。三条决定都要有测试钉住，否则下一轮
就会有人顺手改回去或改过头。

数字依据见 工作日志/2026-11-11-P3批量导入外壳/会话回收/Task7量测结论.md：
569 份全量实测图片数最高 420 张、单会话暂存最大 3.4 MiB（128 MiB 的 2.6%）。
"""
import io
import re
import struct
import zlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.corpus_preflight import PreflightLimits
from app.services.smart_doc_parser import SmartDocParser
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

BACKEND = Path(__file__).resolve().parents[1]
MEASURED_MAX_IMAGES = 420          # 全量实测最高的一份，配额必须高于它


def _png_bytes(rgb=(10, 10, 20)) -> bytes:
    raw = b'\x00' + bytes(rgb)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (struct.pack('>I', len(data)) + body
                + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def many_image_docx(tmp_path: Path, count: int) -> Path:
    from docx import Document
    from docx.shared import Inches

    doc = Document()
    for index in range(count):
        paragraph = doc.add_paragraph()
        paragraph.add_run().add_picture(io.BytesIO(_png_bytes((index % 255, 10, 20))),
                                        width=Inches(0.2))
    file_path = tmp_path / ('many-' + str(count) + '.docx')
    doc.save(str(file_path))
    return file_path


def test_approved_default_and_ceiling():
    assert settings.SMART_DOC_MAX_IMAGES == 512
    ceiling = next(rule for rule in Settings.model_fields['SMART_DOC_MAX_IMAGES'].metadata
                   if getattr(rule, 'le', None) is not None)
    assert ceiling.le == 600, 'le 必须留头部空间：默认值等于上限会让下次量测先改代码'
    assert settings.SMART_DOC_MAX_IMAGES > MEASURED_MAX_IMAGES


def test_session_mb_was_deliberately_not_raised():
    """Task 7 的第二条决定是**不批**这条：实测单会话暂存最大 3.4 MiB，离 128 MiB
    还有两个数量级。把它顺手抬到 512 只会削掉一道真实护栏。"""
    assert settings.SMART_DOC_SESSION_MAX_MB == 128


def test_startup_rejects_value_above_ceiling_and_accepts_the_edge():
    base = {'SECRET_KEY': 'x' * 48}
    with pytest.raises(ValidationError):
        Settings(**base, SMART_DOC_MAX_IMAGES=601)
    assert Settings(**base, SMART_DOC_MAX_IMAGES=600).SMART_DOC_MAX_IMAGES == 600
    with pytest.raises(ValidationError):
        Settings(**base, SMART_DOC_MAX_IMAGES=0)


def test_env_example_matches_approved_default():
    text = (BACKEND / '.env.example').read_text(encoding='utf-8')
    values = dict(re.findall(r'^([A-Z0-9_]+)=(.*)$', text, re.MULTILINE))
    assert int(values['SMART_DOC_MAX_IMAGES']) == settings.SMART_DOC_MAX_IMAGES


def test_env_example_stays_pure_ascii():
    """.env.example 含非 ASCII 字节会让后端在 import 阶段按系统 ANSI 代码页
    （简体中文 Windows 即 GBK）二次解析时抛 UnicodeDecodeError。这条此前只有
    工作日志里的一次性子进程证明过，仓库内没有测试，所以补上（计划 Task 7 第 5 项）。"""
    raw = (BACKEND / '.env.example').read_bytes()
    offenders = [index for index, byte in enumerate(raw) if byte > 0x7F]
    assert not offenders, '第 ' + str(offenders[:5]) + ' 字节不是 ASCII'


def test_preflight_limits_follow_settings_not_literals():
    limits = PreflightLimits.from_settings(settings)
    assert limits.max_images == settings.SMART_DOC_MAX_IMAGES == 512
    assert limits.max_images_ceiling == 600


def test_parser_honours_raised_limit(tmp_path, monkeypatch):
    """120 张图在旧上限 100 下整份被拒，在新默认 512 下必须完整通过——
    走产品自己的解析与暂存路径，而不是只改一个常量然后断言常量。"""
    file_path = many_image_docx(tmp_path, 120)
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))

    with pytest.raises(BadRequestError, match='图片数量超过上限'):
        SmartDocParser(max_images=100).parse(file_path)

    doc = SmartDocParser().parse(file_path)
    assert doc['image_count'] == 120


def test_quota_rejections_have_their_own_codes():
    from app.services.import_batch.worker import classify_failure

    assert classify_failure('图片帧数超过上限 100', payload=True) == 'frame_quota'
    assert classify_failure('图片单帧像素超过上限 8000000', payload=True) == 'pixel_quota'
    assert classify_failure('扫描PDF超过本地OCR页数上限 20，请拆分导入', payload=True) == 'page_quota'
    assert classify_failure('文件大小超过限制 (30 MB)', payload=True) == 'upload_quota'
    assert classify_failure('Office 压缩包条目数量超过限制', payload=True) == 'archive_quota'
    # 含「预算」的既有判据不能被新规则吃掉
    assert classify_failure('PDF解析结果超过输出预算，请拆分文档', payload=True) == 'budget'
    # 匹配不上具体判据的配额异常也必须留在配额族里，绝不回落到 internal
    assert classify_failure('某种从未见过的配额拒绝', payload=True) == 'payload_quota'
    assert classify_failure('文档图片数量超过上限 512；请分批导入') == 'budget'
    assert classify_failure('智能文档图片暂存会话数已达上限，请清理已失效草稿后重试') == 'staging_quota'


async def test_payload_rejection_is_skipped_with_a_code_not_internal_failed(batch_env):
    """配额类拒绝记 skipped + 具体原因码，批次继续并以 completed 收尾。

    这条同时钉住两件事：Task 7 放开图片配额后，那份 GIF 帧数超限的原件不再变成
    failed/internal（那会让整批看起来像程序出错）；以及 PayloadTooLargeError 不再
    被 _run_one 的兜底 except 当成内部错误吞掉。
    """
    import sqlalchemy as sa

    from app.models.import_batch import ImportBatch, ImportBatchItem
    from app.services.import_batch import service, worker

    maker, corpus, monkeypatch = batch_env
    name = '课堂练习/配额件.docx'
    write_corpus(corpus, {name: docx_bytes(name)})
    stub_extraction(monkeypatch, {name: two_choice_questions()})

    from app.services import smart_doc_parser as parser_module
    original = parser_module.smart_doc_parser.parse

    def refusing(path, filename=''):
        raise PayloadTooLargeError('图片帧数超过上限 100')

    monkeypatch.setattr(parser_module.smart_doc_parser, 'parse', refusing)
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global',
            duplicate_policy='skip', subject_id=1, tag_ids=[], request_id='t7q' + '0' * 29)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    monkeypatch.setattr(parser_module.smart_doc_parser, 'parse', original)

    async with maker() as db:
        row = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id))).scalar_one()
        final = await db.get(ImportBatch, batch.id)

    assert row.status == 'skipped', (row.status, row.error_code, row.error_message)
    assert row.skip_code == 'frame_quota', row.skip_code
    assert row.error_code == 'frame_quota'
    assert 'internal' not in (row.skip_code, row.error_code)
    assert summary.failed == 0 and summary.skipped == 1
    assert final.status == 'completed', final.status
