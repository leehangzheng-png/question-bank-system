"""Word 旧式符号字体（`w:sym`）到 Unicode 的最小可验证映射。

码位表逐条来自语料取证（`工作日志/2026-11-10-P2根因核查/wsym_pairs.txt` 与
`wsym_context.txt`：12 个码位、484 次出现，上下文可判读）。只收录被真实文档
证明过的组合；其余一律拒绝，并把字体名与码位写进原因，便于按整改清单改原件。

映射结果是 Unicode 字符而不是 LaTeX 命令：`w:sym` 出现在正文文本流里，正文
本来就有 `90°`、`a≠b` 这类写法，判分、检索与去重都按文本权威处理。
"""
from app.exceptions import BadRequestError

MATH = {
    'F0A2': '′',   # 四边形A′B′C′D′
    'F0D0': '∠',   # ∠AOB、∠1
    'F03D': '=',   # AC=a
    'F02B': '+',   # 3+(-2)=1
    'F02D': '−',   # B(−a, a−3)
    'F032': '²',   # AP²=AC²+PC²（字体写作 Symbol Tiger）
    'F061': 'α',   # ∠α
    'F05E': '⊥',   # CA⊥AB
    'F0B0': '°',   # 50°
    'F02C': '，',   # 90°，即 DG⊥BC
    'F0B3': '≤',   # n ≤ 1
}


def symbol_to_text(font: str, char: str) -> str:
    """把 Symbol 字体（含 Symbol Tiger 变体）的已验证码位转成 Unicode。"""
    code = (char or '').upper()
    name = (font or '').strip()
    if name.casefold().startswith('symbol') and code in MATH:
        return MATH[code]
    raise BadRequestError(
        f'Word旧式字体符号尚不能可靠映射（字体 {name or "未署名"} 码位 {code or "空"}）；'
        '请转为原生公式或PNG图片后导入')
