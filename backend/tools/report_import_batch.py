"""批次台账报告：三栏汇总 + 待补答案清单 + 题号计数器不一致清单。

用法：python tools/report_import_batch.py --batch <批次id> --out <目录> [--db <库路径>]

对数据库**只读**（sqlite `mode=ro`），不写语料、不启动服务、不改任何台账。
`--db` 缺省取 settings.SQLITE_PATH，便于在隔离副本上直接出报告。
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


_ROW_REASONS = {
    'choice_options_missing': '缺少完整选项（选项可能是图片），需人工补全',
    'answer_unknown': '答案缺失或无法识别，需人工补全',
    'uncertain': '答案被标记为需人工核验',
    'structure': '整件被产品切题规则拒绝，需改原件',
    'formula': '公式结构不支持，需改原件',
    'image': '图片预览不支持或损坏，需改原件',
    'dedup': '与已导入内容重复',
    'answer': '答案门禁拒绝',
    'budget': '超出预算上限（配额未批）',
    'session_capacity': '单会话图片字节超上限，需压缩图片或拆分文件',
    'staging_quota': '暂存会话名额已满（产品侧配额，不是这份文件的内容问题）；批量导入已改为逐份用完即回收，出现这一条通常是有人在审核页留着草稿',
    'staging_capacity': '暂存累计字节已满（产品侧配额）；先清理已失效草稿再续跑',
    'staging_busy': '暂存锁繁忙，稍后重跑该件即可',
    'frame_quota': '内嵌动图帧数超 IMAGE_MAX_FRAMES（配额类，不是程序错误）；需整理原件图片或调配额',
    'pixel_quota': '图片像素超解码预算；需压缩原件图片',
    'page_quota': '扫描 PDF 页数超本地 OCR 上限；需拆分文件',
    'upload_quota': '文件体积超上传预算；需压缩内嵌图片或拆分文件',
    'archive_quota': 'Office 压缩包条目或展开大小超限；需拆分文件',
    'payload_quota': '产品配额拒绝（未落到具体判据）；不是内部错误，见原因原文',
    'internal': '内部错误，需查日志',
}


def _database(args) -> Path:
    if args.db:
        return Path(args.db)
    from sqlite_runtime import load_sqlite_library  # noqa: F401  (与测试入口同一约束)

    from app.config import settings

    return Path(settings.SQLITE_PATH)


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _answers_needing_work(connection: sqlite3.Connection, batch_id: str) -> list[dict]:
    """逐行待补清单。

    行级原因码来自台账 `row_skip_codes`（复审 I-1）：它由与预览/审核同一套判据
    （`preview_rows.row_decisions`）产出，因此报告不再自己写一套"答案是否为空串"
    的判断——那会把"不确定/无法理解"这类非空但未知的答案漏掉。
    题干正文只在会话草稿还没过期时可读。
    """
    rows = connection.execute(
        "SELECT rel_path, session_id, row_skip_codes FROM import_batch_items"
        " WHERE batch_id = ? AND row_skip_codes IS NOT NULL AND row_skip_codes <> '{}' "
        "ORDER BY ordinal", (batch_id,)).fetchall()
    out: list[dict] = []
    for row in rows:
        try:
            codes = json.loads(row['row_skip_codes'] or '{}')
        except json.JSONDecodeError:
            continue
        texts: dict[str, str] = {}
        if row['session_id']:
            stored = connection.execute(
                "SELECT questions FROM smart_doc_sessions WHERE id = ?",
                (row['session_id'],)).fetchone()
            if stored and stored['questions']:
                try:
                    for index, question in enumerate(json.loads(stored['questions']), 1):
                        texts[str(index)] = str(
                            question.get('content_full') or question.get('content') or '')
                except json.JSONDecodeError:
                    texts = {}
        for index, code in sorted(codes.items(), key=lambda item: int(item[0])):
            out.append({
                '文件': row['rel_path'], '题号': index,
                '题干': texts.get(index, '')[:60].replace('\n', ' '),
                '原因': code,
                '说明': _ROW_REASONS.get(code, code),
            })
    return out


def _mismatches(connection: sqlite3.Connection, batch_id: str) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT rel_path, numbering_markers, split_blocks FROM import_batch_items"
        " WHERE batch_id = ? AND numbering_markers > 0 AND split_blocks > 0"
        " AND numbering_markers <> split_blocks ORDER BY ordinal", (batch_id,)).fetchall()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='report_import_batch.py')
    parser.add_argument('--batch', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--db')
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    db_path = _database(args)
    if not db_path.is_file():
        print(f'数据库不存在：{db_path}', file=sys.stderr)
        return 2

    with _connect(db_path) as connection:
        batch = connection.execute(
            "SELECT * FROM import_batches WHERE id = ?", (args.batch,)).fetchone()
        if batch is None:
            print(f'批次不存在：{args.batch}', file=sys.stderr)
            return 3
        counts = connection.execute(
            "SELECT status, COUNT(*) AS n, SUM(preview_questions) AS preview,"
            " SUM(imported_questions) AS imported, SUM(skipped_questions) AS skipped"
            " FROM import_batch_items WHERE batch_id = ? GROUP BY status",
            (args.batch,)).fetchall()
        by_code = connection.execute(
            "SELECT skip_code, COUNT(*) AS n FROM import_batch_items"
            " WHERE batch_id = ? AND skip_code IS NOT NULL GROUP BY skip_code ORDER BY n DESC",
            (args.batch,)).fetchall()
        answers = _answers_needing_work(connection, args.batch)
        mismatches = _mismatches(connection, args.batch)

    lines = [f"# 批次 {args.batch} 汇总", "",
             f"- 语料目录：{batch['corpus_root']}",
             f"- 状态：{batch['status']}　版本策略：{batch['source_version_policy']}　"
             f"机器预核验：{'开' if batch['auto_review'] else '关'}",
             f"- 预算快照：{json.dumps(json.loads(batch['budget_snapshot'] or '{}'), ensure_ascii=False)}",
             "",
             "## 三栏汇总", "",
             "| 状态 | 件数 | 预览题数 | 入库题数 | 跳过题数 |",
             "|---|---|---|---|---|"]
    by_status = {row['status']: row['n'] for row in counts}
    lines.append(f"- 成功 {by_status.get('imported', 0)} 件　"
                 f"跳过 {by_status.get('skipped', 0)} 件　"
                 f"失败 {by_status.get('failed', 0)} 件　"
                 f"未跑 {by_status.get('pending', 0) + by_status.get('running', 0)} 件")
    for row in counts:
        lines.append(f"| {row['status']} | {row['n']} | {row['preview'] or 0} "
                     f"| {row['imported'] or 0} | {row['skipped'] or 0} |")
    lines += ["", "## 跳过原因分布", ""]
    for row in by_code:
        lines.append(f"- `{row['skip_code']}`：{row['n']} 件")
    lines += ["", "## 待补答案", "",
              f"共 {len(answers)} 行被逐行门禁挡下，明细见 `待补答案.csv`"
              "（原因码与台账 `row_skip_codes` 同源，不是另一次判断）。",
              "", "## 题号标记数与切块数不一致", ""]
    if mismatches:
        lines.append("| 文件 | 字面题号标记 | 产品切块 |")
        lines.append("|---|---|---|")
        for row in mismatches:
            lines.append(f"| {row['rel_path']} | {row['numbering_markers']} | {row['split_blocks']} |")
        lines += ["", "该清单只用于定位需要人工确认排版的原件，不改变任何导入判据。"]
    else:
        lines.append("无不一致件。")

    (out / '批次汇总.md').write_text("\n".join(lines) + "\n", encoding="utf-8")
    with (out / '待补答案.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['文件', '题号', '题干', '原因', '说明'])
        writer.writeheader()
        writer.writerows(answers)
    print(f"批次 {args.batch}：件数 {sum(row['n'] for row in counts)}，"
          f"待补答案 {len(answers)} 行，计数器不一致 {len(mismatches)} 件 → {out}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
