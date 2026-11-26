"""批次计划器：文件名族键与来源版本策略（P3 Task 2）。

文件名与目录名逐字取自语料真实条目（原卷版 267 / 解析版 260 / 教师版 37 / 学生版 1，
同族成对 261 组），策略语义按 spec §4.3：绝不双份都入，族内只有一个版本时不得整件丢弃。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.services.import_batch.planner import (
    VERSION_PATTERNS, PlannedItem, plan_batch, version_of,
)

DOCX = b"PK\x03\x04" + b"\0" * 80
PDF = b"%PDF-1.7\n" + b"\0" * 80
DOC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 80


def _write(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _corpus(tmp_path, names):
    root = tmp_path / "corpus"
    for name in names:
        suffix = Path(name).suffix.lower()
        base = {".docx": DOCX, ".pdf": PDF, ".doc": DOC}[suffix]
        # 真实语料里不会有两份逐字节相同的原件：把名字并进正文，
        # 否则计划器的"同字节聚合"（复审 I-5）会在夹具里误命中。
        _write(root, name, base + name.encode('utf-8'))
    return root


def _decisions(root, policy="analysis_only", patterns=("*.docx", "*.pdf", "*.doc")):
    items = plan_batch(root, patterns=patterns, source_version_policy=policy)
    return {item.rel_path: item for item in items}


PAPER = "培优专题/专题12.3 全等三角形的九大经典模型（人教版）（原卷版）.docx"
ANALYSIS = "培优专题/专题12.3 全等三角形的九大经典模型（人教版）（解析版）.docx"
TEACHER = "同步讲义/第01讲 反比例函数的图像-【教师版】2024年九下数学同步精品讲义（人教版）.docx"
STUDENT = "同步讲义/第01讲 反比例函数的图像-【学生版】2024年九下数学同步精品讲义（人教版）.docx"


def test_analysis_only_keeps_analysis_and_skips_paper(tmp_path):
    root = _corpus(tmp_path, [PAPER, ANALYSIS])
    decisions = _decisions(root)
    assert decisions[ANALYSIS].policy_decision == "include"
    assert decisions[PAPER].policy_decision == "skip_version"


def test_paper_only_alone_is_still_included(tmp_path):
    """族内只有原卷版：它是唯一来源，答案缺失由逐行台账处理，不得整件丢弃。"""
    root = _corpus(tmp_path, [PAPER])
    assert _decisions(root)[PAPER].policy_decision == "include"


def test_teacher_and_student_pair_prefers_teacher(tmp_path):
    root = _corpus(tmp_path, [TEACHER, STUDENT])
    decisions = _decisions(root)
    assert decisions[TEACHER].policy_decision == "include"
    assert decisions[STUDENT].policy_decision == "skip_version"


def test_family_key_ignores_version_and_edition_suffixes():
    assert version_of(PAPER) == "paper"
    assert version_of(ANALYSIS) == "analysis"
    assert version_of(TEACHER) == "analysis"
    assert version_of("课堂练习/第15讲 实际问题与一元一次方程（一）知识讲解.doc") is None
    assert set(VERSION_PATTERNS) == {"analysis", "paper"}


def test_unknown_container_is_skipped_not_planned(tmp_path):
    """用户已决定 .doc 不纳入 P3：只记 skip_container，不进执行队列也不报错。"""
    root = _corpus(tmp_path, ["课堂练习/知识讲解.doc", ANALYSIS])
    decisions = _decisions(root)
    assert decisions["课堂练习/知识讲解.doc"].policy_decision == "skip_container"
    assert decisions[ANALYSIS].policy_decision == "include"


def test_corrupt_container_magic_is_skipped_not_planned(tmp_path):
    root = tmp_path / "corpus"
    _write(root, "培优专题/坏包.docx", b"not-a-zip-at-all" * 8)
    decisions = _decisions(root)
    assert decisions["培优专题/坏包.docx"].policy_decision == "skip_container"


def test_pair_merge_marks_pair_target_and_names_the_partner(tmp_path):
    root = _corpus(tmp_path, [PAPER, ANALYSIS])
    decisions = _decisions(root, policy="pair_merge")
    assert decisions[ANALYSIS].policy_decision == "include"
    assert decisions[ANALYSIS].paired_with is None
    assert decisions[PAPER].policy_decision == "pair_target"
    assert decisions[PAPER].paired_with == ANALYSIS


def test_same_directory_different_topic_are_both_kept(tmp_path):
    other = "培优专题/专题15.4 分式方程的实际应用（人教版）（原卷版）.docx"
    root = _corpus(tmp_path, [PAPER, ANALYSIS, other])
    decisions = _decisions(root)
    assert decisions[other].policy_decision == "include", "不同专题不得被误判为同族"


def test_files_without_version_markers_are_planned(tmp_path):
    """语料多数文件没有版本标记（真实件：《三角形》全章复习与巩固—知识讲解（基础）.docx）。
    它们是唯一来源，必须 include —— 早先版本只遍历 analysis/paper，把它们漏成了 KeyError。"""
    plain = "课堂练习/数学八上/第4讲 《三角形》全章复习与巩固(基础)/《三角形》全章复习与巩固—知识讲解（基础）.docx"
    root = _corpus(tmp_path, [plain])
    assert _decisions(root)[plain].policy_decision == "include"


def test_plain_member_shares_family_with_both_versions(tmp_path):
    """同一族键下三种成员并存：无标记件与解析版都保留，原卷版让位。"""
    plain = "培优专题/专题12.3 全等三角形的九大经典模型（人教版）.docx"
    root = _corpus(tmp_path, [plain, PAPER, ANALYSIS])
    decisions = _decisions(root)
    assert decisions[plain].policy_decision == "include"
    assert decisions[ANALYSIS].policy_decision == "include"
    assert decisions[PAPER].policy_decision == "skip_version"


def test_patterns_filter_what_is_planned(tmp_path):
    root = _corpus(tmp_path, [ANALYSIS, "培优专题/扫描卷.pdf"])
    only_docx = plan_batch(root, patterns=("*.docx",), source_version_policy="analysis_only")
    assert [item.rel_path for item in only_docx] == [ANALYSIS]


def test_items_are_sorted_with_digest_size_and_container(tmp_path):
    root = _corpus(tmp_path, [PAPER, ANALYSIS])
    items = plan_batch(root, patterns=("*.docx",), source_version_policy="analysis_only")
    assert [item.rel_path for item in items] == sorted([item.rel_path for item in items])
    for item in items:
        assert len(item.sha256) == 64 and item.size_bytes > 0 and item.container == "docx"
        assert Path(item.abs_path).as_posix().endswith(item.rel_path)
        assert Path(item.abs_path).is_file()


def test_policy_default_is_analysis_only(tmp_path):
    root = _corpus(tmp_path, [PAPER, ANALYSIS])
    items = plan_batch(root, patterns=("*.docx",))
    assert {item.policy_decision for item in items} == {"include", "skip_version"}


def test_unknown_policy_is_rejected(tmp_path):
    root = _corpus(tmp_path, [ANALYSIS])
    with pytest.raises(ValueError, match="source_version_policy"):
        plan_batch(root, patterns=("*.docx",), source_version_policy="both")


AUDIT_CHILD = r'''
import sys, json
bad = []
def hook(event, args):
    if event in ("sqlite3.connect", "pymysql.connect"):
        bad.append("connect:" + str(args[0])[:80])
    elif event == "import":
        name = str(args[0])
        if name.split(".")[0] in {"sqlalchemy", "httpx", "alembic", "aiosqlite"}:
            bad.append("import:" + name)
    elif event == "open":
        try:
            path, mode = str(args[0]), str(args[1])
        except Exception:
            path, mode = "", ""
        if any(c in mode for c in "wax+") and path.startswith(sys.argv[1]):
            bad.append("write:" + path[:120])
sys.addaudithook(hook)
sys.path.insert(0, json.loads(sys.argv[3]))
from app.services.import_batch.planner import plan_batch
items = plan_batch(__import__("pathlib").Path(sys.argv[1]),
                   patterns=("*",), source_version_policy="analysis_only")
print("ITEMS=" + str(len(items)))
print("BAD=" + json.dumps(sorted(set(bad))))
'''


def test_planner_is_read_only_on_the_corpus(tmp_path):
    """只读承诺用审计钩子钉住：不连库、不 import ORM、不写语料目录。"""
    root = _corpus(tmp_path, [PAPER, ANALYSIS, "课堂练习/知识讲解.doc"])
    backend = str(Path(__file__).resolve().parents[1])
    child = tmp_path / "audit_child.py"
    child.write_text(AUDIT_CHILD, encoding="utf-8")
    result = subprocess.run([sys.executable, str(child), str(root), str(tmp_path),
                             json.dumps(backend)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            cwd=backend, timeout=300)
    assert result.returncode == 0, result.stderr[-500:]
    assert "ITEMS=3" in result.stdout, result.stdout[-300:]
    line = next((l for l in result.stdout.splitlines() if l.startswith("BAD=")), None)
    assert line is not None, result.stdout[-300:] + result.stderr[-300:]
    assert json.loads(line[4:]) == [], line
