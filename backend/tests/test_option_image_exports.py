import io
from types import SimpleNamespace
from PIL import Image
import fitz
import pytest
from docx import Document
from pptx import Presentation
from app.config import settings
from app.services.exporters.word_exporter import WordExporter
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.ppt_exporter import PptExporter
from app.services.exporters.paper_word_exporter import PaperWordExporter
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
from app.services.exporters.render_error import ExportRenderError


def row(root):
    directory=root/'q'/'1';directory.mkdir(parents=True)
    images=[]
    for i,color in enumerate(('purple','red','green','blue','orange','black')):
        path=directory/f'image{i}.png';Image.new('RGB',(70+i*7,40),color).save(path)
        images.append('q/1/'+path.name)
    return {'id':1,'type':1,'difficulty':3,'content':'Stem {{img:0}}',
            'options':[f'{label}. option{label} {{{{img:{i}}}}}' for i,label in enumerate('ABCD',1)],
            'answer':'A','explanation':'Explanation {{img:5}}','images':images,'score':5}


def assert_word_order(data,include_answers):
    doc=Document(io.BytesIO(data))
    option_paragraphs=[p for p in doc.paragraphs if any('option'+c in p.text for c in 'ABCD')]
    assert len(option_paragraphs)==4, 'each option must occupy its own field'
    for p,label in zip(option_paragraphs,'ABCD'):
        assert p.text.startswith(label+'. ')
        assert p.text.count(label+'.')==1
        assert len(p._p.xpath('.//w:drawing'))==1, 'option image must belong to its labelled paragraph'
    assert len(doc.inline_shapes)==(6 if include_answers else 5)
    assert '{{img:' not in '\n'.join(p.text for p in doc.paragraphs)


@pytest.mark.parametrize('paper',[False,True])
def test_word_images_are_in_option_fields_and_answers_stay_separate(tmp_path,monkeypatch,paper):
    monkeypatch.setattr(settings,'UPLOAD_DIR',str(tmp_path))
    q=row(tmp_path)
    if paper:
        source=SimpleNamespace(title='Paper',total_score=5,time_limit_minutes=10)
        assert_word_order(PaperWordExporter().export(source,[q],include_answers=False).getvalue(),False)
        assert_word_order(PaperWordExporter().export(source,[q],include_answers=True).getvalue(),True)
    else:assert_word_order(WordExporter(tmp_path,strict=True).export([q]),True)


@pytest.mark.parametrize('paper',[False,True])
def test_pdf_option_images_follow_their_own_labels(tmp_path,monkeypatch,paper):
    monkeypatch.setattr(settings,'UPLOAD_DIR',str(tmp_path))
    q=row(tmp_path)
    source=SimpleNamespace(title='Paper',total_score=5,time_limit_minutes=10)
    data=PaperPdfExporter().export(source,[q],watermark=False).getvalue() if paper else PdfExporter(tmp_path).export([q],watermark=False)
    with fitz.open(stream=data,filetype='pdf') as pdf:
        info=[(pi,img) for pi,p in enumerate(pdf) for img in p.get_image_info()]
        assert len(info)==(5 if paper else 6)
        for i,label in enumerate('ABCD',1):
            pi,img=info[i]
            boxes=pdf[pi].search_for(label+'. option'+label)
            assert len(boxes)==1, 'image must stay on the page with its option label'
            assert img['bbox'][1]>=boxes[0].y0 and img['bbox'][1]-boxes[0].y1<35
        assert '{{img:' not in ''.join(p.get_text() for p in pdf)


def test_ppt_includes_all_four_graphic_options_without_gallery_limit(tmp_path):
    q=row(tmp_path)
    data=PptExporter(tmp_path,strict=True).export([q],watermark=False,include_answers=False)
    prs=Presentation(io.BytesIO(data))
    pictures=[s for slide in prs.slides for s in slide.shapes if s.shape_type==13]
    assert len(pictures)==5
    for label in 'ABCD':
        matches=[(slide,s) for slide in prs.slides for s in slide.shapes
                 if s.has_text_frame and ('option'+label) in s.text]
        assert len(matches)==1
        slide,text=matches[0]
        assert text.text.startswith(label+'. ')
        assert text.text.count(label+'.')==1
        assert any(s.shape_type==13 and s.top>=text.top and s.top-text.top<2000000 for s in slide.shapes)
    assert '{{img:' not in ''.join(s.text for slide in prs.slides for s in slide.shapes if s.has_text_frame)


def test_ppt_explicit_lines_reserve_space_and_do_not_overlap_next_field(tmp_path):
    q=row(tmp_path);q['content']='\n'.join('Line'+str(i) for i in range(10))+' {{img:0}}'
    prs=Presentation(io.BytesIO(PptExporter(tmp_path,strict=True).export([q],watermark=False)))
    for slide in prs.slides:
        fields=[s for s in slide.shapes if s.has_text_frame and ('Line' in s.text or 'option' in s.text)]
        for field in fields:
            lines=len(field.text.splitlines())
            assert field.height/914400>=lines*.3, 'explicit newlines must reserve real text height'
            for other in slide.shapes:
                if other.shape_type==13 and other.top>=field.top:
                    assert other.top>=field.top+field.height, 'following image overlaps text'


@pytest.mark.parametrize('kind',['word','ppt','pdf'])
@pytest.mark.parametrize('marker',['{{img:9}}','{{img:0}}'])
def test_strict_export_rejects_invalid_marker_instead_of_success_without_picture(tmp_path,kind,marker):
    q=row(tmp_path);q['content']='Stem '+marker;q['options']=[];q['explanation']=''
    if marker=='{{img:0}}':q['images'][0]=''
    if kind=='word':exporter=WordExporter(tmp_path,strict=True)
    elif kind=='ppt':exporter=PptExporter(tmp_path,strict=True)
    else:
        try:exporter=PdfExporter(tmp_path,strict=True)
        except TypeError:pytest.fail('PDF严格导出缺少图片完整性门禁')
    with pytest.raises(ExportRenderError,match='image_rendering'):exporter.export([q])
