"""全库公式体检：把题干/选项/解析/答案里的公式送去校验，列出渲染失败的记录。

不改任何数据，只出报告。

用法：
  ./venv/Scripts/python.exe -S tools/audit_math_rendering.py                # 全库
  ./venv/Scripts/python.exe -S tools/audit_math_rendering.py --limit 500    # 只查前 500 题
  ./venv/Scripts/python.exe -S tools/audit_math_rendering.py --out 报告.md
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "question_bank.db"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # 允许以脚本方式运行（python tools/xxx.py）

# $...$ / $$...$$ / \(...\) / \[...\]
MATH = re.compile(r"\$\$(.+?)\$\$|\$(.+?)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]", re.S)


def formulas_of(text):
    if not text or not isinstance(text, str):
        return []
    found = []
    for match in MATH.finditer(text):
        display = match.group(1) is not None or match.group(4) is not None
        body = next(group for group in match.groups() if group is not None)
        if body.strip():
            found.append((body, display))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="全库公式体检")
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("--limit", type=int, default=0, help="只检查前 N 题")
    parser.add_argument("--out", default="", help="报告输出路径")
    parser.add_argument("--degrade", action="store_true",
                        help="额外统计：按顶层 +/- 拆段后能恢复多少条")
    args = parser.parse_args()

    from app.services.exporters.math_validation import checked_mathml

    connection = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
    sql = "SELECT id, content, options, answer, explanation FROM questions ORDER BY id"
    if args.limit:
        sql += " LIMIT " + str(int(args.limit))
    rows = connection.execute(sql).fetchall()
    connection.close()

    cache = {}
    failures = []
    field_counter = Counter()
    error_counter = Counter()
    formula_total = 0
    started = time.time()

    for qid, content, options, answer, explanation in rows:
        fields = [("content", content), ("answer", answer), ("explanation", explanation)]
        if options:
            try:
                for index, option in enumerate(json.loads(options) or []):
                    fields.append(("option" + str(index + 1), option))
            except Exception:
                pass
        for field, text in fields:
            for body, display in formulas_of(text):
                formula_total += 1
                key = (body, display)
                if key not in cache:
                    try:
                        checked_mathml(body, display, 10.5)
                        cache[key] = None
                    except Exception as exc:
                        cache[key] = type(exc).__name__ + ": " + str(exc)[:60]
                error = cache[key]
                if error:
                    failures.append((qid, field, body, display, error))
                    field_counter[field] += 1
                    error_counter[error] += 1

    elapsed = time.time() - started
    unique_failed = len({(item[2], item[3]) for item in failures})
    print("扫描 " + str(len(rows)) + " 道题、" + str(formula_total) + " 处公式（去重 "
          + str(len(cache)) + " 条），用时 " + ("%.1f" % elapsed) + "s")
    print("渲染失败：" + str(len(failures)) + " 处（去重 " + str(unique_failed) + " 条）")
    if field_counter:
        print("按字段：", dict(field_counter))
    for error, count in error_counter.most_common(5):
        print("  %4d  %s" % (count, error))

    if args.degrade and failures:
        from app.services.exporters.formula_degrade import split_top_level

        failing_bodies = {(item[2], item[3]) for item in failures}
        recovered = 0
        plain_needed = 0
        for body, _display in failing_bodies:
            pieces = split_top_level(body)
            if len(pieces) >= 2:
                try:
                    for piece in pieces:
                        checked_mathml(piece, False, 10.5)
                    recovered += 1
                    continue
                except Exception:
                    pass
            plain_needed += 1
        print("拆段后可完整渲染：" + str(recovered) + " 条；仍需纯文本兜底：" + str(plain_needed) + " 条")

    out = Path(args.out) if args.out else ROOT.parent / "tmp" / ("math-audit-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".md")
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 公式体检报告 " + datetime.now().strftime("%Y-%m-%d %H:%M"), "",
             "- 题目：" + str(len(rows)) + " 道",
             "- 公式：" + str(formula_total) + " 处（去重 " + str(len(cache)) + " 条）",
             "- 失败：" + str(len(failures)) + " 处（去重 " + str(unique_failed) + " 条）", ""]
    if failures:
        lines += ["| 题号 | 字段 | 公式 | 错误 |", "|---|---|---|---|"]
        for qid, field, body, _display, error in failures[:500]:
            snippet = body.replace("|", "/")[:80]
            lines.append("| " + str(qid) + " | " + field + " | " + snippet + " | " + error + " |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("报告:", out)
    for qid, field, body, _display, error in failures[:8]:
        print("  #" + str(qid) + " " + field + ": " + repr(body[:40]) + " -> " + error)
    return 0


if __name__ == "__main__":
    sys.exit(main())