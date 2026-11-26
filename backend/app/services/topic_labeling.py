"""自动打标：按章节知识点给题目贴标签（知识点 + 章节）。

标签是用来"快速找题"的，所以词表必须是**受控**的：每个章节先由模型生成一份
8–12 个知识点的候选表（人工可改，见 app/services/topic_vocabulary.json），
判题时模型只能从该章候选表里**逐字**挑 1–3 个，挑不到才允许给 extra（并记录待复核）。
这样标签不会长成"解方程/一元一次方程的解法/方程求解"三份同义词。

标签命名：
  知识点:<词>   例如 知识点:相反意义的量
  章:<章节名>   例如 章:1 有理数
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

VOCAB_PATH = Path(__file__).with_name('topic_vocabulary.json')
METHOD = 'topic_label_v1'
POINT_PREFIX = '知识点:'
CHAPTER_PREFIX = '章:'
MAX_POINTS = 3
MAX_EXTRA = 2
_FENCE = re.compile(chr(96) * 3 + r'(?:json)?\s*(.+?)\s*' + chr(96) * 3, re.S)


class LabelError(ValueError):
    """模型输出不符合打标契约（词不在候选表、数量不对、id 不匹配……）。"""


@dataclass(frozen=True)
class Label:
    qid: int
    points: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()

    @property
    def all_points(self) -> tuple[str, ...]:
        return self.points + self.extra


def load_vocabulary(path: Path | None = None) -> dict:
    target = path or VOCAB_PATH
    if not target.exists():
        raise LabelError(f'知识点词表不存在：{target}；先跑 label_questions.py --build-vocabulary')
    return json.loads(target.read_text(encoding='utf-8'))


def chapter_points(vocabulary: dict, chapter_id: int) -> list[str]:
    entry = (vocabulary.get('chapters') or {}).get(str(chapter_id)) or {}
    return list(entry.get('points') or [])


def tag_names(chapter_name: str, points: list[str] | tuple[str, ...]) -> list[str]:
    """题目最终要挂的标签名：每章一个章节标签 + 每个知识点一个标签。"""
    names = [CHAPTER_PREFIX + chapter_name.strip()] if chapter_name.strip() else []
    for point in points:
        cleaned = (point or '').strip()
        if cleaned:
            names.append(POINT_PREFIX + cleaned)
    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def vocabulary_prompt(chapter_name: str, grade: str, samples: list[str]) -> str:
    sample_text = '\n'.join(f'- {text[:120]}' for text in samples[:5]) or '（本章暂时没有样题）'
    return f"""你在为初中数学题库建立知识点标签词表。

章节：{grade} {chapter_name}
本章样题（节选题干）：
{sample_text}

请给出 8–12 个**知识点**，要求：
1. 每个 3–10 个汉字，是学生要掌握的具体考点（如"一元二次方程根的判别式"），不是章节名；
2. 覆盖本章主要题型，彼此不重复、不互为同义词；
3. 只输出 JSON：{{"points":["词1","词2", ...]}}，不要解释。
"""


def label_prompt(items: list[dict]) -> str:
    """items 每项：{id, chapter, grade, points(候选表), content, options, answer}"""
    blocks = []
    for item in items:
        lines = [f"### id={item['id']}（{item.get('grade','')} {item.get('chapter','')}）",
                 '候选知识点：' + '、'.join(item['points']),
                 '题干：' + (item.get('content') or '').strip()]
        options = item.get('options') or []
        if options:
            lines.append('选项：' + '；'.join(str(option) for option in options))
        answer = item.get('answer')
        if answer not in (None, '', [], {}):
            lines.append('答案：' + (json.dumps(answer, ensure_ascii=False)
                                    if not isinstance(answer, str) else answer))
        blocks.append('\n'.join(lines))
    return ('你是初中数学教研员，为每道题标注它实际考查的知识点。\n'
            '规则：\n'
            f'1. 只能从该题的「候选知识点」里**逐字**挑选 1–{MAX_POINTS} 个，不要改写、不要加前缀；\n'
            f'2. 候选表实在都不贴切时，可以在 extra 里写最多 {MAX_EXTRA} 个新词（3–10 个汉字）；\n'
            '3. 只标这道题真正要用的考点，不要标章节名、不要标题型；\n'
            '4. 只输出 JSON：{"items":[{"id":<id>,"points":["..."],"extra":[]}]}\n\n'
            '## 待标注题目\n\n' + '\n\n'.join(blocks))


def _loads(raw: str) -> dict:
    text = (raw or '').strip()
    if not text:
        raise LabelError('模型返回为空')
    fence = _FENCE.search(text)
    if fence:
        text = fence[1]
    else:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise LabelError('模型返回里找不到 JSON 对象')
        text = text[start:end + 1]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LabelError(f'模型返回不是合法 JSON：{exc.msg}') from None
    if not isinstance(payload, dict):
        raise LabelError('模型返回顶层必须是对象')
    return payload


def parse_vocabulary(raw: str) -> list[str]:
    payload = _loads(raw)
    points = payload.get('points')
    if not isinstance(points, list) or not 5 <= len(points) <= 20:
        raise LabelError('points 必须是 5–20 个词的数组')
    cleaned: list[str] = []
    seen: set[str] = set()
    for point in points:
        if not isinstance(point, str):
            raise LabelError('points 里必须是字符串')
        word = point.strip()
        if not 2 <= len(word) <= 16:
            raise LabelError(f'知识点长度不合理：{word!r}')
        if word not in seen:
            seen.add(word)
            cleaned.append(word)
    return cleaned


def parse_labels(raw: str, expected: dict[int, list[str]]) -> list[Label]:
    """expected: {qid: 候选知识点列表}；points 必须逐字来自候选表。"""
    payload = _loads(raw)
    rows = payload.get('items')
    if not isinstance(rows, list) or not rows:
        raise LabelError('模型返回缺少 items 数组')
    out: list[Label] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise LabelError('items 里的元素必须是对象')
        qid = row.get('id')
        if isinstance(qid, bool) or not isinstance(qid, int) or qid not in expected:
            raise LabelError(f'题目 id 不在本批请求里：{qid!r}')
        if qid in seen:
            raise LabelError(f'题目 {qid} 重复返回')
        seen.add(qid)
        points = row.get('points') or []
        extra = row.get('extra') or []
        if not isinstance(points, list) or not isinstance(extra, list):
            raise LabelError(f'题目 {qid} 的 points/extra 必须是数组')
        allowed = set(expected[qid])
        picked: list[str] = []
        for point in points:
            if not isinstance(point, str) or point.strip() not in allowed:
                raise LabelError(f'题目 {qid} 的知识点不在候选表里：{point!r}')
            if point.strip() not in picked:
                picked.append(point.strip())
        extras: list[str] = []
        for point in extra:
            if not isinstance(point, str) or not 2 <= len(point.strip()) <= 16:
                raise LabelError(f'题目 {qid} 的 extra 不合法：{point!r}')
            if point.strip() not in extras:
                extras.append(point.strip())
        if not picked and not extras:
            raise LabelError(f'题目 {qid} 没有标出任何知识点')
        if len(picked) + len(extras) > MAX_POINTS + MAX_EXTRA:
            raise LabelError(f'题目 {qid} 标得太多：{len(picked) + len(extras)} 个')
        out.append(Label(qid=qid, points=tuple(picked[:MAX_POINTS]),
                         extra=tuple(extras[:MAX_EXTRA])))
    missing = set(expected) - seen
    if missing:
        raise LabelError(f'模型漏标了题目：{sorted(missing)}')
    return out
