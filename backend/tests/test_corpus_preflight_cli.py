"""预检 CLI 回归：退出码、三份报告、抽样确定性、只读自证（P1 Task 6）。"""
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
TOOL = BACKEND / "tools" / "inspect_import_corpus.py"

DOC_XML = (
    '<?xml version="1.0"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    '<w:p><w:r><w:t>1、求 x+1=3 的值。</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>答案：B</w:t></w:r></w:p>'
    '</w:body></w:document>'
).encode("utf-8")

CIRCLED_XML = (
    '<?xml version="1.0"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    '<w:p><w:r><w:t>①计算 1+1。</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>②计算 2+2。</w:t></w:r></w:p>'
    '</w:body></w:document>'
).encode("utf-8")


def _docx(path: Path, xml: bytes = DOC_XML) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/media/pic1.png", b"\x89PNG" + b"\0" * 40)
    return path


def _ole_doc(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 200)
    return path


def _pptx(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")
    return path


def _corpus(tmp_path: Path) -> Path:
    corpus = tmp_path / "corpus"
    for index in range(1, 7):
        _docx(corpus / "培优专题" / f"专题{index}.docx")
    for index in range(1, 4):
        _ole_doc(corpus / "课堂练习" / f"练习{index}.doc")
    _pptx(corpus / "杂项" / "课件.pptx")
    return corpus


def _run(corpus: Path, out: Path, *extra: str) -> subprocess.CompletedProcess:
    import os

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(TOOL),
                           "--corpus", str(corpus), "--out", str(out), *extra],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=300)


def test_cli_writes_three_reports(tmp_path):
    corpus, out = _corpus(tmp_path), tmp_path / "out"
    result = _run(corpus, out)
    assert result.returncode == 0, result.stderr[-400:]
    assert (out / "report.jsonl").is_file()
    assert (out / "report.md").is_file()
    assert (out / "整改清单.md").is_file()


def test_cli_missing_corpus_exits_2(tmp_path):
    result = _run(tmp_path / "nope", tmp_path / "out")
    assert result.returncode == 2


def test_cli_existing_report_requires_overwrite(tmp_path):
    corpus, out = _corpus(tmp_path), tmp_path / "out"
    assert _run(corpus, out).returncode == 0
    assert _run(corpus, out).returncode == 3
    assert _run(corpus, out, "--overwrite").returncode == 0


def test_cli_sample_is_stratified_and_deterministic(tmp_path):
    corpus = _corpus(tmp_path)
    runs = []
    for tag in ("a", "b"):
        out = tmp_path / f"out-{tag}"
        assert _run(corpus, out, "--sample", "4", "--seed", "20261110").returncode == 0
        runs.append([json.loads(line)["rel"] for line in (out / "report.jsonl").read_text(encoding="utf-8").splitlines()])
    assert runs[0] == runs[1] and len(runs[0]) == 4
    assert any(rel.endswith(".doc") for rel in runs[0])   # 分层必须覆盖旧 DOC 与 DOCX 两类
    assert any(rel.endswith(".docx") for rel in runs[0])


def test_cli_leaves_corpus_bytes_unchanged(tmp_path):
    corpus = _corpus(tmp_path)
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in corpus.rglob("*") if p.is_file()}
    assert _run(corpus, tmp_path / "out").returncode == 0
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in corpus.rglob("*") if p.is_file()}
    assert before == after
    assert list(before) == list(after)


