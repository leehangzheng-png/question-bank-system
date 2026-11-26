"""PDF 文本层高位截断复原。

部分中考/期末卷的 PDF 用子集化数学字体写入 ToUnicode 时只保留了低 16 位：
真实码点 U+1D434（MATHEMATICAL ITALIC CAPITAL A）被写成 U+D434，抽取结果里
就成了谚文音节 ``퐴``。它可读性差、破坏检索/去重/判分的一致性，而且截断是
可逆的——只有落在"谚文音节区且 +0x10000 进入数学字母数字区"这一条窄判据上
才复原，其余字符（包括真正的韩文）一字不动。
"""
from __future__ import annotations

import unicodedata

HANGUL_START, HANGUL_END = 0xAC00, 0xD7A3
MATH_ALPHA_START, MATH_ALPHA_END = 0x1D400, 0x1D7FF


def restore_truncated_astral(text: str) -> tuple[str, int]:
    """把被截断的数学字母数字还原为 NFKC 归一形式，返回文本与替换次数。"""
    if not text:
        return text, 0
    if not any(HANGUL_START <= ord(char) <= HANGUL_END for char in text):
        return text, 0
    count = 0
    result: list[str] = []
    for char in text:
        code = ord(char)
        if HANGUL_START <= code <= HANGUL_END:
            astral = chr(code + 0x10000)
            if MATH_ALPHA_START <= ord(astral) <= MATH_ALPHA_END:
                restored = unicodedata.normalize('NFKC', astral)
                if restored and restored != astral:
                    result.append(restored)
                    count += 1
                    continue
        result.append(char)
    return ''.join(result), count
