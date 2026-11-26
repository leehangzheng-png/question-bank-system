"""题目认知负荷判档法 v2.4：维度打分 → 总分 → 四档 → 五星星级。

规则来自使用方给的规范，判档只认 B/C/D/E 四个维度与 K 知识点保底：

  B 推理与步骤  0–3   条件可一步推出 … 需先证明/构造中间关系再回用
  C 方法选择    0–3   方法唯一明显 … 需要非常规策略或策略组合且要判断切换时机
  D 信息转化    0–1   条件可直接使用 … 需从图表/情境提取或把情境转成模型
  E 易错风险    0–1   无关键陷阱 … 存在多条件限制/隐含前提/易漏情形

  总分 T = B + C + D + E（0–8）。v2.5 校准（用户要求"整体向下偏移、中档题较多"）：
    T 0–2 → 基础；3–5 → 提升；6–7 → 综合；8 → 拔高
  与 v2.4 相比，提升多覆盖了 T5、综合多覆盖了 T7，只留 T8 判拔高；
  K 保底规则不变（只升不降）——校准的是区间，不是判据。

  K 保底（只升不降）：涉及 ≥2 个知识点且需关联 → 不低于提升；
                      ≥3 个知识点或跨模块建模 → 不低于综合。

题型、来源标签、题干篇幅、图形数量、分值都不计分——它们只有在真的增加了推理、
方法或信息转化要求时才体现在对应维度里。多问不自动上浮，证明题不自动上浮，
形式复杂但每步直给的题可以降档。

模型只负责给出 B/C/D/E 与知识点计数，**档位与星级一律由本模块算**，避免模型自定档
与「边界留痕」规则各说各话。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

METHOD = 'cognitive_load_v2.5'
LEVELS = ('基础', '提升', '综合', '拔高')
# 四档落在产品既有的 5 星刻度上（1=容易 … 5=困难）。展示只用星星，档位留在索引里。
LEVEL_STARS = {'基础': 2, '提升': 3, '综合': 4, '拔高': 5}
LEVEL_ORDER = {level: index for index, level in enumerate(LEVELS)}
# 判档依据必须留痕的总分端点（v2.5 的区间端点：2|3、5|6、7|8）
BOUNDARY_TOTALS = frozenset({2, 3, 5, 6, 7})
_FENCE = re.compile(chr(96) * 3 + r'(?:json)?\s*(.+?)\s*' + chr(96) * 3, re.S)


class RubricError(ValueError):
    """模型输出不符合判档契约（缺 id、越界、重复、不是 JSON……）。"""


@dataclass(frozen=True)
class Assessment:
    qid: int
    b: int
    c: int
    d: int
    e: int
    knowledge_points: int
    cross_module: bool = False
    basis: str | None = None
    skip_reason: str | None = None


@dataclass(frozen=True)
class Decision:
    qid: int
    total: int
    preliminary: str
    level: str
    k_floor: str
    stars: int
    basis_required: bool
    basis: str | None


def level_for_total(total: int) -> str:
    if 0 <= total <= 2:
        return '基础'
    if total <= 5:
        return '提升'
    if total <= 7:
        return '综合'
    if total <= 8:
        return '拔高'
    raise RubricError(f'总分超出 0–8：{total}')


def apply_k_floor(level: str, knowledge_points: int, cross_module: bool) -> str:
    """K 保底只升不降：K1 → 不低于提升；K2/跨模块 → 不低于综合。"""
    floor = '基础'
    if knowledge_points >= 3 or cross_module:
        floor = '综合'
    elif knowledge_points >= 2:
        floor = '提升'
    return level if LEVEL_ORDER[level] >= LEVEL_ORDER[floor] else floor


def stars_for_level(level: str) -> int:
    try:
        return LEVEL_STARS[level]
    except KeyError:
        raise RubricError(f'未知档位：{level!r}') from None


def needs_basis(total: int, floor_applied: bool, level: str) -> bool:
    """端点、保底、拔高都必须写判档依据（规范里的「边界确定性定档与留痕」）。"""
    return total in BOUNDARY_TOTALS or floor_applied or level == '拔高'


def decide(assessment: Assessment) -> Decision:
    total = assessment.b + assessment.c + assessment.d + assessment.e
    preliminary = level_for_total(total)
    level = apply_k_floor(preliminary, assessment.knowledge_points, assessment.cross_module)
    if assessment.knowledge_points >= 3 or assessment.cross_module:
        k_floor = 'K2'
    elif assessment.knowledge_points >= 2:
        k_floor = 'K1'
    else:
        k_floor = ''
    floor_applied = level != preliminary
    return Decision(
        qid=assessment.qid, total=total, preliminary=preliminary, level=level,
        k_floor=k_floor, stars=stars_for_level(level),
        basis_required=needs_basis(total, floor_applied, level),
        basis=(assessment.basis or '').strip() or None,
    )


_RUBRIC = """你是资深数学教研员，按《题目认知负荷判档法 v2.4》给每道题打维度分。

只按学生完成这道题所需的**认知负荷**判档；题型、来源标签、题干长短、图形数量、分值都不计分，
它们只有在真的增加了推理、方法或信息转化要求时才体现在对应维度里。

## 维度（只打分，不要自己定档）
B 推理与步骤（0–3）
  0 条件可一步推出，思路唯一
  1 需 3–4 步衔接，中间结果需自行整理
  2 需多分支（分类/逆向/证明关键关系）之一，或有 ≥5 步且带中转结论
  3 多分支嵌套，或需先证明/构造中间关系再回用
C 方法选择（0–3）
  0 方法由题目直接给出或唯一明显
  1 需在 2–3 个常见方法中判断、选择
  2 需构造、设元、转化、分类等非直接策略之一
  3 需非常规策略，或多种策略组合且需判断切换时机
