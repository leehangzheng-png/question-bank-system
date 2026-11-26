"""AI 智能解析 + 规则降级 — 将自由文本解析为结构化题目。

支持:
- OpenAI 兼容 API (DeepSeek / Qwen / Moonshot / 等)
- Anthropic API
- 纯规则解析（无需 API Key，处理常见格式）

优先用 AI，API Key 为空时自动降级为规则解析。
"""

from __future__ import annotations

import json
import re
from typing import Any


from loguru import logger

from app.config import settings
from app.exceptions import BadRequestError
from app.services.answer_format import has_known_answer, to_bool, normalize_answer_for_write
from app.services.llm_client import llm_client
from app.services.parsers.base_parser import ParsedQuestion
from app.services.question_blocks import START, SOURCE_START, HEADING, question_blocks, expected_questions, split_for_chunks
from app.services.solution_sections import split_solution_sections, split_inline_choice_answer
from app.services.text_source_fidelity import faithful_questions

# ------------------------------------------------------------
# System Prompt
# ------------------------------------------------------------

SYSTEM_PROMPT = r"""你是一个精确的题库解析器。把用户文本中每道题解析为 JSON 数组：

```json
[{
  "type": 1,
  "difficulty": 3,
  "content": "完整题目文字（保留 [附图N] 标记）",
  "options": ["A. xxx", "B. xxx"],
  "answer": "A",
  "explanation": "解析（如有）",
  "uncertain": false
}]
```

规则：
- 按原文题目顺序逐题返回，不增加或合并题目；完整复制题干、每个选项和原卷解析，禁止缩写、改写、翻译或跨字段移动文字
- type: 1=单选 2=多选 3=判断 4=填空 5=简答
- difficulty: 1-5，根据题目实际难度判断（默认3）
- answer: 单选→选项字母如"A"；多选→字母数组如["A","C"]；判断→true/false；填空/简答→文字
- options: 选项文本以"A. xxx"开头，包含完整文字
- content、options、answer、explanation: 必须在原字段中保留 [附图0]、[附图1] 等标记，不要删除或移动；填空和简答的明确答案配图保留在answer，不推测图中答案
- explanation: 如果原卷有解析则提取，没有则为空字符串
- uncertain: 如果答案无法从文本中明确确定，设为true；确定则false
- 答案必须严格从原文中提取，不要推测。如果原文没有明确标注答案，设置uncertain=true
- 数学符号用 KaTeX 语法：$x^2$ 平方、$\sqrt{x}$ 根号、$\frac{a}{b}$ 分数、$\angle$ 角、$\triangle$ 三角形、$\perp$ 垂直、$\parallel$ 平行、$\sim$ 相似、$\cong$ 全等、$\pi$ 圆周率、$30^\circ$ 度数、$\pm$ 正负、$\leq$ $\geq$ 不等号、$\triangle ABC \sim \triangle DEF$ 相似三角形

## 图片选项处理规则（重要）

当选项中包含 [附图N] 标记时：
1. 选项文本必须保留 [附图N] 标记，不要删除或替换
2. 如果选项主要是图片（如 "A. [附图0]"），而原文没有标注答案文字，必须设置 uncertain=true
3. 如果选项是"文字 + [附图N]"混合（如 "A. 直角三角形 [附图0]"），且原文有明确答案标注，则正常提取答案
4. 选项中有图片不影响题型判断——仍按"有选项=选择题"规则判断

### 图片选项示例

示例1 — 纯图片选项（答案不确定）：
输入：1. 下列图形中哪个是等边三角形？[附图0]  A. [附图1]  B. [附图2]  C. [附图3]  D. [附图4]
输出：{"type":1, "difficulty":3, "content":"下列图形中哪个是等边三角形？[附图0]", "options":["A. [附图1]","B. [附图2]","C. [附图3]","D. [附图4]"], "answer":"", "explanation":"", "uncertain":true}

示例2 — 混合选项（文字答案可确定）：
输入：1. 如图[附图0]，已知∠A=30°，则∠B的度数为？  A. 30°  B. 60°  C. 90°  D. 120°  答案：B
输出：{"type":1, "difficulty":3, "content":"如图[附图0]，已知$\\angle A=30^\\circ$，则$\\angle B$的度数为？", "options":["A. 30°","B. 60°","C. 90°","D. 120°"], "answer":"B", "explanation":"", "uncertain":false}

示例3 — 图片选项但有明确标注答案：
输入：3. 观察函数图像[附图0]，判断其单调性。  A. [附图1] 单调递增  B. [附图2] 单调递减  C. [附图3] 先增后减  D. [附图4] 先减后增  答案：C
输出：{"type":1, "difficulty":3, "content":"观察函数图像[附图0]，判断其单调性。", "options":["A. [附图1] 单调递增","B. [附图2] 单调递减","C. [附图3] 先增后减","D. [附图4] 先减后增"], "answer":"C", "explanation":"", "uncertain":false}

- 只输出 JSON 数组，不要任何前缀"""


