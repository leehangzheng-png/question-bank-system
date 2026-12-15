"""校验/修复 answer 列的 JSON 形状（questions.answer 是 JSON 列，不是纯文本）。

踩过的坑：answer 在模型里是 mapped_column(JSON)，库里存的是 JSON 文本
（'"A"'、'"$\\\\frac{1}{2}$"'）。直接把它改写成纯文本 'A' 会让
SQLAlchemy 读取时抛 JSONDecodeError，整个题库列表/科目树 500。
所以这里的修复方向只有一个：把「不是合法 JSON」的行重新序列化成合法 JSON。

用法：
  ./venv/Scripts/python.exe -S tools/repair_answer_json_column.py           # 只报告
  ./venv/Scripts/python.exe -S tools/repair_answer_json_column.py --apply   # 备份后修复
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


def is_valid_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except Exception:
        return False


def repair_value(text: str) -> str:
    """把非 JSON 的答案文本变成合法 JSON 文本。"""
    try:
        decoded = json.loads(text)
        return text if isinstance(decoded, str) else json.dumps(decoded, ensure_ascii=False)
    except Exception:
        # 纯文本（例如 'A'）：按 JSON 字符串重新序列化
        return json.dumps(text, ensure_ascii=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验/修复 questions.answer 的 JSON 形状")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--db", default=str(DB))
    parser.add_argument("--samples", type=int, default=10)
    args = parser.parse_args()

    db_path = Path(args.db)
    connection = sqlite3.connect(str(db_path))
    rows = connection.execute(
        "SELECT id, answer FROM questions WHERE answer IS NOT NULL AND answer != ''").fetchall()

    broken = [(qid, value) for qid, value in rows if not is_valid_json(value)]
    print("扫描 %d 行答案：合法 JSON %d，非法 %d" % (len(rows), len(rows) - len(broken), len(broken)))
    for qid, value in broken[: args.samples]:
        print("  #%s 现:%r -> 修:%r" % (qid, value[:60], repair_value(value)[:60]))

    if not args.apply:
        if broken:
            print("(只报告) 加 --apply 才会写库")
        return 0 if not broken else 1
    if not broken:
        return 0

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / ("question_bank-%s.db" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(db_path, backup)
    print("备份:", backup)

    with connection:
        for qid, value in broken:
            connection.execute("UPDATE questions SET answer = ? WHERE id = ?", (repair_value(value), qid))

    remaining = [qid for qid, value in connection.execute(
        "SELECT id, answer FROM questions WHERE answer IS NOT NULL AND answer != ''") if not is_valid_json(value)]
    print("已修复 %d 行；复检非法 %d 行" % (len(broken), len(remaining)))
    connection.close()
    return 0 if not remaining else 1


if __name__ == "__main__":
    sys.exit(main())
