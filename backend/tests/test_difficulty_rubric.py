"""认知负荷判档法 v2.4：纯判定逻辑（不碰数据库、不碰网络）。

规则出处：用户给的《题目认知负荷判档法（v2.4）》。判档只认 B/C/D/E 四个维度打分
＋ K 知识点保底；题型、来源、篇幅、图形数量、分值都不计分，模型也不允许自己定档——
最终档位一律由这里的表算出来。
"""
import pytest

from app.services.difficulty_rubric import (
    Assessment, RubricError, apply_k_floor, build_prompt, decide, level_for_total,
    needs_basis, parse_items, stars_for_level,
)

FENCE = chr(96) * 3


def test_total_maps_to_four_levels_by_the_table():
    # v2.5 校准：0–2 基础 / 3–5 提升 / 6–7 综合 / 8 拔高（用户要求整体下移、中档居多）
    expected = {0: '基础', 1: '基础', 2: '基础', 3: '提升', 4: '提升',
                5: '提升', 6: '综合', 7: '综合', 8: '拔高'}
    for total, level in expected.items():
        assert level_for_total(total) == level


def test_knowledge_floor_only_raises_never_lowers():
    assert apply_k_floor('基础', 2, False) == '提升'      # K1
    assert apply_k_floor('基础', 3, False) == '综合'      # K2
    assert apply_k_floor('基础', 1, True) == '综合'       # 跨模块建模
    assert apply_k_floor('综合', 2, False) == '综合'      # 保底不降级
    assert apply_k_floor('拔高', 3, True) == '拔高'
    assert apply_k_floor('基础', 1, False) == '基础'


def test_stars_are_the_only_visible_scale():
    # 4 档落在 5 星刻度上：基础=较易、提升=中等、综合=较难、拔高=困难
    assert [stars_for_level(x) for x in ('基础', '提升', '综合', '拔高')] == [2, 3, 4, 5]


def test_basis_is_required_on_boundaries_floors_and_top_band():
    assert needs_basis(3, False, '提升') is True      # 提升下端点（2|3）
    assert needs_basis(5, False, '提升') is True      # 提升上端点（5|6）
    assert needs_basis(4, False, '提升') is False     # 区间内部，不必留痕
    assert needs_basis(1, False, '基础') is False
    assert needs_basis(0, True, '提升') is True       # 触发保底
    assert needs_basis(8, False, '拔高') is True      # 拔高必须留痕


def test_decide_computes_total_level_and_stars_from_scores():
    d = decide(Assessment(qid=7, b=3, c=2, d=1, e=0, knowledge_points=2, cross_module=False))
    assert (d.total, d.level, d.k_floor, d.stars) == (6, '综合', 'K1', 4)
    d2 = decide(Assessment(qid=8, b=0, c=1, d=0, e=0, knowledge_points=3, cross_module=False))
    assert (d2.total, d2.level, d2.k_floor, d2.stars) == (1, '综合', 'K2', 4)


def test_parse_items_accepts_a_fenced_json_payload():
    raw = (FENCE + 'json\n{"items":[{"id":11,"b":2,"c":1,"d":1,"e":0,"knowledge_points":2,'
           '"cross_module":false,"basis":"两步推理"}]}\n' + FENCE)
    items = parse_items(raw, {11})
    assert [i.qid for i in items] == [11]
    assert (items[0].b, items[0].c, items[0].d, items[0].e) == (2, 1, 1, 0)


@pytest.mark.parametrize('payload, reason', [
    ('{"items":[{"id":11,"b":4,"c":1,"d":0,"e":0,"knowledge_points":1}]}', 'B 超范围'),
    ('{"items":[{"id":11,"b":1,"c":1,"d":2,"e":0,"knowledge_points":1}]}', 'D 超范围'),
    ('{"items":[{"id":11,"b":1,"c":1,"d":0,"e":1}]}', '缺知识点'),
    ('{"items":[{"id":99,"b":1,"c":1,"d":0,"e":0,"knowledge_points":1}]}', '不在本批'),
    ('{"items":[{"id":11,"b":1,"c":1,"d":0,"e":0,"knowledge_points":1},'
     '{"id":11,"b":1,"c":1,"d":0,"e":0,"knowledge_points":1}]}', '重复 id'),
    ('not json', '整体不是 JSON'),
])
def test_parse_items_rejects_bad_payloads(payload, reason):
    with pytest.raises(RubricError):
        parse_items(payload, {11})


def test_prompt_carries_the_rubric_and_the_question_blocks():
    prompt = build_prompt([
        {'id': 11, 'type': 1, 'content': '计算 $1+1$', 'options': ['A. 1', 'B. 2'],
         'answer': 'B', 'explanation': None},
    ])
    for needle in ('推理', '方法选择', '信息转化', '易错', 'K1', 'K2', '基础', '提升', '综合', '拔高'):
        assert needle in prompt
    assert 'id=11' in prompt and '$1+1$' in prompt
    assert '题型' in prompt
