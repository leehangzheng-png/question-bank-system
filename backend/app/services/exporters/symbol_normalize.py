"""导出期的符号归一化（只改导出结果，不动库里的原文）。

题库里混进了从 PDF/Word 抄来的"隔离形"符号，最典型的是 U+2022 •
（它常是 OCR 把"中间点 ·"认成了项目符号）。导出时统一换成数学排版
习惯的 U+00B7 ·，既不丢语义，也不会因为主字体缺字变成方框。
"""
from __future__ import annotations

# 键是库里可能出现的写法，值是导出时使用的写法
EXPORT_SYMBOL_MAP = {
    "\u2022": "\u00b7",   # • -> ·
    "\u00a0": " ",       # 不换行空格 -> 普通空格
    # 零宽字符会把 $…$ 里的公式拆断，KaTeX 直接解析失败；导出时一律去掉
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\u200e": "",
    "\u200f": "",
    "\ufeff": "",
    "\ufb01": "fi",
    "\ufb02": "fl",
}


def normalize_export_text(text: str) -> str:
    """把导出时需要统一的符号替换掉；其余字符原样返回。"""
    if not text:
        return text
    result = text
    for source, target in EXPORT_SYMBOL_MAP.items():
        if source in result:
            result = result.replace(source, target)
    return result

def clean_answer_text(value) -> str:
    """答案展示用：历史数据里答案是"JSON 字符串字面量"时先解码。

    tools/repair_json_encoded_answers.py 修过一版库，但导入端还可能再犯，
    这里留一层兜底：只有整串被引号包住且能 json.loads 出字符串时才解码。
    """
    if not isinstance(value, str):
        return "" if value is None else str(value)
    text = value.strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        import json

        try:
            decoded = json.loads(text)
        except Exception:
            return value
        if isinstance(decoded, str):
            return decoded
    return value
