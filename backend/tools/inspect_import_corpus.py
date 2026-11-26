"""学科语料只读预检 CLI。

只读：不建数据库连接、不写业务数据、不改语料、不调外部 AI。
用法：python tools/inspect_import_corpus.py --corpus DIR --out DIR
      [--limit N] [--sample N] [--seed N] [--convert-legacy] [--overwrite]

退出码：0 成功；2 语料目录不存在；3 输出已存在且未 --overwrite 或不可写；4 出现未分类容器。
"""
from __future__ import annotations

import argparse
import random
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402
from app.services import corpus_preflight as preflight  # noqa: E402
from app.services.corpus_preflight import (  # noqa: E402
    Category,
    CorpusEntry,
    PreflightLimits,
    advice_for,
    classify_container,
    classify_docx,
    classify_legacy,
    classify_pdf,
    file_digest,
    probe_docx,
    merge_upload_budget,
    render_fix_list,
    render_markdown,
    summarize,
    write_jsonl,
)

PROGRESS_EVERY = 150


def _top_directory(rel: str) -> str:
    parts = Path(rel).parts
    return parts[0] if len(parts) > 1 else "."


def inspect_file(path: Path, corpus: Path, limits: PreflightLimits, *,
                 convert_legacy: bool = False) -> CorpusEntry:
    """按容器分派剖析，任何单件失败都不中断整批。"""
    rel = path.relative_to(corpus).as_posix()
    size = path.stat().st_size
    error = None
    container, _consistent = classify_container(path)
    try:
        if container == "docx":
            probe = probe_docx(path)
            category = classify_docx(probe, limits)
        elif container == "doc":
            probe = None
            if convert_legacy:
                from app.services.office_conversion import converted_docx

                try:
                    with converted_docx(path) as converted:
                        probe = probe_docx(Path(converted))
                except Exception as exc:  # 转换失败保留 legacy 并记录原因
                    error = f"{type(exc).__name__}: {exc}"
                    probe = None
            category = classify_legacy(path, limits, converted_probe=probe)
        elif container == "pdf":
            probe = None
            category = classify_pdf(path, limits)
        else:
            probe = None
            category = Category("unsupported", f"容器 {container} 不属于导入支持格式",
                                None, None, "missing", ())
        if size > limits.max_upload_bytes and category.value in ("auto", "structure", "budget"):
            category = merge_upload_budget(category, size=size, limits=limits)
    except Exception as exc:  # 剖析异常计入 unsupported 并保留原因，不让整批中断
        probe = None
        category = Category("unsupported", f"剖析失败：{type(exc).__name__}", None, None, "missing", ())
        error = f"{type(exc).__name__}: {exc}"

    return CorpusEntry(rel=rel, sha256=file_digest(path), size=size, container=container,
                       category=category, probe=probe, advice=tuple(advice_for(category, probe, path, limits)),
                       error=error)


@dataclass(frozen=True)
class LightFile:
    """轻剖析结果：只用魔数与相对路径，供选样分层使用。"""

    path: Path
    rel: str
    container: str


def select_sample(items, n: int, seed: int):
    """按 容器 × 顶层目录 分层抽样；同种子结果完全一致。"""
    if n >= len(items):
        return list(items)
    strata: dict[str, list] = {}
    for item in items:
        key = f"{item.container}:{_top_directory(item.rel)}"
        strata.setdefault(key, []).append(item)
    for key in sorted(strata):
        random.Random(f"{seed}:{key}").shuffle(strata[key])

    picked = []
    order = sorted(strata)
    while len(picked) < n:
        progressed = False
        for key in order:
            if strata[key]:
                picked.append(strata[key].pop(0))
                progressed = True
                if len(picked) >= n:
                    break
        if not progressed:
            break
    return sorted(picked, key=lambda item: item.rel)


def light_scan(files: list[Path], corpus: Path) -> list[LightFile]:
    """只做魔数识别，成本是一个 8 字节读，不解压不摘要。"""
    return [LightFile(path=path, rel=path.relative_to(corpus).as_posix(),
                      container=classify_container(path)[0]) for path in files]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="学科语料只读预检")
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--sample", type=int, default=0)
    parser.add_argument("--seed", type=int, default=20261110)
    parser.add_argument("--convert-legacy", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)

    corpus = Path(args.corpus)
    if not corpus.is_dir():
        print(f"语料目录不存在：{corpus}", file=sys.stderr)
        return 2

    out = Path(args.out)
    jsonl = out / "report.jsonl"
    if jsonl.exists() and not args.overwrite:
        print(f"报告已存在，需 --overwrite 才能覆盖：{jsonl}", file=sys.stderr)
        return 3
    try:
        out.mkdir(parents=True, exist_ok=True)
        probe_target = out / ".write-probe"
        probe_target.write_text("ok", encoding="utf-8")
        probe_target.unlink()
    except OSError as exc:
        print(f"输出目录不可写：{out}（{exc}）", file=sys.stderr)
        return 3

    limits = PreflightLimits.from_settings(settings)
    print("Preflight scope: " + ", ".join((
        f"corpus={corpus}", f"out={out}",
        f"max_images={limits.max_images}", f"max_pages={limits.max_pages}",
        f"max_upload_mb={limits.max_upload_bytes // 2**20}",
        f"max_session_mb={limits.max_session_bytes // 2**20}",
        f"convert_legacy={args.convert_legacy}",
    )))

    files = sorted((p for p in corpus.rglob("*") if p.is_file()),
                   key=lambda p: p.relative_to(corpus).as_posix())
    if args.limit:
        files = files[: args.limit]

    # 先轻扫描选样，再对选中件深剖：避免 --sample 退化成全量转换。
    light = light_scan(files, corpus)
    targets = select_sample(light, args.sample, args.seed) if args.sample else light
    print(f"深剖 {len(targets)}/{len(files)}")

    entries: list[CorpusEntry] = []
    for index, item in enumerate(targets, 1):
        entries.append(inspect_file(item.path, corpus, limits, convert_legacy=args.convert_legacy))
        if index % PROGRESS_EVERY == 0:
            print(f"  …{index}/{len(targets)} 已深剖", flush=True)

    summary = summarize(entries)
    write_jsonl(entries, jsonl, overwrite=True, limits=limits)
    (out / "report.md").write_text(render_markdown(entries, summary, corpus, limits=limits), encoding="utf-8")
    (out / "整改清单.md").write_text(render_fix_list(entries, corpus), encoding="utf-8")

    print("=== 预检汇总 ===")
    print(f"总数 {summary['total']} / 已核验 {summary['verified_total']} / 重复组 {summary['duplicate_groups']}")
    for value, count in sorted(summary["categories"].items(), key=lambda kv: -kv[1]):
        print(f"  {count:6}  {preflight.CATEGORY_LABELS.get(value, value)}")
    print(f"题数估计：按切块 {summary['questions_by_blocks']}，按题号期望 {summary['questions_by_expected']}")
    print(f"图片合计 {summary['media_total']}（单份最大 {summary['media_max']}）")

    if summary["uncategorized"]:
        print(f"存在未分类容器 {summary['uncategorized']} 份", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
