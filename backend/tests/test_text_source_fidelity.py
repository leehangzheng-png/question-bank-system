"""Legal model output must not silently change source text or question order."""
import json
import pytest

from app.services.smart_parse_service import SmartParseService
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_parse_service import _heuristic_parse


def ai_parser(monkeypatch, items):
    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: 'local-test-only'))
    async def reply(_text):
        return json.dumps(items, ensure_ascii=False)
    monkeypatch.setattr(parser, '_call_llm', reply)
    return parser


@pytest.mark.parametrize('damage', ['shortened', 'rewritten', 'moved'])
async def test_legal_model_output_cannot_change_long_source_body(monkeypatch, damage):
    body = ('阅读材料中的条件必须全部保留，不能省略任意一句。' * 450)[:10000]
    item = {'type': 5, 'content': body, 'answer': '已知', 'explanation': ''}
    if damage == 'shortened': item['content'] = body[:200]
    if damage == 'rewritten': item['content'] = body.replace('不能', '可以', 1)
    if damage == 'moved': item.update(content='阅读材料中的条件', explanation=body)
    result = await ai_parser(monkeypatch, [item]).parse(f'1. {body}\n【答案】已知')
    assert result['questions'][0]['content_full'] == body
    assert result['mode'] == 'heuristic'
    assert '保真' in result['warning'] or '完整性' in result['warning']


@pytest.mark.parametrize('damage', ['reordered', 'duplicated', 'added'])
async def test_same_count_or_extra_model_questions_do_not_override_source_order(monkeypatch, damage):
    items = [{'type': 5, 'content': '第一题必须保留的条件', 'answer': '甲'},
             {'type': 5, 'content': '第二题必须保留的条件', 'answer': '乙'}]
    if damage == 'reordered': items.reverse()
    if damage == 'duplicated': items[1] = dict(items[0])
    if damage == 'added': items.append({'type': 5, 'content': '凭空新增的第三题', 'answer': '丙'})
    result = await ai_parser(monkeypatch, items).parse('1. 第一题必须保留的条件\n【答案】甲\n2. 第二题必须保留的条件\n【答案】乙')
    assert [q['content_full'] for q in result['questions']] == ['第一题必须保留的条件', '第二题必须保留的条件']
    assert result['mode'] == 'heuristic'


def test_native_document_rechecks_plain_text_when_upstream_returns_legal_short_result():
    body = '完整题目条件不可遗漏，题目中明确要求只能选择一个答案。'
    doc = {'text': f'1. {body}\n【答案】已知', 'image_count': 0, 'image_urls': [],
           'extraction': {'method': 'native_word'}}
    result = {'questions': [{'type': 5, 'content_full': body[:8], 'answer': '已知', 'options': None}],
              'mode': 'ai', 'warning': ''}
    preview = prepare_document_preview(doc, result)
    assert preview['questions'][0]['content_full'] == body
    assert preview['mode'] == 'heuristic'


def test_rule_fallback_keeps_multiline_option_continuations():
    body = '选择符合所有条件的描述\nA. 第一种条件\n这一行也是选项的限制\nB. 第二种条件'
    questions = _heuristic_parse(f'1. {body}\n【答案】A')
    assert '这一行也是选项的限制' in questions[0].options[0]


def test_rule_fallback_keeps_even_short_numbered_questions():
    assert [q.content for q in _heuristic_parse('1. 甲\n2. 乙')] == ['甲', '乙']


async def test_oversized_numbered_question_with_blank_paragraphs_is_rejected_before_ai(monkeypatch):
    from app.exceptions import BadRequestError
    parser = ai_parser(monkeypatch, [])
    async def unexpected(_):
        pytest.fail('A question must not be split into apparently independent questions')
    monkeypatch.setattr(parser, '_call_llm', unexpected)
    with pytest.raises(BadRequestError, match='单题|上限'):
        await parser.parse('1. ' + '甲' * 7000 + '\n\n' + '乙' * 7000)


