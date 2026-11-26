"""Word Chinese圈号变体在10之后回退，不能沿用普通圈号上限20。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env

FORMAT = 'decimalEnclosedCircleChinese'


@pytest.mark.parametrize('start,label', [(0, '0'), (1, '①'), (9, '⑨'), (10, '⑩'),
    (11, '11'), (20, '20'), (21, '21'), (999, '999')])
def test_chinese_circle_exact_label_and_literals(tmp_path, start, label):
    doc = Document()
    _definition(doc, _level(fmt=FORMAT, text='%1.（组2）'), start_override=start)
    _number(doc.add_paragraph('保留⑪和11。'))
    assert _extract(doc, tmp_path) == f'{label}.（组2） 保留⑪和11。'


@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_chinese_circle_ten_to_eleven_keeps_both_questions(tmp_path, suffix, separator):
    doc = Document()
    level = _level(fmt=FORMAT, text='%1、').replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=10)
    for body, answer in [('计算甲。', '甲'), ('计算乙。', '乙')]:
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [f'⑩、{separator}计算甲。', '答案：甲', f'11、{separator}计算乙。', '答案：乙']
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算甲。', '甲'), ('计算乙。', '乙')]


@pytest.mark.parametrize('start', [-1, 10000])
def test_chinese_circle_outside_verified_range_rejects(tmp_path, start):
    doc = Document()
    _definition(doc, _level(fmt=FORMAT), start_override=start)
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号格式 ' + FORMAT):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('start,template', [(10, '%1'), (11, '%1'), (1, '组2：%1')])
def test_chinese_circle_uncuttable_template_rejects(tmp_path, start, template):
    doc = Document()
    _definition(doc, _level(fmt=FORMAT, text=template), start_override=start)
    for body in ('题甲。', '题乙。'):
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：甲')
    with pytest.raises(BadRequestError, match='带圈.*模板'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('legal', [False, True])
@pytest.mark.parametrize('template,accepted', [('%1', False), ('%2.（组%1）', True)])
def test_chinese_circle_parent_reference_keeps_guard_with_legal(tmp_path, legal, template, accepted):
    doc = Document()
    _definition(doc, _level(fmt=FORMAT) + _level(1, text=template,
                extra='<w:isLgl/>' if legal else ''), start_override=11)
    for body in ('计算甲。', '计算乙。'):
        _number(doc.add_paragraph(body), level=1)
        doc.add_paragraph('答案：甲')
    if not accepted:
        with pytest.raises(BadRequestError, match='带圈.*模板'):
            _extract(doc, tmp_path)
    else:
        assert [q.content for q in _heuristic_parse(_extract(doc, tmp_path))] == [
            '（组11） 计算甲。', '（组11） 计算乙。']


@pytest.mark.parametrize('fmt', ['decimalEnclosedCircle', FORMAT])
@pytest.mark.parametrize('start', [-1, 10000])
@pytest.mark.parametrize('legal', [False, True])
def test_circle_parent_range_cannot_be_bypassed_by_legal(tmp_path, fmt, start, legal):
    doc = Document()
    _definition(doc, _level(fmt=fmt) + _level(1, text='%2.（组%1）',
                extra='<w:isLgl/>' if legal else ''), start_override=start)
    _number(doc.add_paragraph('子题。'), level=1)
    with pytest.raises(BadRequestError, match='编号格式 ' + fmt):
        _extract(doc, tmp_path)


def test_two_circle_formats_do_not_share_their_rendering_limit(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle'), num_id=42, start_override=20)
    _definition(doc, _level(fmt=FORMAT), num_id=43, start_override=20)
    _number(doc.add_paragraph('普通圈号'), num_id=42)
    _number(doc.add_paragraph('Chinese圈号'), num_id=43)
    assert _extract(doc, tmp_path).splitlines() == ['⑳. 普通圈号', '20. Chinese圈号']


def test_chinese_circle_linked_list_restarts_options(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt=FORMAT) + _level(1, 'upperLetter', '%2.'), start_override=10)
    _style(doc, 'ChineseCircle', 42)
    _linked(doc, style_id='ChineseCircle')
    for body in ('选择甲。', '选择乙。'):
        _number(doc.add_paragraph(body), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [q.content for q in questions] == ['选择甲。', '选择乙。']
    assert [q.options for q in questions] == [['A. 甲', 'B. 乙']] * 2


async def test_chinese_circle_persistent_import(smart_doc_env, monkeypatch):
    from io import BytesIO
    from fastapi import UploadFile
    from sqlalchemy import select
    from app.api import imports as api
    from app.api.questions import get_question
    from app.models.question import Question
    from app.services.smart_parse_service import SmartParseService
    from tests.test_smart_doc_commit_integrity import _owner
    from tests.document_review_fixtures import reviewed_doc_body

    maker, _, _ = smart_doc_env
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: ''))
    doc = Document()
    _definition(doc, _level(fmt=FORMAT, text='%1、'), start_override=10)
    expected = [('计算甲。', '甲', '保留⑪和11。'), ('计算乙。', '乙', '保留⑩和12。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='circle-chinese.docx', file=source), _owner())).data
    assert [q['content_full'] for q in preview['questions']] == [item[0] for item in expected]
    sid = preview['session_id']
    api._smart_doc_sessions.clear()
    draft = (await api.get_document_draft(sid, _owner())).data
    assert [q['content_full'] for q in draft['questions']] == [item[0] for item in expected]
    body = await reviewed_doc_body(sid, indices=[1, 2])
    first = await api.smart_doc_confirm(body, _owner())
    retry = await api.smart_doc_confirm(body, _owner())
    assert first.data.success == 2 and first.data.import_id == retry.data.import_id
    async with maker() as db:
        questions = (await db.execute(select(Question).order_by(Question.id))).scalars().all()
        details = [(await get_question(question.id, db)).data for question in questions]
        assert [(q.content, q.answer, q.explanation) for q in details] == expected