# 占位符保护正则
_re_img = re.compile(r'\{\{img:(\d+)\}\}')     # {{img:0}} → [附图0]
_re_futu = re.compile(r'\[附图(\d+)\]')         # [附图0] → {{img:0}}


def _source_preamble(text):
    parts = split_for_chunks(text)
    return parts[0].strip() if len(parts) > 1 and not START.match(parts[0]) else ''


def _shared_context(text):
    prefix = _source_preamble(text)
    # Explicit knowledge sections are document context, not question stems;
    # image-bearing covers remain visible through unassigned-image review.
    if re.search(r'\{\{img:\d+\}\}|\[附图\d+\]', prefix) or any(HEADING.match(line) for line in prefix.splitlines()):
        return ''
    return prefix

# ------------------------------------------------------------
# 规则解析器（无需 API Key）
# ------------------------------------------------------------

def _heuristic_parse(text: str) -> list[ParsedQuestion]:
    """纯规则解析 — 处理常见中文题目格式。

    支持模式:
      N. 题目内容 / 第N题 题目内容 / Q1. 题目内容
      A. xxx  B. xxx  C. xxx  D. xxx
      答案：X

      题目：判断题  XXX
      答案：正确/错误

      填空题：____是关键词
      答案：xxx

    图片选项支持: 选项包含 [附图N] 或 {{img:N}} 时自动标记 uncertain
    """
    # 按题号分割（支持 1. / 1、 / 1) / 第N题 / Q1.）
    blocks = question_blocks(text)
    shared_context = _shared_context(text)

    questions: list[ParsedQuestion] = []
    for idx, block in enumerate(blocks):
        block = block.strip()
        if not block:
            continue

        # 去掉题号前缀（与切块相同的格式族）
        numbered = bool(START.match(block))
        source_numbered = bool(SOURCE_START.match(block))
        block = START.sub('', block, count=1)
        declared = (re.match(r'^[（(](选择题|单选题|多选题|填空题|判断题|解答题|简答题)，原题\d{1,4}[）)](?:\n|$)',block)
                    if source_numbered else None)
        if idx == 0 and shared_context:
            block = shared_context + '\n' + block

        sections = split_solution_sections(block)
        explanation = sections.explanation
        block = sections.content

        # 跳过纯题型/大题标题行（如 "二、多选题"、"一、单选题（共20分）"）
        if not numbered and re.match(
            r'^[一二三四五六七八九十\d]+\s*[、\.．]\s*(单选题?|多选题?|判断题?|填空题?|简答题?|选择题|解答题)'
            r'.{0,20}$',
            block,
        ):
            continue

        # 提取答案
        # Only unquoted, explicit solution headings own an answer. A literal
        # “答案：...” inside the question must never cut off the remaining stem.
        raw_answer = sections.answer or ''
        block_clean = block
        if sections.answer is None and not sections.ambiguous:
            block_clean, inline_answer = split_inline_choice_answer(block)
            raw_answer = inline_answer or ''

        # 提取选项（支持图片占位符 {{img:N}} 和 [附图N]）
        option_markers = list(re.finditer(r'(?<!\S)([A-F])[.、)）]\s*', block_clean))

        options: list[str] | None = None
        qtype = 5  # 默认简答
        answer: Any = raw_answer
        uncertain = not bool(raw_answer)

        if len(option_markers) >= 2:
            # Each option owns everything up to the next option, including
            # paragraph continuations and source image anchors.
            options = [f"{marker[1]}. " + block_clean[marker.end():
                       option_markers[index+1].start() if index+1 < len(option_markers)
                       else len(block_clean)].strip()
                       for index, marker in enumerate(option_markers)]
            content = block_clean[:option_markers[0].start()].strip()

            # 检测图片选项：如果多数选项包含图片占位符
            img_opts = sum(1 for o in options if re.search(r'\{\{img:\d+\}\}|\[附图\d+\]', o))
            has_img_options = img_opts >= len(options) * 0.5  # 超过半数选项为图片

            # 判断单选/多选
            if raw_answer and (',' in raw_answer or '、' in raw_answer):
                qtype = 2
                answer = [a.strip() for a in re.split(r'[,，、]', raw_answer) if a.strip()]
            else:
                qtype = 1
                answer = raw_answer

            # 如果选项主要是图片且没有明确答案，标记 uncertain
            if has_img_options and not raw_answer:
                uncertain = True
        else:
            content = block_clean
            # 判断题检测
            if re.search(r'(判断|正误|对错|是非)', content):
                qtype = 3
                if raw_answer:
                    answer = raw_answer  # 归一化交给 answer_format（导入写入时）
                else:
                    answer = ""  # 未知答案留空，标记 uncertain 由人工确认
                    uncertain = True
            elif re.search(r'(____|填空|填入|补全)', content):
                qtype = 4
                answer = raw_answer
                if not raw_answer:
                    uncertain = True
            else:
                qtype = 5
                answer = raw_answer

        if declared:
            qtype = {'选择题':1,'单选题':1,'多选题':2,'填空题':4,'判断题':3,'解答题':5,'简答题':5}[declared[1]]
            answer = normalize_answer_for_write(raw_answer,qtype) if raw_answer else ''
            uncertain = not has_known_answer(answer,qtype)

        if not has_known_answer(answer, qtype):
            if raw_answer:
                # Unknown answer labels and unrecognized judgments remain
                # visible instead of disappearing during normalization.
                content += '\n【答案】' + raw_answer
            answer = ""
            uncertain = True

        pq = ParsedQuestion(
            type=qtype,
            subject_id=None,
            difficulty=3,
            content=content,
            options=options,
            answer=answer,
            explanation=explanation,
            images=[],
            row_index=idx + 1,
            uncertain=uncertain,
        )
        questions.append(pq)

    return questions


