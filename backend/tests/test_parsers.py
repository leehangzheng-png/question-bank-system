"""导入解析器单元测试 — 覆盖 CSV/JSON/Word/Excel 四种格式与格式守卫。"""

import json
import sys
from pathlib import Path

import pytest

from app.exceptions import BadRequestError
from app.services.parsers.csv_parser import CsvParser
from app.services.parsers.excel_parser import ExcelParser
from app.services.parsers.json_parser import JsonParser
from app.services.parsers.word_parser import WordParser
from app.services.import_service import ImportService


# ============================================================
# CSV
# ============================================================

def _write(tmp_path: Path, name: str, text: str, encoding: str = "utf-8") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding=encoding)
    return p


CSV_HEADER = "题型,题目内容,选项,答案,解析,难度\n"


def test_csv_parse_basic(tmp_path):
    p = _write(tmp_path, "a.csv", CSV_HEADER + '单选题,1+1=?,1|2|3|4,2,因为,3\n')
    qs = CsvParser().parse(p)
    assert len(qs) == 1
    q = qs[0]
    assert q.type == 1
    assert q.content == "1+1=?"
    assert q.options == ["1", "2", "3", "4"]
    assert q.answer == "2"
    assert q.difficulty == 3


def test_csv_parse_gbk_encoding(tmp_path):
    p = _write(tmp_path, "gbk.csv", CSV_HEADER + '判断题,地球是圆的,,对,,\n', encoding="gbk")
    qs = CsvParser().parse(p)
    assert len(qs) == 1
    assert qs[0].type == 3


def test_csv_semicolon_delimiter_detection(tmp_path):
    p = _write(tmp_path, "semi.csv", "题型;题目内容;选项;答案\n单选题;2+2=?;3|4|5|6;4\n")
    qs = CsvParser().parse(p)
    assert len(qs) == 1
    assert qs[0].options == ["3", "4", "5", "6"]


def test_csv_options_pipes_do_not_override_comma_header(tmp_path):
    p = _write(
        tmp_path, "options.csv",
        'type,content,options,answer\n1,Which option?,'
        '"A|B|C|D|E|F|G|H",B\n',
    )
    qs = CsvParser().parse(p)
    assert len(qs) == 1
    assert qs[0].content == "Which option?"
    assert qs[0].options == list("ABCDEFGH")


def test_csv_quoted_newline_and_comma_keep_one_record(tmp_path):
    p = _write(
        tmp_path, "quoted.csv",
        'type,content,options,answer\n1,"First line, with comma\nsecond line",'
        '"A|B|C|D|E|F|G|H",B\n',
    )
    qs = CsvParser().parse(p)
    assert len(qs) == 1
    assert qs[0].content.replace("\r\n", "\n") == "First line, with comma\nsecond line"


def test_csv_explicit_delimiter_overrides_auto_guess(tmp_path):
    p = _write(
        tmp_path, "manual.csv",
        'type;content;options;answer\n1;Q?;"A,B,C,D,E,F,G,H,I,J";A\n',
    )
    qs = CsvParser(delimiter=";").parse(p)
    assert len(qs) == 1
    assert qs[0].content == "Q?"


def test_csv_explicit_encoding_does_not_fall_back(tmp_path):
    p = _write(tmp_path, "gbk.csv", CSV_HEADER + "单选题,题目,A|B,A,,\n", encoding="gbk")
    with pytest.raises(UnicodeDecodeError):
        CsvParser(encoding="utf-8").parse(p)


def test_csv_gb18030_manual_and_auto_decoding(tmp_path):
    p = _write(tmp_path, "gb18030.csv", CSV_HEADER + "简答题,𠮷字如何写,,𠮷,,\n", encoding="gb18030")
    assert CsvParser(encoding="gb18030").parse(p)[0].content == "𠮷字如何写"
    assert CsvParser().parse(p)[0].content == "𠮷字如何写"


