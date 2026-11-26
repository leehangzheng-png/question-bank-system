"""Word原生公式、段落与题目边界的回归。"""
import io

import pytest
from docx import Document
from docx.oxml import parse_xml
from app.services.smart_doc_parser import SmartDocParser
from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from app.exceptions import BadRequestError

MATH = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'


def test_word_preserves_native_equations_inline_and_styled_options(tmp_path):
    document = Document()
    paragraph = document.add_paragraph("1. 求")
    paragraph._p.append(parse_xml(f'<m:oMath {MATH}><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>'))
    paragraph.add_run("的值")
    paragraph = document.add_paragraph()
    for text in ("A. ", "一", " B. ", "二", " C. ", "三", " D. ", "四"):
        paragraph.add_run(text).bold = True
    path = tmp_path / "native.docx"
    document.save(path)
    text, images = SmartDocParser()._parse_docx(path)
    assert "1. 求$\\frac{1}{2}$的值" in text
    assert "A. 一 B. 二 C. 三 D. 四" in text
    assert images == []
    questions = _heuristic_parse(text)
    assert len(questions) == 1
    assert questions[0].options == ["A. 一", "B. 二", "C. 三", "D. 四"]


@pytest.mark.parametrize("xml,expected", [
    ('<m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>', '{x}^{2}'),
    ('<m:rad><m:deg/><m:e><m:r><m:t>x+1</m:t></m:r></m:e></m:rad>', '\\sqrt{x+1}'),
    ('<m:sSubSup><m:e><m:r><m:t>a</m:t></m:r></m:e><m:sub><m:r><m:t>i</m:t></m:r></m:sub><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSubSup>', '{a}_{i}^{2}'),
])
def test_word_keeps_equation_structure(tmp_path, xml, expected):
    document = Document()
    paragraph = document.add_paragraph("1. 化简")
    paragraph._p.append(parse_xml(f'<m:oMath {MATH}>{xml}</m:oMath>'))
    path = tmp_path / "math.docx"
    document.save(path)
    text, _ = SmartDocParser()._parse_docx(path)
    assert f"${expected}$" in text


def test_word_unsupported_equation_is_explicitly_rejected(tmp_path):
    document = Document()
    paragraph = document.add_paragraph("1. 公式")
    paragraph._p.append(parse_xml(f'<m:oMath {MATH}><m:unknown><m:r><m:t>x</m:t></m:r></m:unknown></m:oMath>'))
    path = tmp_path / "unsupported.docx"
    document.save(path)
    with pytest.raises(BadRequestError, match="公式.*unknown"):
        SmartDocParser()._parse_docx(path)


TEXT = """专题介绍
【知识点1】有理数概念
这段知识说明不是题目。
1. 概念说明不是一道题。
2. 分类说明也不是一道题。
【题型1】分类
【例1】选择正确结果
A. 苹果 B. 香蕉 C. 梨 D. 桃
【变式1-1】求$3.1415$的相反数
【变式1-2】计算第三题
【知识点2】新的知识点
知识说明不能成为上一题题干。
【题型2】判断
【例2】计算第四题
"""


def test_example_variation_boundaries_exclude_headings_and_knowledge():
    questions = _heuristic_parse(TEXT)
    assert len(questions) == 4
    assert questions[0].options == ["A. 苹果", "B. 香蕉", "C. 梨", "D. 桃"]
    assert "3.1415" in questions[1].content
    assert questions[2].content == "计算第三题"
    assert questions[3].content == "计算第四题"
    assert all("知识" not in q.content and "题型" not in q.content for q in questions)
    assert all(q.uncertain for q in questions)
    assert SmartParseService._count_expected(TEXT) == 4


def test_ai_chunking_uses_example_and_variation_boundaries():
    parser = SmartParseService()
    parser.CHUNK_LIMIT = 35
    text = "\n".join(f"【变式1-{i}】" + "题" * 15 for i in range(1, 7))
    chunks = parser._split_chunks(text, reject_oversized=True)
    assert len(chunks) == 6
    assert all(chunk.strip().startswith("【变式") for chunk in chunks)
    assert SmartParseService._count_expected(text) == 6


@pytest.mark.parametrize('prefix',['','【例1】已有题\n答案：已知\n'])
def test_numbered_questions_can_end_knowledge_context(prefix):
    text=prefix+'【知识点1】定义\n1. 第一题\n答案：A\n2. 第二题\n答案：B'
    expected=3 if prefix else 2
    assert len(_heuristic_parse(text))==expected
    assert SmartParseService._count_expected(text)==expected
    parser=SmartParseService()
    parser.CHUNK_LIMIT=40
    assert sum(SmartParseService._count_expected(chunk) for chunk in parser._split_chunks(text))==expected


def test_word_delimiter_preserves_comma_separator():
    from app.services.omml_math import omml_to_latex
    equation=parse_xml(f'<m:oMath {MATH}><m:d><m:dPr><m:sepChr m:val=","/></m:dPr><m:e><m:r><m:t>a</m:t></m:r></m:e><m:e><m:r><m:t>b</m:t></m:r></m:e></m:d></m:oMath>')
    assert omml_to_latex(equation)==r'\left(a,b\right)'
