"""随机抽题导出 PDF，并自动检查本轮修过的版式问题是否复发。

用法： python tools/_probe_random_paper.py [--papers 5] [--size 8] [--seed 1]
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402

from app.services.exporters.paper_pdf_exporter import PaperPdfExporter  # noqa: E402
from app.services.exporters.paper_geometry import PDF_PAPER  # noqa: E402

DB = ROOT / "data" / "question_bank.db"
MARGIN = PDF_PAPER.margin_left
INDENT = 10.5 * 2
BODY_LEFT = MARGIN + INDENT
LEADING = 18.5
CENTERED_HINTS = ("总分", "准考证", "参考答案", "第 ", "页 共")
SKIP_PREFIX = ("一、", "二、", "三、", "四、", "五、")


def load_questions(connection, size: int, rng: random.Random):
    rows = connection.execute(
        "SELECT id, content, options, images, answer, explanation, type FROM questions"
    ).fetchall()
    with_image = [row for row in rows if row[3] and row[3] not in ("[]", "null")]
    others = [row for row in rows if row not in with_image]
    picked = []
    # 一半带图、一半随机，保证覆盖图注与图片排版
    picked.extend(rng.sample(with_image, min(size // 2, len(with_image))))
    picked.extend(rng.sample(others, min(size - len(picked), len(others))))
    questions = []
    for qid, content, options, images, answer, explanation, qtype in picked:
        questions.append({
            "id": qid, "content": content, "options": json.loads(options or "[]"),
            "images": json.loads(images or "[]"), "answer": answer,
            "explanation": explanation, "type": qtype, "score": rng.choice([3, 3, 4, 5]),
        })
    rng.shuffle(questions)
    return questions


def analyze(pdf_bytes: bytes, name: str) -> list[str]:
    problems = []
    document = fitz.open(stream=pdf_bytes, filetype="pdf")
    bottom = PDF_PAPER.page_height - PDF_PAPER.margin_bottom

    answer_mode = False
    for page_index, page in enumerate(document, start=1):
        if "参考答案" in page.get_text():
            answer_mode = True
        lines = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                text = "".join(s["text"] for s in line["spans"]).strip()
                if text:
                    lines.append((round(line["bbox"][0], 1), round(line["bbox"][1], 1),
                                  round(line["bbox"][2], 1), text))
        lines.sort(key=lambda item: item[1])
        images = []
        for image in page.get_images(full=True):
            images.extend(page.get_image_rects(image[0]))

        # 1) 题号顶格 / 2) 其余不得顶格（答案区不适用：它按正文原样排）
        for x0, y0, x1, text in ([] if answer_mode else lines):
            if any(hint in text for hint in CENTERED_HINTS):
                continue
            if abs(x0 - MARGIN) < 0.8:
                if text[0].isdigit() and "." in text[:4]:
                    continue
                if text.startswith(SKIP_PREFIX):
                    continue
                problems.append(f"[顶格] p{page_index} x={x0} {text[:26]}")
            elif x0 < BODY_LEFT - 2 and abs(x0 - MARGIN) >= 0.8:
                problems.append(f"[缩进异常] p{page_index} x={x0} {text[:26]}")

        # 3) 图注必须在图正下方且居中
        captions = [item for item in lines if "题图" in item[3]]
        for x0, y0, x1, text in captions:
            center = (x0 + x1) / 2
            candidates = [r for r in images if r.y1 <= y0 + 2 and 0 < y0 - r.y1 < 40]
            if not candidates:
                problems.append(f"[图注无图] p{page_index} {text} y={y0}")
                continue
            figure = max(candidates, key=lambda r: r.width * r.height)
            figure_center = (figure.x0 + figure.x1) / 2
            if abs(center - figure_center) > 6:
                problems.append(f"[图注偏心] p{page_index} {text} 注中心 {center:.1f} 图中心 {figure_center:.1f}")

        # 4) 行距：不得出现比基准更紧的行
        # 只看相邻两行的间距，并跳过图注行（图注是 9pt/14pt，本来就更紧）
        pairs = [(a, b) for a, b in zip(lines, lines[1:]) if "题图" not in a[3]]
        gaps = [round(b[1] - a[1], 1) for a, b in pairs if 5 < b[1] - a[1] < 60]
        tight = [] if answer_mode else [gap for gap in gaps if gap < LEADING - 1.5]
        if tight:
            problems.append(f"[行距过紧] p{page_index} {sorted(set(tight))[:4]}")

        # 5) 区间不得被拆行：行尾出现「…≤」而下一行以数字开头
        for (x0, y0, x1, text), (_x0, y1, _x1, nxt) in zip(lines, lines[1:]):
            # 在「=」后换行是数学排版惯例，只把 ≤/≥ 后断行视为缺陷
            if text.rstrip().endswith(("≤", "≥")) and nxt[:1].isdigit():
                problems.append(f"[区间断行] p{page_index} {text[-12:]} | {nxt[:12]}")

        # 6) 图片不得越出版心
        for rect in images:
            if rect.x0 < MARGIN - 2 or rect.x1 > PDF_PAPER.page_width - PDF_PAPER.margin_right + 2:
                problems.append(f"[图片越界] p{page_index} x={rect.x0:.1f}-{rect.x1:.1f}")
            if rect.y1 > bottom + 4:
                problems.append(f"[图片越界] p{page_index} y1={rect.y1:.1f}")

        # 7) 页脚页码：第 X 页 共 Y 页
        footer = [item[3] for item in lines if "页 共" in item[3]]
        if not footer:
            problems.append(f"[缺页码] p{page_index}")
        elif f"第 {page_index} 页" not in footer[0]:
            problems.append(f"[页码错] p{page_index} {footer[0]}")

        # 8) 正文不得越过版心底
        over = [item[3] for item in lines if item[1] > bottom + 6 and "页 共" not in item[3]]
        if over:
            problems.append(f"[越过版心底] p{page_index} {over[0][:20]}")

        # 9) 非末页不得留大片空白
        if page_index < document.page_count:
            ys_ink = [item[1] for item in lines] + [r.y1 for r in images]
            low = max(ys_ink) if ys_ink else 0
            if bottom - low > 130:
                problems.append(f"[页尾留白] p{page_index} 空白 {bottom - low:.0f}pt")

    document.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--papers", type=int, default=5)
    parser.add_argument("--size", type=int, default=8)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--scale", default="medium", choices=("small", "medium", "large"))
    args = parser.parse_args()

    rng = random.Random(args.seed)
    connection = sqlite3.connect("file:" + str(DB) + "?mode=ro", uri=True)
    total_problems = 0
    for index in range(1, args.papers + 1):
        questions = load_questions(connection, args.size, rng)
        paper = types.SimpleNamespace(
            title="随机验卷 %d" % index,
            total_score=sum(float(q["score"]) for q in questions),
            time_limit_minutes=45,
        )
        data = PaperPdfExporter().export(paper, questions, include_answers=True,
                                         watermark=False, username="probe",
                                         image_scale=args.scale).getvalue()
        path = ROOT.parent / "tmp" / ("random-paper-%s-%d.pdf" % (args.scale, index))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        problems = analyze(data, paper.title)
        total_problems += len(problems)
        ids = [q["id"] for q in questions]
        print("== 试卷 %d == 题号 %s -> %s" % (index, ids, path.name))
        if problems:
            for item in problems[:10]:
                print("   ", item)
        else:
            print("    所有检查通过")
    connection.close()
    print("\n合计问题 %d 条" % total_problems)
    return 0 if total_problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())