def test_csv_diagnostics_keep_physical_start_lines(tmp_path):
    p = _write(
        tmp_path, "mixed.csv",
        'type,content,options,answer\n'
        '1,"first\nline",A|B,A\n'
        '1,,A|B,A\n'
        '1,valid,A|B,B,extra\n',
    )
    result = CsvParser().parse_with_diagnostics(p)
    assert [q.row_index for q in result.questions] == [2]
    assert [(e.row, e.reason) for e in result.errors] == [
        (4, "题目内容为空"),
        (5, "CSV 列数与表头不符"),
    ]


def test_csv_blank_physical_lines_do_not_shift_row_numbers(tmp_path):
    p = _write(
        tmp_path, "blank-lines.csv",
        "content,answer\n\nGood,A\n\n,B\n",
    )
    result = CsvParser().parse_with_diagnostics(p)
    assert [q.row_index for q in result.questions] == [3]
    assert [(e.row, e.reason) for e in result.errors] == [(5, "题目内容为空")]


def test_csv_multi_answer_split(tmp_path):
    p = _write(tmp_path, "multi.csv", CSV_HEADER + '多选题,选偶数,1|2|3|4,"2,4",,\n')
    qs = CsvParser().parse(p)
    assert qs[0].type == 2
    assert qs[0].answer == ["2", "4"]


def test_csv_latin1_garbage_no_longer_silently_decoded(tmp_path):
    """乱码字节不再被 latin-1 洗白，应报编码错误而非静默产出乱码题目。"""
    p = tmp_path / "bad.csv"
    p.write_bytes(b"\xff\xfe\x00B\x00a\x00d\x00")  # UTF-16 BOM 数据按 ANSI 读会失败
    with pytest.raises(ValueError):
        CsvParser().parse(p)


# ============================================================
# JSON
# ============================================================

def test_json_parse_array(tmp_path):
    p = _write(tmp_path, "a.json", json.dumps([
        {"type": 1, "content": "1+1=?", "options": ["1", "2"], "answer": "2"},
        {"type": 3, "content": "天是蓝的", "answer": True},
    ], ensure_ascii=False))
    qs = JsonParser().parse(p)
    assert len(qs) == 2
    assert qs[1].type == 3
    assert qs[1].answer is True


def test_json_parse_single_object(tmp_path):
    p = _write(tmp_path, "one.json", json.dumps(
        {"type": 4, "content": "首都是____", "answer": "北京"}, ensure_ascii=False))
    qs = JsonParser().parse(p)
    assert len(qs) == 1
    assert qs[0].answer == "北京"


def test_json_parse_jsonl(tmp_path):
    lines = "\n".join([
        json.dumps({"type": 1, "content": "Q1", "options": ["a", "b"], "answer": "a"}, ensure_ascii=False),
        json.dumps({"type": 5, "content": "Q2", "answer": "答"}, ensure_ascii=False),
    ])
    p = _write(tmp_path, "l.jsonl", lines)
    qs = JsonParser().parse(p)
    assert len(qs) == 2


def test_json_scalar_structure_raises(tmp_path):
    """合法 JSON 但既非数组也非对象（如纯数字）应报错。"""
    p = _write(tmp_path, "bad.json", "123")
    with pytest.raises(ValueError):
        JsonParser().parse(p)


def test_json_truncated_becomes_empty_jsonl(tmp_path):
    """截断 JSON 走 JSONL 逐行兜底，坏行被静默跳过（返回空列表）。"""
    p = _write(tmp_path, "cut.json", '{"a": 1, ')
    assert JsonParser().parse(p) == []


def test_json_array_diagnostics_keep_item_positions(tmp_path):
    p = _write(tmp_path, "mixed.json", json.dumps([
        {"content": "valid", "answer": "A"},
        {"answer": "B"},
        123,
    ]))
    result = JsonParser().parse_with_diagnostics(p)
    assert [q.row_index for q in result.questions] == [1]
    assert [e.row for e in result.errors] == [2, 3]


