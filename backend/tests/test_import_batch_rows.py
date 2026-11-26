"""逐行跳过与独立题号计数（P3 Task 4）。

行级判据只有 `preview_defects.question_defects` + `has_known_answer` + `uncertain`
一处来源；批次不得自己再写一份"看起来能入库"的判断。独立计数器只观测、不参与判据。
"""
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa

from app.models.import_batch import ImportBatchItem
from app.models.question import Question
from app.services.import_batch import preview_rows, service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

MIXED = '培优专题/专题2.1 整式（人教版）（解析版）.docx'
ANALYSIS = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def mixed_env(batch_env):
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {MIXED: docx_bytes('x')})
    questions = [
        {"type": 1, "difficulty": 3, "content_full": "正常单选？",
         "options": ["A. 1", "B. 2"], "answer": "A", "explanation": None},
        {"type": 1, "difficulty": 3, "content_full": "选项是图片？",
         "options": None, "answer": "B", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "没有答案的简答。",
         "options": None, "answer": "", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "答案不确定的简答。",
         "options": None, "answer": "见解析", "explanation": None, "uncertain": True},
    ]
    calls = stub_extraction(monkeypatch, {MIXED: questions})
    return maker, corpus, calls, questions


@pytest_asyncio.fixture
async def env_batch(batch_env):
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (ANALYSIS, PAPER)})
    calls = stub_extraction(monkeypatch, {name: two_choice_questions() for name in (ANALYSIS, PAPER)})
    return maker, corpus, calls


async def _run(maker, corpus, request_id='m' * 32, rel_path=MIXED):
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id=request_id)
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    async with maker() as db:
        row = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.rel_path == rel_path))).scalar_one()
        imported = (await db.execute(sa.select(sa.func.count()).select_from(Question))).scalar()
    return batch, row, summary, imported


def test_row_decisions_use_the_single_shared_judge():
    decisions = preview_rows.row_decisions([
        {"type": 1, "options": ["A. 1", "B. 2"], "answer": "A"},
        {"type": 1, "options": None, "answer": "B"},
        {"type": 5, "options": None, "answer": ""},
        {"type": 5, "options": None, "answer": "见解析", "uncertain": True},
    ])
    assert [(d.index, d.importable, d.code) for d in decisions] == [
        (1, True, 'ok'), (2, False, 'choice_options_missing'),
        (3, False, 'answer_unknown'), (4, False, 'uncertain')]


def test_marker_counter_is_independent_of_the_splitter():
    """独立字面计数：解析区里的 ①②③ 不算题号，母题的 1./2./第3题 才算。"""
    text = ('1. 求 x。\n【详解】解：①先整理。\n②再计算。\n'
            '2、求 y。\n第3题 求 z。\n【题目4】求 w。\n(1) 这是子问不是题号。\n')
    assert preview_rows.numbering_markers(text) == 4


def test_marker_counter_ignores_inline_citations():
    assert preview_rows.numbering_markers('已知 3.14 与 1,5 元，求甲。①条件甲。') == 0


async def test_blocked_rows_are_skipped_and_rest_are_imported(mixed_env):
    maker, corpus, _calls, _q = mixed_env
    batch, row, summary, imported = await _run(maker, corpus)
    assert row.status == 'imported'
    assert row.preview_questions == 4
    assert row.imported_questions == 1, '只有第 1 行满足全部机器门禁'
    assert row.skipped_questions == 3
    assert row.blocked_rows == 1
    assert row.unknown_answer_rows == 1
    assert imported == 1
    assert summary.questions_imported == 1 and summary.questions_skipped == 3


async def test_skip_counts_match_summary(mixed_env):
    maker, corpus, _calls, _q = mixed_env
    batch, row, summary, _imported = await _run(maker, corpus)
    assert summary.questions_expected == row.preview_questions
    assert summary.questions_imported + summary.questions_skipped == row.preview_questions


async def test_file_with_no_importable_rows_is_skipped_with_reason(mixed_env):
    maker, corpus, _calls, _q = mixed_env
    import app.services.smart_doc_parser as parser_module
    import app.services.smart_parse_service as parse_module
    from tests.import_batch_support import canned_preview

    bad = [
        {"type": 1, "difficulty": 3, "content_full": "选项是图片？",
         "options": None, "answer": "B", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "没有答案。",
         "options": None, "answer": "", "explanation": None},
    ]

    def parse(path, filename=''):
        return canned_preview(filename)

    async def parse_text(text):
        return {'total_count': len(bad), 'questions': bad, 'mode': 'rule',
                'extraction': {'numbering_markers': 2}}

    parser_module.smart_doc_parser.parse = parse
    parse_module.smart_parse_service.parse = parse_text

    _batch, row, summary, imported = await _run(maker, corpus, request_id='n' * 32)
    assert row.status == 'skipped'
    assert row.skip_code == 'no_importable_rows'
    assert row.blocked_rows == 1 and row.unknown_answer_rows == 1
    assert imported == 0 and summary.succeeded == 0