def test_cli_reports_zero_unclassified(tmp_path):
    corpus, out = _corpus(tmp_path), tmp_path / "out"
    assert _run(corpus, out).returncode == 0
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "未分类：0" in text
    rows = [json.loads(line) for line in (out / "report.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {row["container"] for row in rows} == {"docx", "doc", "pptx"}
    assert all(row["category"] in {"auto", "budget", "structure", "legacy", "unsupported"} for row in rows)


def test_cli_source_stays_database_free():
    text = TOOL.read_text(encoding="utf-8")
    assert "app.database" not in text
    assert "sqlalchemy" not in text
    assert "llm_client" not in text


def test_product_rejected_docx_is_structure_not_unsupported(tmp_path):
    corpus = tmp_path / "corpus"
    _docx(corpus / "培优专题" / "圈号歧义.docx", CIRCLED_XML)
    out = tmp_path / "out"
    assert _run(corpus, out).returncode == 0
    row = json.loads((out / "report.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["container"] == "docx"
    assert row["category"] == "structure", row
    assert "带圈编号" in row["reason"]
    assert row["error"] is None
    assert any("【题目N】" in item for item in row["advice"])


def test_broken_zip_docx_stays_unsupported(tmp_path):
    corpus = tmp_path / "corpus"
    bad = corpus / "培优专题" / "坏包.docx"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"PK\x03\x04" + b"\0" * 80)      # 魔数对但不是合法 zip
    out = tmp_path / "out"
    assert _run(corpus, out).returncode == 0
    row = json.loads((out / "report.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["category"] == "unsupported" and row["error"]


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
argv = ["--corpus", sys.argv[1], "--out", sys.argv[2], "--overwrite"]
import runpy
sys.argv = ["__TOOL__"] + argv
try:
    runpy.run_path("__TOOL__", run_name="__main__")
except SystemExit as exc:
    code = exc.code
else:
    code = 0
print("BAD=" + json.dumps(sorted(set(bad))))
print("CODE=" + str(code))
'''


def test_child_process_never_opens_database_or_writes_corpus(tmp_path):
    """I-7：只读承诺要用审计钩子钉住，而不是 grep 源码字符串。"""
    corpus = _corpus(tmp_path)
    out = tmp_path / "out"
    child = tmp_path / "audit_child.py"
    child.write_text(AUDIT_CHILD.replace("__TOOL__", json.dumps(str(TOOL))[1:-1]), encoding="utf-8")
    result = subprocess.run([sys.executable, str(child), str(corpus), str(out)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            cwd=str(TOOL.parent), timeout=300)
    assert result.returncode == 0, result.stderr[-400:]
    line = next((l for l in result.stdout.splitlines() if l.startswith("BAD=")), None)
    assert line is not None, result.stdout[-400:] + result.stderr[-300:]
    assert json.loads(line[len("BAD="):]) == [], line


def test_convert_legacy_reports_verification_tiers(tmp_path):
    """I-4：报告必须按是否转换给出三档口径，不能硬编码“旧 DOC 未核验”。"""
    corpus = _corpus(tmp_path)
    out = tmp_path / "out"
    assert _run(corpus, out, "--convert-legacy").returncode == 0
    text = (out / "report.md").read_text(encoding="utf-8")
    assert "DOCX 原生已核验" in text and "DOC 转换后已核验" in text and "DOC 未核验" in text
    assert "未核验 0" not in text or "DOC 未核验 0" in text


def test_convert_legacy_leaves_corpus_bytes_unchanged(tmp_path):
    """I-7：唯一会拷贝语料进临时目录的分支也必须保持语料不变。"""
    corpus = _corpus(tmp_path)
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in corpus.rglob("*") if p.is_file()}
    assert _run(corpus, tmp_path / "out", "--convert-legacy").returncode == 0
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in corpus.rglob("*") if p.is_file()}
    assert before == after


def test_jsonl_columns_include_probe_dimensions(tmp_path):
    """I-7：spec §4.1 要求逐件给 WMF/OLE 计数，jsonl 必须带这些列。

    max_images 不钉死数字：Task 7 把默认值从 100 批到 512，钉死的那行当时就变成一条
    假断言（它测的是某个配置快照，不是列的存在与同源）。现在钉的是「报告里的上限必须
    等于产品当前生效的上限」，并顺带钉住批准值本身。
    """
    from app.config import settings

    corpus = _corpus(tmp_path)
    out = tmp_path / "out"
    assert _run(corpus, out).returncode == 0
    row = json.loads((out / "report.jsonl").read_text(encoding="utf-8").splitlines()[0])
    for key in ("metafile", "embeddings", "mtef_objects", "pages", "limits"):
        assert key in row, (key, list(row))
    assert row["limits"]["max_images"] == settings.SMART_DOC_MAX_IMAGES == 512


def test_sample_limits_deep_inspection_count(tmp_path):
    """--sample 必须先选样再深剖，否则抽样失去意义（旧 DOC 会被全量转换）。"""
    corpus = _corpus(tmp_path)                       # 7 份 docx + 3 份 doc + 1 份 pptx = 10
    out = tmp_path / "out"
    result = _run(corpus, out, "--sample", "3", "--seed", "20261110")
    assert result.returncode == 0, result.stderr[-400:]
    assert "深剖 3/10" in result.stdout, result.stdout[-400:]
    rows = [json.loads(line) for line in (out / "report.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3
