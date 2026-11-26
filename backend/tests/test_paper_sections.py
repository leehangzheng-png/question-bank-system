"""试卷大题分组：预览与 PDF/Word 导出同源（一、选择题 …），且题号仍连续。

为什么单独钉这条：组卷页的预览按题型分大题，若导出仍是扁平题号，预览就是在骗人。
这里直接从导出字节里抽文本核对，不看中间对象。
"""
import io
from types import SimpleNamespace

from app.services.exporters.paper_sections import group_questions, section_heading
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
from app.services.exporters.paper_word_exporter import PaperWordExporter


def _paper():
    return SimpleNamespace(id=1, title='分组测试卷', total_score=18, time_limit_minutes=60)


# 故意打乱题型顺序：分组后应按大类重排，题号仍连续
QUESTIONS = [
    {'type': 3, 'score': 2, 'content': '判断题一', 'options': None, 'images': [], 'answer': '对'},
    {'type': 1, 'score': 3, 'content': '选择题一', 'options': ['A. 1', 'B. 2'], 'images': [], 'answer': 'A'},
    {'type': 5, 'score': 10, 'content': '解答题一', 'options': None, 'images': [], 'answer': '略'},
    {'type': 1, 'score': 3, 'content': '选择题二', 'options': ['A. 3', 'B. 4'], 'images': [], 'answer': 'B'},
]


def test_sections_group_by_type_with_contiguous_numbers():
    groups = group_questions(QUESTIONS)
    assert [g['name'] for g in groups] == ['选择题', '判断题', '解答题']
    # 卷里没有填空题，编号也不能跳成 一、二、四
    assert [g['no'] for g in groups] == ['一', '二', '三']
    assert section_heading(groups[0]) == '一、选择题（共 2 小题，每小题 3 分，共 6 分）'
    assert [q['content'] for q in groups[0]['questions']] == ['选择题一', '选择题二']


def test_mixed_scores_drop_the_per_question_phrase():
    groups = group_questions([{'type': 1, 'score': 3}, {'type': 1, 'score': 5}])
    heading = section_heading(groups[0])
    assert '每小题' not in heading
    assert heading.endswith('共 8 分）')


def test_pdf_export_renders_section_headings_in_order():
    import fitz
    data = PaperPdfExporter().export(_paper(), QUESTIONS).getvalue()
    with fitz.open(stream=data, filetype='pdf') as document:
        text = ''.join(page.get_text() for page in document)
    positions = [text.find(mark) for mark in ('一、选择题', '二、判断题', '三、解答题')]
    assert all(pos >= 0 for pos in positions), text[:400]
    assert positions == sorted(positions)


def test_word_export_renders_section_headings():
    from docx import Document
    data = PaperWordExporter().export(_paper(), QUESTIONS).getvalue()
    text = '\n'.join(paragraph.text for paragraph in Document(io.BytesIO(data)).paragraphs)
    assert '一、选择题（共 2 小题，每小题 3 分，共 6 分）' in text
    assert '二、判断题' in text and '三、解答题' in text