async def test_missing_observation_is_not_counted_as_mismatch(mixed_env):
    """抽取层没给出字面题号观测时记 0，且不得被当成不一致。"""
    maker, corpus, _calls, _q = mixed_env
    batch, row, summary, _imported = await _run(maker, corpus)
    assert row.numbering_markers == 0 and row.split_blocks == 4
    assert summary.marker_mismatch == 0


async def test_marker_mismatch_counts_files(env_batch):
    """字面题号数与切块数不一致的件必须单独计数，供 P4 整改定位。"""
    maker, corpus, _calls = env_batch
    import app.services.smart_doc_parser as parser_module
    import app.services.smart_parse_service as parse_module
    from tests.import_batch_support import canned_preview, two_choice_questions

    def parse(path, filename=''):
        # 预览响应的 extraction 来自抽取层（doc['extraction']），不是解析结果层
        preview = canned_preview(filename)
        preview['extraction'] = {'method': 'native_word', 'numbering_markers': 5}
        return preview

    async def parse_text(text):
        return {'total_count': 2, 'questions': two_choice_questions(), 'mode': 'rule'}

    parser_module.smart_doc_parser.parse = parse
    parse_module.smart_parse_service.parse = parse_text

    batch, _row, summary, _imported = await _run(maker, corpus, request_id='p' * 32, rel_path=ANALYSIS)
    async with maker() as db:
        rows = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id))).scalars().all()
    by_rel = {row.rel_path: row for row in rows}
    assert by_rel[ANALYSIS].numbering_markers == 5
    assert by_rel[ANALYSIS].split_blocks == 2
    assert summary.marker_mismatch == 1, '只有被实际执行且有观测的件才计入不一致' 


def test_real_extraction_reports_the_marker_counter(tmp_path):
    """真实抽取出口必须自己带上观测值，而不是靠调用方补。"""
    from docx import Document

    from app.services.smart_doc_parser import SmartDocParser
    document = Document()
    for line in ('1. 求甲。', '2、求乙。', '第3题 求丙。', '【题目4】求丁。', '①这不是题号。'):
        document.add_paragraph(line)
    path = tmp_path / 'markers.docx'
    document.save(path)
    doc = SmartDocParser().parse(path, 'markers.docx')
    assert doc['extraction']['numbering_markers'] == 4


async def _create(maker, corpus, request_id='r' * 32):
    async with maker() as db:
        return await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id=request_id)



def test_allow_unknown_only_releases_answer_unknown_rows():
    """开关只放行"答案未知"一类：缺选项与需人工核验的行照旧挡住。"""
    questions = [
        {"type": 1, "difficulty": 3, "content_full": "正常单选？",
         "options": ["A. 1", "B. 2"], "answer": "A", "explanation": None},
        {"type": 1, "difficulty": 3, "content_full": "选项是图片？",
         "options": None, "answer": "B", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "没有答案的简答。",
         "options": None, "answer": "", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "答案不确定的简答。",
         "options": None, "answer": "见解析", "explanation": None, "uncertain": True},
    ]
    default = preview_rows.row_decisions(questions)
    assert [d.importable for d in default] == [True, False, False, False]
    assert [d.code for d in default if not d.importable] == [
        'choice_options_missing', 'answer_unknown', 'uncertain']
    allowed = preview_rows.row_decisions(questions, allow_unknown=True)
    assert [d.importable for d in allowed] == [True, False, True, False]
    assert [d.code for d in allowed if not d.importable] == ['choice_options_missing', 'uncertain']


async def test_batch_with_unknown_answer_switch_imports_the_pending_question(mixed_env):
    """开关打开后，"答案未知"的题**真的进库**（答案留空的待补题），不是只在台账里改口径。"""
    maker, corpus, _calls, _questions = mixed_env
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id='u' * 32, import_unknown_answers=True)
    assert batch.import_unknown_answers is True
    summary = await worker.run_batch(batch.id, generation='g' * 32)
    async with maker() as db:
        row = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id))).scalar_one()
        assert summary.failed == 0, (row.status, row.error_code, row.error_message)
        assert row.status == 'imported', (row.skip_code, row.skip_reason, row.row_skip_codes)
        assert row.imported_questions == 2, '只该多收"答案未知"那一行'
        assert row.unknown_answer_rows == 1
        assert row.blocked_rows == 1
        questions = (await db.execute(sa.select(Question))).scalars().all()
        assert len(questions) == 2
        empty = [q for q in questions if not (q.answer or '').strip()]
        assert len(empty) == 1 and empty[0].answer_status == 'unknown'

