"""批次报告工具：三栏汇总、待补答案清单、计数器不一致清单（P3 Task 8）。

工具对库只读（`mode=ro`），不写语料、不启动服务；审计钩子测试钉住这一点。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from app.api import imports as api
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

BACKEND = Path(__file__).resolve().parents[1]
TOOL = BACKEND / 'tools' / 'report_import_batch.py'

A1 = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def reported(batch_env):
    """跑一个真批次，返回 (maker, db路径, batch_id, out目录)。"""
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (A1, PAPER)})
    questions = two_choice_questions() + [
        {"type": 5, "difficulty": 3, "content_full": "没有答案的填空____。",
         "options": None, "answer": "", "explanation": None},
    ]
    stub_extraction(monkeypatch, {A1: questions, PAPER: questions})
    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id='r' * 32)
    await worker.run_batch(batch.id, generation='g' * 32)
    return maker, batch.id, Path(str(maker.kw['bind'].url.database)), corpus


def _run_tool(db_path, batch_id, out):
    return subprocess.run([sys.executable, '-X', 'utf8', str(TOOL), '--batch', batch_id,
                           '--out', str(out), '--db', str(db_path)],
                          capture_output=True, text=True, encoding='utf-8', errors='replace',
                          cwd=str(BACKEND), timeout=300)


async def test_report_emits_three_columns_and_skip_codes(reported, tmp_path):
    _maker, batch_id, db_path, _corpus = reported
    out = tmp_path / '报告'
    result = _run_tool(db_path, batch_id, out)
    assert result.returncode == 0, result.stderr[-500:]
    text = (out / '批次汇总.md').read_text(encoding='utf-8')
    assert '成功' in text and '跳过' in text and '失败' in text
    assert 'version_policy' in text
    assert '待补答案' in text


async def test_unknown_answer_csv_lists_file_and_row(reported, tmp_path):
    _maker, batch_id, db_path, _corpus = reported
    out = tmp_path / '报告'
    assert _run_tool(db_path, batch_id, out).returncode == 0
    rows = list((out / '待补答案.csv').read_text(encoding='utf-8-sig').splitlines())
    assert rows[0].startswith('文件,')
    body = [row for row in rows[1:] if row.strip()]
    assert any(A1 in row for row in body), rows
    assert any('没有答案的填空' in row for row in body) or any('会话已过期' in row for row in body)


async def test_marker_mismatch_list_is_separate_section(reported, tmp_path):
    _maker, batch_id, db_path, _corpus = reported
    out = tmp_path / '报告'
    assert _run_tool(db_path, batch_id, out).returncode == 0
    text = (out / '批次汇总.md').read_text(encoding='utf-8')
    assert '## 题号标记数与切块数不一致' in text


async def test_tool_refuses_unknown_batch_id(reported, tmp_path):
    _maker, _batch_id, db_path, _corpus = reported
    out = tmp_path / '报告'
    result = _run_tool(db_path, 'f' * 32, out)
    assert result.returncode == 3
    assert '批次不存在' in (result.stdout + result.stderr)


AUDIT_CHILD = r'''
import sys, json
DB, OUT, BATCH, TOOL = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
bad = []
def hook(event, args):
    if event == "open":
        try:
            path, mode = str(args[0]), str(args[1])
        except Exception:
            path, mode = "", ""
        if any(c in mode for c in "wax+") and not path.startswith(OUT):
            bad.append("write-outside-out:" + path[:120])
    elif event == "sqlite3.connect":
        target = str(args[0])
        if "mode=ro" not in target:
            bad.append("db-not-readonly:" + target[:120])
sys.addaudithook(hook)
import runpy
sys.argv = [TOOL, "--batch", BATCH, "--out", OUT, "--db", DB]
try:
    runpy.run_path(TOOL, run_name="__main__")
except SystemExit as exc:
    code = exc.code or 0
else:
    code = 0
print("CODE=" + str(code))
print("BAD=" + json.dumps(sorted(set(bad))))
'''


async def test_tool_is_read_only_on_the_database(reported, tmp_path):
    _maker, batch_id, db_path, _corpus = reported
    out = tmp_path / '报告'
    out.mkdir()
    child = tmp_path / 'audit_child.py'
    child.write_text(AUDIT_CHILD, encoding='utf-8')
    result = subprocess.run([sys.executable, '-X', 'utf8', str(child), str(db_path), str(out),
                             batch_id, str(TOOL)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            cwd=str(BACKEND), timeout=300)
    assert result.returncode == 0, result.stderr[-500:]
    line = next((l for l in result.stdout.splitlines() if l.startswith('BAD=')), None)
    assert line is not None, result.stdout[-400:] + result.stderr[-400:]
    assert json.loads(line[4:]) == [], line
    assert 'CODE=0' in result.stdout