D 信息转化（0–1）
  0 条件可直接使用
  1 需从图表/文字情境提取关键条件，或将图形/表格/实际情境转化为数学关系/模型
E 易错风险（0–1）
  0 无关键陷阱
  1 存在多条件限制、隐含前提或易漏情形，且错误会改变解题路径

## 知识点（只数个数，供保底规则使用）
knowledge_points：本题实际需要调用几个不同知识点（整数，按解题需要计数，不要按章节标题凑数）
cross_module：是否需要跨模块建模（代数↔几何↔统计 等），true/false

## 判档规则（判档由程序按 B+C+D+E 与保底算出，你不需要输出档位）
T = B+C+D+E；0–2 基础，3–5 提升，6–7 综合，8 拔高。
K 保底只升不降：
  K1 涉及 2 个及以上知识点且需建立关联 → 最终难度不低于「提升」；
  K2 涉及 3 个及以上知识点，或需跨模块建模 → 最终难度不低于「综合」。
多问不自动上浮；证明题不自动上浮；形式复杂但每步直给的题允许低分。

## 输出格式（严格 JSON，不要多余文字）
{"items":[{"id":<题目id>,"b":<0-3>,"c":<0-3>,"d":<0-1>,"e":<0-1>,
           "knowledge_points":<整数>,"cross_module":<true/false>,
           "basis":"<一句话：为什么是这个分数/档位；端点、保底、拔高必须写>"}]}
五个维度与 knowledge_points **每个都必须给出整数**：没有风险/不需要转化就写 0，不要省略、
不要写 null；只有整道题无法判档时才用 skip 跳过。
若某题题干/选项/子问/公式/图形明显残缺、无法判档，输出 {"id":<id>,"skip":"<原因>"}。
"""


def _render_block(item: dict) -> str:
    lines = [f"### id={item['id']}（题型 {item.get('type')}）"]
    content = (item.get('content') or '').strip()
    lines.append('题干：' + content)
    options = item.get('options') or []
    if options:
        lines.append('选项：' + '；'.join(str(option) for option in options))
    answer = item.get('answer')
    if answer not in (None, '', [], {}):
        lines.append('答案：' + (json.dumps(answer, ensure_ascii=False)
                                if not isinstance(answer, str) else answer))
    explanation = (item.get('explanation') or '').strip()
    if explanation:
        lines.append('解析：' + explanation[:600])
    return '\n'.join(lines)


def build_prompt(items: list[dict]) -> str:
    blocks = '\n\n'.join(_render_block(item) for item in items)
    return _RUBRIC + '\n## 待判题目\n\n' + blocks


def _loads(raw: str) -> dict:
    text = (raw or '').strip()
    if not text:
        raise RubricError('模型返回为空')
    fence = _FENCE.search(text)
    if fence:
        text = fence[1]
    else:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise RubricError('模型返回里找不到 JSON 对象')
        text = text[start:end + 1]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RubricError(f'模型返回不是合法 JSON：{exc.msg}') from None
    if not isinstance(payload, dict):
        raise RubricError('模型返回顶层必须是对象')
    return payload


def _int(value, low: int, high: int, field: str, qid) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RubricError(f'题目 {qid} 的 {field} 必须是整数，收到 {value!r}')
    if not low <= value <= high:
        raise RubricError(f'题目 {qid} 的 {field} 超出 {low}–{high}：{value}')
    return value


def parse_items(raw: str, expected_ids: set[int]) -> list[Assessment]:
    """解析模型输出；任何越界/缺项/重复/不在本批的 id 都直接报错，不猜。"""
    payload = _loads(raw)
    rows = payload.get('items')
    if not isinstance(rows, list) or not rows:
        raise RubricError('模型返回缺少 items 数组')
    seen: set[int] = set()
    out: list[Assessment] = []
    for row in rows:
        if not isinstance(row, dict):
            raise RubricError('items 里的元素必须是对象')
        qid = row.get('id')
        if isinstance(qid, bool) or not isinstance(qid, int):
            raise RubricError(f'题目 id 非法：{qid!r}')
        if qid not in expected_ids:
            raise RubricError(f'题目 {qid} 不在本批请求里')
        if qid in seen:
            raise RubricError(f'题目 {qid} 重复返回')
        seen.add(qid)
        skip = (row.get('skip') or '').strip() if isinstance(row.get('skip'), str) else ''
        if skip:
            out.append(Assessment(qid=qid, b=0, c=0, d=0, e=0, knowledge_points=0,
                                  skip_reason=skip[:200]))
            continue
        knowledge_points = row.get('knowledge_points')
        if isinstance(knowledge_points, bool) or not isinstance(knowledge_points, int) \
                or knowledge_points < 0:
            raise RubricError(f'题目 {qid} 的 knowledge_points 非法：{knowledge_points!r}')
        cross = row.get('cross_module', False)
        if not isinstance(cross, bool):
            raise RubricError(f'题目 {qid} 的 cross_module 必须是布尔值')
        basis = row.get('basis')
        if basis is not None and not isinstance(basis, str):
            raise RubricError(f'题目 {qid} 的 basis 必须是字符串')
        out.append(Assessment(
            qid=qid,
            b=_int(row.get('b'), 0, 3, 'b', qid),
            c=_int(row.get('c'), 0, 3, 'c', qid),
            d=_int(row.get('d'), 0, 1, 'd', qid),
            e=_int(row.get('e'), 0, 1, 'e', qid),
            knowledge_points=knowledge_points, cross_module=cross,
            basis=(basis or '').strip() or None,
        ))
    missing = expected_ids - seen
    if missing:
        raise RubricError(f'模型漏判了题目：{sorted(missing)}')
    return out
