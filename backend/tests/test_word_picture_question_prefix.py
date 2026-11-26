"""A floating picture before a written question number cannot hide the boundary."""
import io
import pytest
from docx import Document
from PIL import Image
from app.services.smart_doc_parser import SmartDocParser
from app.services.smart_parse_service import smart_parse_service,_heuristic_parse
from app.services.document_fidelity import prepare_document_preview

def png(color):
    out=io.BytesIO();Image.new('RGB',(12,12),color).save(out,format='PNG');return out.getvalue()

@pytest.mark.parametrize('container',['paragraph','table'])
def test_picture_before_question_number_stays_with_its_own_question(tmp_path,container):
    doc=Document();doc.add_paragraph('7．求篮球架的高度。')
    colors=['red','blue']
    for i,color in enumerate(colors,8):
        p=doc.add_paragraph() if container=='paragraph' else doc.add_table(rows=1,cols=1).cell(0,0).paragraphs[0]
        p.add_run().add_picture(io.BytesIO(png(color)))
        p.add_run(f'{i}．求'+('树的高度。' if i==8 else '轮船与灯塔的距离。'))
    path=tmp_path/'floating.docx';doc.save(path)
    extracted=SmartDocParser()._parse_docx(path);text,images=extracted
    questions=[smart_parse_service._to_dict(q,i+1) for i,q in enumerate(_heuristic_parse(smart_parse_service._clean_text(text)))]
    preview=prepare_document_preview({'text':text,'image_count':2,'image_urls':['/uploads/a.png','/uploads/b.png'],
        'extraction':extracted.metadata},{'questions':questions,'total_count':len(questions),'mode':'heuristic'})
    assert preview['total_count']==3
    assert '{{img:' not in preview['questions'][0]['content_full']
    assert '{{img:0}}' in preview['questions'][1]['content_full']
    assert '{{img:1}}' in preview['questions'][2]['content_full']
    assert images==[png('red'),png('blue')]

@pytest.mark.parametrize('text',['普通图示说明','8.5米的长度','【知识点1】性质','①解释第一步','一、性质说明'])
def test_non_question_prefix_keeps_image_text_order(tmp_path,text):
    doc=Document();p=doc.add_paragraph();p.add_run().add_picture(io.BytesIO(png('red')));p.add_run(text)
    path=tmp_path/'literal.docx';doc.save(path)
    source,_=SmartDocParser()._parse_docx(path)
    assert source.startswith('{{img:0}}'+text)

@pytest.mark.parametrize('heading', ['【解析】', '【分析】', '【详解】', '【解答】', '解析：', '解：', '证明：'])
def test_picture_before_separate_solution_keeps_solution_pairing(tmp_path, heading):
    doc = Document()
    doc.add_paragraph('一、解答题')
    doc.add_paragraph('1. 求甲的值。')
    doc.add_paragraph('【答案与解析】')
    doc.add_paragraph('一、解答题')
    p = doc.add_paragraph()
    p.add_run().add_picture(io.BytesIO(png('red')))
    p.add_run('1. ' + heading + '甲的推导。')
    path = tmp_path / 'separate-solution.docx'
    doc.save(path)
    extracted = SmartDocParser()._parse_docx(path)
    assert extracted.metadata['merged_solution_sections'] is True
    parsed = _heuristic_parse(smart_parse_service._clean_text(extracted[0]))
    assert len(parsed) == 1
    assert '{{img:0}}' in (parsed[0].explanation or '') + str(parsed[0].answer)
    assert '甲的推导' in (parsed[0].explanation or '') + str(parsed[0].answer)

@pytest.mark.parametrize('first,second', [('【题目1】', '【题目2】'), ('7．', '8．')])
def test_picture_before_proof_question_does_not_hide_its_explicit_number(tmp_path, first, second):
    doc = Document()
    doc.add_paragraph(first + '计算甲。')
    p = doc.add_paragraph()
    p.add_run().add_picture(io.BytesIO(png('red')))
    p.add_run(second + '证明：若a>b>0，则a²>b²。')
    path = tmp_path / 'proof-question.docx'
    doc.save(path)
    text, images = SmartDocParser()._parse_docx(path)
    parsed = _heuristic_parse(smart_parse_service._clean_text(text))
    assert len(parsed) == 2
    assert '证明' in parsed[1].content
    assert '{{img:0}}' in parsed[1].content
    assert '{{img:' not in parsed[0].content
    assert images == [png('red')]