def test_json_null_content_is_invalid_not_literal_none(tmp_path):
    p = _write(tmp_path, "null.json", json.dumps([
        {"content": None, "answer": "A"},
        {"content": 123, "answer": "B"},
    ]))
    result = JsonParser().parse_with_diagnostics(p)
    assert result.questions == []
    assert [e.row for e in result.errors] == [1, 2]


def test_jsonl_diagnostics_keep_source_line(tmp_path):
    p = _write(
        tmp_path, "mixed.jsonl",
        '{"content":"first","answer":"A"}\n'
        '{broken}\n'
        '{"content":"second","answer":"B"}\n',
    )
    result = JsonParser().parse_with_diagnostics(p)
    assert [q.row_index for q in result.questions] == [1, 3]
    assert [(e.row, e.reason) for e in result.errors] == [(2, "JSON 语法错误")]


# ============================================================
# Word
# ============================================================

def _build_docx(tmp_path: Path) -> Path:
    from docx import Document

    doc = Document()
    paras = [
        "[单选] [3]",
        "下列哪项是质数？",
        "A. 4",
        "B. 7",
        "答案：B",
        "解析：7 只能被 1 和自身整除。",
        "---",
        "[判断] [1]",
        "光速大于声速。",
        "答案：对",
    ]
    for text in paras:
        doc.add_paragraph(text)
    p = tmp_path / "q.docx"
    doc.save(str(p))
    return p


def test_word_parse_blocks(tmp_path):
    p = _build_docx(tmp_path)
    qs = WordParser().parse(p)
    assert len(qs) == 2

    first, second = qs
    assert first.type == 1
    assert first.difficulty == 3
    assert "质数" in first.content
    assert len(first.options) == 2
    assert first.answer == "B"
    assert "整除" in (first.explanation or "")

    assert second.type == 3
    # 判断题答案经 normalize_answer 归一化为 bool
    assert second.answer is True


# ============================================================
# Excel
# ============================================================

def _build_xlsx(tmp_path: Path) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["题型", "题目内容", "选项", "答案", "解析", "难度"])
    ws.append(["单选题", "1+1=?", "1|2", "2", "", "3"])
    ws.append(["简答题", "简述牛顿第一定律", "", "惯性定律", "又称惯性定律", "4"])
    p = tmp_path / "q.xlsx"
    wb.save(str(p))
    return p


def test_excel_parse_rows(tmp_path):
    p = _build_xlsx(tmp_path)
    qs = ExcelParser().parse(p)
    assert len(qs) == 2
    assert qs[0].type == 1
    assert qs[0].options == ["1", "2"]
    assert qs[1].type == 5
    assert qs[1].difficulty == 4


def test_excel_diagnostics_include_blank_content_row(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["题型", "题目内容", "答案"])
    ws.append(["单选", None, "A"])
    ws.append(["单选", "valid", "A"])
    p = tmp_path / "mixed.xlsx"
    wb.save(p)
    result = ExcelParser().parse_with_diagnostics(p)
    assert [q.row_index for q in result.questions] == [3]
    assert [(e.row, e.reason) for e in result.errors] == [(2, "题目内容为空")]


# ============================================================
# 格式守卫（旧格式与未知格式）
# ============================================================

def test_legacy_xls_doc_rejected(tmp_path):
    svc = ImportService()
    for fmt in ("xls", "doc"):
        with pytest.raises(BadRequestError, match="另存为"):
            svc._get_parser_cls(fmt)


def test_unknown_format_rejected():
    with pytest.raises(BadRequestError):
        ImportService()._get_parser_cls("pdf")


def test_supported_formats_resolve():
    svc = ImportService()
    assert svc._get_parser_cls("csv") is CsvParser
    assert svc._get_parser_cls("XLSX") is ExcelParser  # 大小写不敏感
    assert svc._get_parser_cls("json") is JsonParser
    assert svc._get_parser_cls("docx") is WordParser
