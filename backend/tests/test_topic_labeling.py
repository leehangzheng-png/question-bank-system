"""自动打标：受控词表 + 严格解析，标签不能长成同义词堆。"""
import json

import pytest

from app.services import topic_labeling as tl


def test_tag_names_prefix_points_and_chapter():
    names = tl.tag_names('1 有理数', ['相反意义的量', '绝对值'])
    assert names == ['章:1 有理数', '知识点:相反意义的量', '知识点:绝对值']
    assert tl.tag_names('', ['绝对值']) == ['知识点:绝对值']
    assert tl.tag_names('1 有理数', ['绝对值', '绝对值']) == ['章:1 有理数', '知识点:绝对值']


def test_parse_vocabulary_rejects_short_or_messy_lists():
    assert tl.parse_vocabulary('{"points":["有理数的分类","数轴","相反数","绝对值","倒数"]}') == \
        ['有理数的分类', '数轴', '相反数', '绝对值', '倒数']
    with pytest.raises(tl.LabelError):
        tl.parse_vocabulary('{"points":["有理数"]}')          # 太少
    with pytest.raises(tl.LabelError):
        tl.parse_vocabulary('{"points":["a","b","c","d","e"]}')  # 太短（<2 字）


def test_parse_labels_accepts_only_verbatim_points():
    expected = {1: ['相反意义的量', '绝对值'], 2: ['绝对值']}
    raw = json.dumps({'items': [
        {'id': 1, 'points': ['相反意义的量'], 'extra': []},
        {'id': 2, 'points': ['绝对值'], 'extra': ['数轴比较']},
    ]}, ensure_ascii=False)
    labels = tl.parse_labels(raw, expected)
    assert [l.qid for l in labels] == [1, 2]
    assert labels[0].all_points == ('相反意义的量',)
    assert labels[1].all_points == ('绝对值', '数轴比较')


@pytest.mark.parametrize('row, reason', [
    ({'id': 1, 'points': ['相反意义的量', '绝对值']}, '缺 extra 字段也允许'),
])
def test_parse_labels_tolerates_missing_extra(row, reason):
    labels = tl.parse_labels(json.dumps({'items': [row]}, ensure_ascii=False),
                             {1: ['相反意义的量', '绝对值']})
    assert labels[0].extra == ()


@pytest.mark.parametrize('payload, expected', [
    ('{"items":[{"id":1,"points":["绝对值化简"]}]}', {1: ['绝对值']}),          # 改写词
    ('{"items":[{"id":1,"points":[]}]}', {1: ['绝对值']}),                    # 什么都没标
    ('{"items":[{"id":9,"points":["绝对值"]}]}', {1: ['绝对值']}),             # 不在本批
    ('{"items":[{"id":1,"points":["绝对值","绝对值","a","b","c","d"]}]}', {1: ['绝对值']}),  # 太多
    ('not json', {1: ['绝对值']}),
])
def test_parse_labels_rejects_bad_payloads(payload, expected):
    with pytest.raises(tl.LabelError):
        tl.parse_labels(payload, expected)


def test_prompt_lists_candidates_and_forbids_paraphrase():
    prompt = tl.label_prompt([{'id': 7, 'chapter': '1 有理数', 'grade': '七年级',
                               'points': ['相反意义的量', '绝对值'],
                               'content': '若向北走 3 米记作 +3，则 -2 表示什么？'}])
    assert 'id=7' in prompt and '相反意义的量' in prompt
    assert '逐字' in prompt and 'extra' in prompt
