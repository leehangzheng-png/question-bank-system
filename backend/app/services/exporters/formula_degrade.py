"""超预算公式的降级策略：先按顶层 +/- 拆段渲染，再退回可读纯文本。

背景：解释里有 202 条"单条公式塞几十个项"的写法，超过 formula_budget，
整条渲染失败。直接丢原文会显示成一串反斜杠，这里：
  1) 按顶层 + / - 切开，逐段单独渲染（视觉上仍是数学排版）；
  2) 仍然失败时，把 LaTeX 转成读者能看懂的形式（×、÷、a/b、√、希腊字母…）。
"""
from __future__ import annotations

import re

_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ",
    "sigma": "σ", "tau": "τ", "phi": "φ", "omega": "ω",
}
_SYMBOLS = {
    "times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "infty": "∞", "angle": "∠", "triangle": "△",
    "perp": "⊥", "parallel": "∥", "because": "∵", "therefore": "∴",
    "circ": "°", "degree": "°", "sum": "∑", "cdots": "⋯", "ldots": "…",
    "left": "", "right": "", "quad": " ", "qquad": " ",
}
_SPACING = ("\\,", "\\;", "\\!", "\\ ", "\\:")


def split_top_level(source: str, limit: int = 40) -> list[str]:
    """在顶层 + / - 处切段，运算符归属后一段；括号与花括号内不切。"""
    pieces = []
    current = []
    brace = paren = 0
    index = 0
    text = source or ""
    while index < len(text):
        if text.startswith("\\left", index):
            paren += 1
            current.append("\\left")
            index += 5
            continue
        if text.startswith("\\right", index):
            paren = max(0, paren - 1)
            current.append("\\right")
            index += 6
            continue
        char = text[index]
        if char == "{":
            brace += 1
        elif char == "}":
            brace = max(0, brace - 1)
        elif char == "(" and brace == 0:
            paren += 1
        elif char == ")" and brace == 0:
            paren = max(0, paren - 1)
        elif char in "+-" and brace == 0 and paren == 0 and current and len(pieces) < limit - 1:
            pieces.append("".join(current))
            current = [char]
            index += 1
            continue
        current.append(char)
        index += 1
    if current:
        pieces.append("".join(current))
    return [piece.strip() for piece in pieces if piece.strip()]


def plain_text(source: str) -> str:
    """把 LaTeX 转成可读纯文本（降级最后一道兜底）。"""
    text = source or ""
    for _ in range(3):
        text = re.sub(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2", text)
    text = re.sub(r"\\sqrt\{([^{}]*)\}", r"√(\1)", text)
    # 环境（矩阵等）先去壳，否则会被当成未知命令拆成碎片
    text = re.sub(r"\\[a-zA-Z]*\{[^{}]*\}", " ", text)
    text = re.sub(r"\^\s*\\circ\b", "°", text)
    text = re.sub(r"\\circ\b", "°", text)
    # 长命令先替换，避免 \le 抢先吃掉 \left 的前缀
    for command in sorted(_SYMBOLS, key=len, reverse=True):
        text = text.replace("\\" + command, _SYMBOLS[command])
    text = re.sub(r"(?<=\d)(\d+/\d+)", r" \1", text)   # 1\frac{1}{2} -> 1 1/2
    for command, symbol in _GREEK.items():
        text = text.replace("\\" + command, symbol)
    for command in _SPACING:
        text = text.replace(command, "")
    text = text.replace("\\\\", " ")                    # 矩阵换行
    text = re.sub(r"\\[a-zA-Z]+", "", text)
    text = text.replace("{", "").replace("}", "")
    text = text.replace("\\", "")                       # 剩下的反斜杠一律丢掉
    return " ".join(text.split())