@pytest.mark.parametrize('damage', ['shortened', 'rewritten', 'moved'])
def test_native_visual_stage_cannot_erase_plain_source_text(damage):
    from app.services.document_vision import _candidate
    body = '原生材料要求参数必须大于零，且不能忽略第二个条件。' * 150
    original = {'index': 1, 'type': 5, 'content_full': body + ' {{img:0}}',
                'options': None, 'answer': '明确答案', 'explanation': ''}
    item = {'type': 5, 'content': original['content_full'], 'answer': '', 'explanation': ''}
    if damage == 'shortened': item['content'] = body[:20] + ' {{img:0}}'
    if damage == 'rewritten': item['content'] = item['content'].replace('大于零', '小于零', 1)
    if damage == 'moved': item.update(content='只保留原图 {{img:0}}', explanation=body)
    with pytest.raises(ValueError, match='native.*text|正文'):
        _candidate(json.dumps([item], ensure_ascii=False), original, 'native_word')


@pytest.mark.parametrize('body', ['阅读提示“答案：必须完整保留”，请说明理由。', '二、选择题的定义是什么？'])
async def test_rule_baseline_cannot_force_faithful_ai_into_losing_source(monkeypatch, body):
    parser = ai_parser(monkeypatch, [{'type': 5, 'content': body, 'answer': '', 'uncertain': True}])
    result = await parser.parse('1. ' + body)
    assert len(result['questions']) == 1
    assert result['questions'][0]['content_full'] == body
    assert result['questions'][0]['answer'] == ''
    assert result['mode'] == 'ai'


def test_native_image_transcription_retains_all_original_literals():
    from app.services.text_source_fidelity import native_text_retained
    assert native_text_retained('必须保留的条件 {{img:0}}', '必须保留的条件 图中补充文字 {{img:0}}')
    assert not native_text_retained('必须保留的条件 {{img:0}}', '改写条件 {{img:0}}')
    assert not native_text_retained('甲 {{img:0}} 乙 {{img:1}}', '甲 {{img:1}} 乙 {{img:0}}')


async def test_shared_material_before_first_number_is_preserved(monkeypatch):
    body = '材料：条件甲必须成立。\n求结论？'
    parser = ai_parser(monkeypatch, [{'type': 5, 'content': body, 'answer': '甲'}])
    result = await parser.parse('材料：条件甲必须成立。\n1. 求结论？\n【答案】甲')
    assert result['questions'][0]['content_full'] == body
    assert result['mode'] == 'ai'


async def test_shared_material_stays_with_first_question_across_chunks(monkeypatch):
    body = '材料：条件甲必须成立。\n求第一题？'
    parser = ai_parser(monkeypatch, [])
    parser.CHUNK_LIMIT = 48
    seen = []
    async def reply(text):
        seen.append(text)
        return '[]'
    monkeypatch.setattr(parser, '_call_llm', reply)
    source = '材料：条件甲必须成立。\n1. 求第一题？\n【答案】甲\n2. ' + '第二题的独立条件' * 4
    result = await parser.parse(source)
    assert len(seen) == 2 and '材料：' in seen[0] and '1. ' in seen[0]
    assert [q['content_full'] for q in result['questions']] == [body, '第二题的独立条件' * 4]


@pytest.mark.parametrize('qtype,answer', [(1, 'A. 甲，因为条件已成立，不能遗漏这个判断依据。'),
                                        (2, 'A. 甲，因为不能遗漏依据、B')])
async def test_choice_answer_normalization_cannot_hide_source_reasoning(monkeypatch, qtype, answer):
    parser = ai_parser(monkeypatch, [{'type': qtype, 'content': '选择正确描述',
                                    'options': ['A. 甲', 'B. 乙'],
                                    'answer': 'A' if qtype == 1 else ['A', 'B']}])
    result = await parser.parse(f'1. 选择正确描述\nA. 甲\nB. 乙\n【答案】{answer}')
    assert result['mode'] == 'heuristic'
    assert '不能遗漏' in str(result['questions'][0]['answer'])