# ------------------------------------------------------------
# AI 解析服务
# ------------------------------------------------------------

class SmartParseService:
    """智能题目解析。

    策略: API Key 存在 → AI 解析, 否则 → 规则降级
    """

    def __init__(self) -> None:
        self._client = llm_client

    @property
    def _api_key(self) -> str:
        """AI API Key（由公共客户端持有）。"""
        return settings.AI_API_KEY

    # ----------------------------------------------------------------
    # 长文本分块（防止静默截断导致漏题）
    # ----------------------------------------------------------------

    CHUNK_LIMIT: int = 12000   # 单次送入 AI 的最大字符数
    MAX_CHUNKS: int = 8        # 最多解析块数（超出时明确拒绝）

    def _split_chunks(self, text: str, *, reject_oversized: bool = False) -> list[str]:
        """把长文本按题目边界切成 ≤ CHUNK_LIMIT 的块。

        优先按行首题号（1. / 1、 / 1) / 第N题）切分，其次按空行，
        单段仍超长时硬切。这样长文档不会静默丢失后半部分题目。
        """
        if len(text) <= self.CHUNK_LIMIT:
            return [text]

        # AI分块保留全部前言/标题，切分位置与规则切题共用边界。
        parts = split_for_chunks(text)
        if len(parts) > 1 and not START.match(parts[0]):
            # Leading context cannot become an independent extra question.
            parts = [parts[0] + parts[1], *parts[2:]]
        if len(parts) <= 1:
            if reject_oversized and self._count_expected(text):
                raise BadRequestError(
                    f"单题超过 {self.CHUNK_LIMIT} 字符的解析上限；请分段录入"
                )
            parts = [part for part in re.split(r'\n\s*\n', text) if part.strip()]

        chunks: list[str] = []
        buf = ""
        for part in parts:
            # 单段超长：硬切
            if reject_oversized and len(part) > self.CHUNK_LIMIT:
                raise BadRequestError(
                    f"单题或连续段超过 {self.CHUNK_LIMIT} 字符的解析上限；请分段录入"
                )
            if len(part) > self.CHUNK_LIMIT and buf:
                chunks.append(buf)
                buf = ""
            while len(part) > self.CHUNK_LIMIT:
                chunks.append(part[:self.CHUNK_LIMIT])
                part = part[self.CHUNK_LIMIT:]
            if not part:
                continue
            if buf and len(buf) + len(part) + 1 > self.CHUNK_LIMIT:
                chunks.append(buf)
                buf = part
            else:
                buf = f"{buf}\n{part}" if buf else part
        if buf:
            chunks.append(buf)
        return chunks

    @staticmethod
    def _count_expected(text: str) -> int:
        """统计输入文本中的行首题号数量，用于漏题检测。"""
        return expected_questions(text)

    @staticmethod
    def _build_warning(
        expected: int, parsed: int, truncated: bool, chunks_parsed: int, chunks_total: int,
    ) -> str:
        """组装漏题/截断警告。"""
        warnings: list[str] = []
        if truncated:
            warnings.append(
                f"文本过长，仅解析前 {chunks_parsed}/{chunks_total} 块，"
                f"其后题目未解析，请分段录入剩余部分"
            )
        if expected >= 3 and parsed < expected:
            warnings.append(
                f"输入文本疑似含 {expected} 道题，仅识别出 {parsed} 道，请人工核对补录"
            )
        return "；".join(warnings)

    # ----------------------------------------------------------------
    # 公开方法
    # ----------------------------------------------------------------

    async def parse(self, text: str) -> dict[str, Any]:
        """解析自由文本为题目（长文本自动分块，不再静默截断）。"""
        text = self._clean_text(text.strip())

        expected = self._count_expected(text)
        questions: list[ParsedQuestion] = []
        truncated = False
        chunks_parsed = chunks_total = 1
        extra_notes: list[str] = []
        preamble = _source_preamble(text)
        if preamble and re.search(r'\{\{img:\d+\}\}', preamble):
            extra_notes.append(f'题号前有未归属的图文材料，请核对并补入需要的题干：{preamble}')
        ai_failed = 0

        if self._api_key:
            chunks = self._split_chunks(text, reject_oversized=True)
            chunks_total = len(chunks)
            if chunks_total > self.MAX_CHUNKS:
                raise BadRequestError(
                    f"文本过长，共 {chunks_total} 块，超过单次解析上限 {self.MAX_CHUNKS} 块；请分段录入"
                )
            chunks_parsed = chunks_total

            ai_failed = 0
            for chunk in chunks:
                # 占位符保护：{{img:N}} → [附图N]，避免 AI 删除
                chunk_for_ai = _re_img.sub(r'[附图\1]', chunk)
                try:
                    raw_json = await self._call_llm(chunk_for_ai)
                    parsed = self._parse_response(raw_json)
                    expected_in_chunk = self._count_expected(chunk)
                    if not parsed or (expected_in_chunk and len(parsed) < expected_in_chunk):
                        raise ValueError("AI 返回题目为空或少于原文可识别题数")
                    if not faithful_questions(_heuristic_parse(chunk), parsed):
                        raise ValueError("AI 返回未通过逐题正文保真核对（数量、顺序或字段内容不一致）")
                    questions.extend(parsed)
                except Exception as exc:
                    # AI 失败降级为规则解析，避免整个请求失败导致一道题都拿不到
                    ai_failed += 1
                    logger.warning("AI 解析块失败，已降级为规则解析: {}", exc)
                    questions.extend(_heuristic_parse(chunk))
            if ai_failed:
                extra_notes.append(
                    f"AI 解析有 {ai_failed}/{chunks_parsed} 块失败或未通过正文保真核对，已自动降级为规则解析，建议人工复核"
                )
        else:
            # 规则解析不消耗 API，全文解析不截断
            questions = _heuristic_parse(text)
            extra_notes.append("未配置AI，当前使用规则识别；请核对题型、选项和答案。")

        # 四个字段均恢复源图标记，答案图片同样参与归属和保真核对。
        from app.services.question_image_fields import map_answer_text
        for q in questions:
            q.content = _re_futu.sub(r'{{img:\1}}', q.content)
            if q.options:
                q.options = [_re_futu.sub(r'{{img:\1}}', opt) for opt in q.options]
            if q.explanation is not None:
                q.explanation = _re_futu.sub(r'{{img:\1}}', q.explanation)
            q.answer = map_answer_text(q.answer, lambda text: _re_futu.sub(r'{{img:\1}}', text))

        return {
            "total_count": len(questions),
            "questions": [self._to_dict(q, i) for i, q in enumerate(questions)],
            "raw_text": text[:500],
            "mode": ("heuristic" if not self._api_key or ai_failed == chunks_total else
                     "mixed" if ai_failed else "ai"),
            "expected_count": expected,
            "warning": "；".join(filter(None, [
                self._build_warning(
                    expected, len(questions), truncated, chunks_parsed, chunks_total,
                ),
                *extra_notes,
            ])),
        }

    # ----------------------------------------------------------------
    # 文本清理
    # ----------------------------------------------------------------

    @staticmethod
    def _clean_text(text: str) -> str:
        """清理文本特殊字符 + 自动给数学表达式加 KaTeX 标记。"""
        parts = []
        for segment, is_math in SmartParseService._split_math_segments(text):
            if is_math:
                parts.append(segment)
                continue
            segment = segment.replace("　", " ")
            segment = segment.replace("−", "-")
            segment = segment.replace("．", ".")
            segment = segment.replace("（", "(").replace("）", ")")
            segment = segment.replace("\t", " ")
            segment = re.sub(r"\n{3,}", "\n\n", segment)
            parts.append(SmartParseService._auto_math_wrap_plain(segment))
        return "".join(parts)

    @staticmethod
    def _split_math_segments(text: str) -> list[tuple[str, bool]]:
        """隔离已有数学片段与反斜杠字面量；未闭合公式尾部原样保留。"""
        def escaped(index: int) -> bool:
            backslashes = 0
            index -= 1
            while index >= 0 and text[index] == "\\":
                backslashes += 1
                index -= 1
            return backslashes % 2 == 1

        parts: list[tuple[str, bool]] = []
        plain_start = 0
        cursor = 0
        while cursor < len(text):
            opener = closer = ""
            if text.startswith("$$", cursor) and not escaped(cursor):
                opener = closer = "$$"
            elif text[cursor] == "$" and not escaped(cursor):
                opener = closer = "$"
            elif text.startswith(r"\(", cursor) and not escaped(cursor):
                opener, closer = r"\(", r"\)"
            elif text.startswith(r"\[", cursor) and not escaped(cursor):
                opener, closer = r"\[", r"\]"
            if not opener:
                if (text[cursor] == "\\" and not escaped(cursor)
                        and cursor + 1 < len(text)
                        and not text[cursor + 1].isspace()):
                    end = cursor + 2
                    while (end < len(text) and not text[end].isspace()
                           and text[end] not in "\\$,;，。；()[]"):
                        end += 1
                    if plain_start < cursor:
                        parts.append((text[plain_start:cursor], False))
                    parts.append((text[cursor:end], True))
                    cursor = plain_start = end
                    continue
                cursor += 1
                continue

            end = cursor + len(opener)
            while end < len(text):
                if text.startswith(closer, end) and not escaped(end):
                    break
                end += 1
            if plain_start < cursor:
                parts.append((text[plain_start:cursor], False))
            if end == len(text):
                parts.append((text[cursor:], True))
                return parts
            end += len(closer)
            parts.append((text[cursor:end], True))
            cursor = plain_start = end
        if plain_start < len(text):
            parts.append((text[plain_start:], False))
        return parts

    @staticmethod
    def _auto_math_wrap(text: str) -> str:
        """自动给数学表达式加 $...$，普通数字文本不动。"""
        return "".join(
            segment if is_math else SmartParseService._auto_math_wrap_plain(segment)
            for segment, is_math in SmartParseService._split_math_segments(text)
        )

    @staticmethod
    def _auto_math_wrap_plain(text: str) -> str:
        """仅对已确认不在现有数学环境中的文本做转换。"""

        # 1. Unicode 上标 → ASCII: x²→x^2
        for uni, ascii in [("²","^2"),("³","^3"),("⁴","^4"),("⁵","^5"),
                           ("⁶","^6"),("⁷","^7"),("⁸","^8"),("⁹","^9"),
                           ("⁰","^0"),("¹","^1"),("ⁿ","^n")]:
            text = text.replace(uni, ascii)

        # 2. √16 → $\sqrt{16}$
        text = re.sub(r'√(\d+|[a-zA-Z]+)', r'$\\sqrt{\1}$', text)

        # 3. 数字° → $90^\circ$
        text = re.sub(r'(\d+)°', r'$\1^\\circ$', text)

        # 4. 独立数学符号 → $...$
        for ch, latex in [("△","\\triangle"),("∠","\\angle"),
                          ("⊥","\\perp"),("≤","\\leq"),
                          ("≥","\\geq"),("≠","\\neq"),("±","\\pm"),("π","\\pi")]:
            text = text.replace(ch, f"${latex}$")

        # 5. sin/cos/tan A → $\sin A$
        for fn in ['sin','cos','tan','cot']:
            text = re.sub(rf'{fn}\s*([A-Z])', rf'$\\{fn} \1$', text)

        # 6. a^b 指数 → $a^b$
        text = re.sub(r'([a-zA-Z0-9)])\^(\d+|[a-zA-Z])', r'$\1^\2$', text)

        return text

    # ----------------------------------------------------------------
    # LLM 调用
    # ----------------------------------------------------------------

    async def _call_llm(self, text: str) -> str:
        """调用 LLM API（公共客户端，支持 OpenAI 兼容 和 Anthropic 两种格式）。"""
        return await self._client.chat(
            f"请解析以下文本中的题目：\n\n{text}",
            system_prompt=SYSTEM_PROMPT,
            max_tokens=8192,
            temperature=0,
            timeout=60.0,
        )

    # ----------------------------------------------------------------
    # JSON 解析
    # ----------------------------------------------------------------

    def _parse_response(self, raw: str) -> list[ParsedQuestion]:
        """从 LLM 返回中提取 JSON（含截断抢救：输出被 max_tokens 掐断时挽救已完整题目）。"""
        candidates: list[str] = []

        # 去掉 Markdown 代码围栏
        cleaned_raw = re.sub(r"```(?:json)?", "", raw)
        m = re.search(r"\[.*\]", cleaned_raw, re.DOTALL)
        if m:
            candidates.append(m.group(0))

        # 截断抢救：JSON 未闭合时，截到最后一个完整对象补 "]"
        start = cleaned_raw.find("[")
        end = cleaned_raw.rfind("}")
        if start != -1 and end > start:
            candidate = cleaned_raw[start:end + 1] + "]"
            if candidate not in candidates:
                candidates.append(candidate)

        items = None
        for candidate in candidates:
            try:
                items = json.loads(candidate)
                break
            except json.JSONDecodeError:
                # 常见格式修复后重试：尾逗号 / 智能引号
                fixed = re.sub(r",\s*([\]}])", r"\1", candidate)
                fixed = fixed.replace("“", '"').replace("”", '"')
                try:
                    items = json.loads(fixed)
                    break
                except json.JSONDecodeError:
                    continue

        if items is None or not isinstance(items, list):
            return []

        questions: list[ParsedQuestion] = []
        for idx, item in enumerate(items):
            try:
                qtype = max(1, min(5, int(item.get("type", 1))))
                answer = item.get("answer", "")
                uncertain = bool(item.get("uncertain", False))
                if not has_known_answer(answer, qtype):
                    answer = ""
                    uncertain = True
                elif qtype == 3:
                    answer = to_bool(answer)

                pq = ParsedQuestion(
                    type=qtype,
                    subject_id=None,
                    difficulty=max(1, min(5, int(item.get("difficulty", 3)))),
                    content=str(item.get("content", "")),
                    options=item.get("options") if item.get("options") else None,
                    answer=answer,
                    explanation=item.get("explanation"),
                    images=[],
                    row_index=idx + 1,
                    uncertain=uncertain,
                )
                questions.append(pq)
            except Exception as exc:
                logger.warning("AI 返回的第 {} 条题目解析失败，已跳过: {}", idx + 1, exc)
                continue

        return questions

    @staticmethod
    def _to_dict(pq: ParsedQuestion, index: int) -> dict[str, Any]:
        type_names = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
        return {
            "index": index + 1,
            "type": pq.type,
            "type_name": type_names.get(pq.type, "未知"),
            "difficulty": pq.difficulty,
            "content": pq.content[:200],
            "content_full": pq.content,
            "options": pq.options,
            "answer": pq.answer,
            "explanation": pq.explanation or "",
            "uncertain": pq.uncertain,
            "token": f"ai_{index + 1}",
        }


smart_parse_service = SmartParseService()
