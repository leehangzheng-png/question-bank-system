"""Decimal data in source tables belongs to its question, not a new question."""
import pytest
from docx import Document

from app.services.question_blocks import expected_questions, question_blocks, split_for_chunks
from app.services.smart_doc_parser import SmartDocParser
from app.services.smart_parse_service import _heuristic_parse, smart_parse_service


@pytest.mark.parametrize('value', ['0.12元/只', '16.1', '259.21', '0.0001', '１２．３元', '2026.11.05'])
def test_decimal_line_is_preserved_in_parent_question(value):
    text = f'1．观察数据，求结果。\n{value}\n(1)解释结论。\n2．计算乙。'
    assert expected_questions(text) == 2
    assert len(question_blocks(text)) == len(split_for_chunks(text)) == 2
    assert value in question_blocks(text)[0]
    parsed = _heuristic_parse(smart_parse_service._clean_text(text))
    assert len(parsed) == 2
    assert value.replace('．', '.') in parsed[0].content


def test_word_decimal_table_cannot_become_phantom_questions(tmp_path):
    doc = Document()
    doc.add_paragraph('1．观察表格并求成本。')
    table = doc.add_table(rows=3, cols=3)
    for row, values in zip(table.rows, [('型号', '甲', '乙'), ('成本', '0.12元/只', '0.14元/只'), ('售价', '0.18元/只', '0.16元/只')]):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.add_paragraph('(1)求总价。')
    doc.add_paragraph('2．计算下一题。')
    path = tmp_path / 'decimal-table.docx'
    doc.save(path)
    text, images = SmartDocParser()._parse_docx(path)
    parsed = _heuristic_parse(smart_parse_service._clean_text(text))
    assert len(parsed) == 2
    assert not images
    assert all(value in parsed[0].content for value in ['0.12元/只', '0.14元/只', '0.18元/只', '0.16元/只', '(1)求总价。'])


@pytest.mark.parametrize('prefix', ['1. 2米的长度', '12． 3个苹果', '1、2个苹果', '第1题2个苹果', 'Q1.2个苹果'])
def test_explicit_question_separator_keeps_numeric_stem(prefix):
    assert expected_questions(prefix + '\n【答案】2') == 1


@pytest.mark.parametrize('number', [1, 12, 123])
def test_auto_number_touching_numeric_stem_is_rejected_instead_of_merged(tmp_path, number):
    from app.exceptions import BadRequestError
    from tests.test_document_numbering import _definition, _extract, _level, _number
    doc = Document()
    _definition(doc, _level().replace('w:val="space"', 'w:val="nothing"'), start_override=number)
    _number(doc.add_paragraph('2米的长度是多少？'))
    with pytest.raises(BadRequestError, match='自动题号与正文数字缺少间隔'):
        _extract(doc, tmp_path)
