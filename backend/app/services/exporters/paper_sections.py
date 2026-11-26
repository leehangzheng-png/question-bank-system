"""试卷大题分组：预览与 PDF/Word 导出共用同一份规则，避免「预览有大题、导出没有」。

分组是**派生**的：试卷仍只存扁平的 question_ids_order（[{qid, score}]），大题由题型决定。
这样不需要新字段与迁移，也不会出现「改了试卷结构但库里的 sections 过期」。
"""
from __future__ import annotations

SECTION_DEFS = (
    ('choice', '选择题', (1, 2)),
    ('judge', '判断题', (3,)),
    ('blank', '填空题', (4,)),
    ('essay', '解答题', (5,)),
)
CN_NUMS = ('一', '二', '三', '四', '五', '六', '七', '八')


def _fmt(value: float) -> str:
    """5.0 → 5；5.5 → 5.5。分值多为整数，导出里不该出现 5.0 分。"""
    number = float(value or 0)
    return str(int(number)) if number == int(number) else str(round(number, 2))


def group_questions(questions: list[dict]) -> list[dict]:
    """按题型分组，保持卷内相对顺序；大题编号连续（缺题型不跳号）。

    Args:
        questions: 试卷题目（含 type / score）。

    Returns:
        [{'no','name','questions','count','total','per_score'}, ...]
        per_score 为 None 表示该大题内分值不一致，标题里不写「每小题 X 分」。
    """
    groups: list[dict] = []
    for _key, name, types in SECTION_DEFS:
        rows = [q for q in questions if int(q.get('type', 1) or 1) in types]
        if not rows:
            continue
        scores = [float(q.get('score', 0) or 0) for q in rows]
        order = len(groups)
        groups.append({
            'no': CN_NUMS[order] if order < len(CN_NUMS) else str(order + 1),
            'name': name,
            'questions': rows,
            'count': len(rows),
            'total': sum(scores),
            'per_score': scores[0] if len(set(scores)) == 1 else None,
        })
    return groups


def section_heading(group: dict) -> str:
    """大题标题：二、判断题（共 4 小题，每小题 2 分，共 8 分）"""
    head = f"{group['no']}、{group['name']}（共 {group['count']} 小题"
    if group['per_score'] is not None:
        head += f"，每小题 {_fmt(group['per_score'])} 分"
    return head + f"，共 {_fmt(group['total'])} 分）"
