"""修复 answer 字段的「JSON 二次编码」。默认 dry-run，--apply 才写库。

背景：历史导入把答案文本当 JSON 字符串又序列化了一次，库里的值形如
  '"C"'、'"$\\\\frac{12}{5}$\\uFF0C…"'
于是导出/页面显示成 "C"，公式里的 \\\\circ 变成非法 LaTeX。

用法：
  ./venv/Scripts/python.exe -S tools/repair_json_encoded_answers.py            # 只看不改
  ./venv/Scripts/python.exe -S tools/repair_json_encoded_answers.py --apply    # 备份后写库
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "question_bank.db"
BACKUP_DIR = ROOT / "data" / "backups"


def decode(value):
    """看起来是 JSON 字符串字面量就解码，否则返回 None（表示不动）。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return None
    try:
        decoded = json.loads(text)
    except Exception:
        return None
    if not isinstance(decoded, str) or decoded == value:
        return None
    return decoded


def main() -> int:
    parser = argparse.ArgumentParser(description="修复 answer 字段的 JSON 二次编码")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只看）")
    parser.add_argument("--db", default=str(DB), help="数据库路径")
    parser.add_argument("--samples", type=int, default=12, help="dry-run 抽样条数")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[ERROR] 数据库不存在: {db_path}")
        return 2

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    rows = connection.execute("SELECT id, answer FROM questions WHERE answer IS NOT NULL AND answer != ''").fetchall()

    fixes = []
    undecodable = []
    for row in rows:
        decoded = decode(row["answer"])
        if decoded is None:
            if isinstance(row["answer"], str) and row["answer"].strip().startswith('"'):
                undecodable.append((row["id"], row["answer"]))
            continue
        fixes.append((row["id"], row["answer"], decoded))

    print(f"扫描 {len(rows)} 行有答案的记录：")
    print(f"  可修复（JSON 字符串字面量）: {len(fixes)}")
    print(f"  形似引号但无法解析（需人工看）: {len(undecodable)}")
    for qid, raw, decoded in fixes[: args.samples]:
        print(f"  #{qid}: {raw[:70]!r}\n        -> {decoded[:70]!r}")
    for qid, raw in undecodable[:5]:
        print(f"  [skip] #{qid}: {raw[:70]!r}")

    if not args.apply:
        print("\n(dry-run) 未写入。确认无误后加 --apply。")
        connection.close()
        return 0

    if not fixes:
        print("没有需要修复的行。")
        connection.close()
        return 0

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / f"question_bank-{stamp}.db"
    shutil.copy2(db_path, backup)
    print(f"备份: {backup}")

    updated = 0
    with connection:
        for qid, _raw, decoded in fixes:
            connection.execute("UPDATE questions SET answer = ? WHERE id = ?", (decoded, qid))
            updated += 1

    remaining = sum(1 for row in connection.execute("SELECT answer FROM questions "
                                                   "WHERE answer IS NOT NULL AND answer != ''")
                    if decode(row["answer"]))
    print(f"已更新 {updated} 行；复检剩余二次编码 {remaining} 行")
    connection.close()
    return 0 if remaining == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
