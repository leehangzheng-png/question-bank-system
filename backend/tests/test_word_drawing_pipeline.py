"""Drawing labels stay inside pictures; field order and review remain intact."""
from io import BytesIO
from contextlib import contextmanager
import json

from docx import Document
from docx.oxml import parse_xml
from PIL import Image
import pytest

from app.exceptions import BadRequestError,PayloadTooLargeError
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_doc_parser import SmartDocParser
from app.services.word_legacy import select_alternative
from tests.test_word_drawing_fragments import NS,vector_xml
from tests.test_word_legacy_objects import _image


@pytest.fixture
def fragment_pngs(monkeypatch):
    from app.services.word_drawings import WordDrawingRenderer
    outputs=[]
    def render(self):
        self._images=[]
        for index,_ in enumerate(self.fragments):
            data=BytesIO();Image.new('RGB',(152,80),'red' if index==0 else 'blue').save(data,format='PNG')
            self._images.append(data.getvalue());outputs.append(data.getvalue())
    monkeypatch.setattr(WordDrawingRenderer,'_render',render)
    return outputs


def save(doc,tmp_path):
    path=tmp_path/'groups.docx';doc.save(path);return path


def test_group_keeps_run_position_and_explanation_images(tmp_path,fragment_pngs):
    doc=Document();p=doc.add_paragraph('1. Before ')
    p.add_run()._r.append(parse_xml(vector_xml('2. Diagram label')))
    p.add_run(' after\n答案：x\n解析：see ')
    p.add_run()._r.append(parse_xml(vector_xml('3. Another label')))
    extracted=SmartDocParser()._parse_docx(save(doc,tmp_path))
    assert extracted[0]=='1. Before {{img:0}} after\n答案：x\n解析：see {{img:1}}'
    assert extracted[1]==fragment_pngs and len(extracted[1])==2
    assert extracted.metadata['office_drawing_image_indices']==[0,1]
    assert extracted.metadata['legacy_image_indices']==[0,1]
    preview=prepare_document_preview({'text':extracted[0],'image_count':2,'image_urls':['/0','/1'],
        'extraction':extracted.metadata},{'mode':'ai','questions':[{'type':5,'content_full':'Before {{img:0}} after',
        'answer':'x','explanation':'see {{img:1}}','options':None,'uncertain':False}]})
    assert len(preview['questions'])==1 and preview['questions'][0]['uncertain'] is True


def test_vector_group_in_table_does_not_become_a_separate_question(tmp_path,fragment_pngs):
    doc=Document();doc.add_paragraph('1. Main question')
    cell=doc.add_table(rows=1,cols=1).cell(0,0)
    cell.paragraphs[0].add_run()._r.append(parse_xml(vector_xml('2. label only')))
    result=SmartDocParser()._parse_docx(save(doc,tmp_path))
    assert result[0]=='1. Main question\n{{img:0}}'
    assert len(result[1])==1


@pytest.mark.parametrize('labels,assigned,native,trailing', [
    ([8,7], True, 8, ''), ([8,None], False, 8, ''), ([7,8], False, 8, ''),
    ([8,8], False, 8, ''), ([8,7], False, 9, ''),
    ([8,7], True, 8, '（每空2分）'), ([8,None], False, 8, '（每空2分）'),
])
def test_shared_figure_row_uses_captions_before_binding_to_questions(
        tmp_path, fragment_pngs, monkeypatch, labels, assigned, native, trailing):
    from app.services import office_conversion
    from app.services.smart_parse_service import _heuristic_parse

    @contextmanager
    def workspace(**kwargs):
        yield None, tmp_path

    def recognize(engine, work, timeout, **kwargs):
        (work / 'captions.json').write_text(json.dumps(labels), encoding='utf-8')

    monkeypatch.setattr(office_conversion, 'office_workspace', workspace)
    monkeypatch.setattr(office_conversion, 'run_office', recognize)
    doc = Document()
    for line in ['二、填空题', '7. 如图所示，求系数。', '8. 图象如图所示，比较大小。']:
        doc.add_paragraph(line)
    row = doc.add_paragraph()
    row.add_run()._r.append(parse_xml(vector_xml(f'第{native}题').replace('w:ascii="Arial"', 'w:eastAsia="宋体" w:ascii="Arial"')))
    row.add_run('   ')
    png = BytesIO()
    Image.new('RGB', (40,40), 'white').save(png, format='PNG')
    row.add_run().add_picture(BytesIO(png.getvalue()))
    if trailing:
        doc.add_paragraph(trailing)
    for line in ['【答案与解析】', '二、填空题', '7.【答案】－1', '8.【答案】P<Q']:
        doc.add_paragraph(line)
    extracted = SmartDocParser()._parse_docx(save(doc, tmp_path))
    first, second = _heuristic_parse(extracted[0])
    assert len(extracted[1]) == 2
    if trailing:
        assert trailing in second.content and trailing not in first.content
    if assigned:
        assert '{{img:1}}' in first.content and '{{img:0}}' not in first.content
        assert '{{img:0}}' in second.content and '{{img:1}}' not in second.content
        if trailing:
            assert second.content.index('{{img:0}}') < second.content.index(trailing)
    else:
        assert all('{{img:' not in question.content for question in (first, second))
        preview = prepare_document_preview({'text':extracted[0], 'image_urls':['/0','/1'],
            'image_count':2, 'extraction':extracted.metadata}, {'mode':'heuristic','questions':[]})
        assert preview['unassigned_image_urls'] == ['/0','/1']
    assert (first.answer,second.answer) == ('－1','P<Q')


@pytest.mark.parametrize('failure', ['busy', 'truncated', 'unsafe'])
def test_optional_caption_worker_can_fall_back_only_after_safe_cleanup(tmp_path, monkeypatch, failure):
    from app.services import office_conversion
    from app.services.word_figure_pairs import read_captions

    @contextmanager
    def workspace(**kwargs):
        if failure == 'busy':
            raise BadRequestError('本机Office文档转换忙')
        yield None, tmp_path
        if failure == 'unsafe':
            raise office_conversion.OfficeRuntimeSafetyError('退出无法确认')

    def write_output(*args, **kwargs):
        (tmp_path / 'captions.json').write_text('[7,' if failure == 'truncated' else '[7,8]')

    monkeypatch.setattr(office_conversion, 'office_workspace', workspace)
    monkeypatch.setattr(office_conversion, 'run_office', write_output)
    images = [bytes.fromhex('89504e470d0a1a0a')] * 2
    if failure == 'unsafe':
        with pytest.raises(office_conversion.OfficeRuntimeSafetyError):
            read_captions([0,1], images)
    else:
        assert read_captions([0,1], images) == {}


def test_mixed_bitmap_and_vectors_cannot_drop_the_vector_layer(tmp_path):
    doc=Document();rid,_=_image(doc)
    p=doc.add_paragraph('1. Mixed drawing')
    p.add_run()._r.append(parse_xml(vector_xml(extra=f'<v:shape><v:imagedata r:id="{rid}"/></v:shape>')))
    with pytest.raises(BadRequestError,match='组合图'):
        SmartDocParser()._parse_docx(save(doc,tmp_path))


def test_group_count_limit_prevents_native_render(tmp_path,monkeypatch):
    from app.services.word_drawings import WordDrawingRenderer
    monkeypatch.setattr(WordDrawingRenderer,'_render',lambda _:pytest.fail('no renderer before image budget'))
    doc=Document()
    for _ in range(2):doc.add_paragraph().add_run()._r.append(parse_xml(vector_xml()))
    with pytest.raises(PayloadTooLargeError):
        SmartDocParser(max_images=1)._parse_docx(save(doc,tmp_path))


@pytest.mark.parametrize('fallback',[False,True])
def test_supported_drawingml_choice_is_selected_once(fallback):
    # A native grouped-shape branch now has an actual renderer. Unknown
    # extension choices still follow the existing fallback/error contract.
    native='<w:drawing><wp:anchor><a:graphic><a:graphicData><wpg:wgp/></a:graphicData></a:graphic></wp:anchor></w:drawing>'
    alternative=parse_xml(f'<mc:AlternateContent {NS}><mc:Choice Requires="wpg wps">{native}</mc:Choice>'
        +(f'<mc:Fallback>{vector_xml("fallback")}</mc:Fallback>' if fallback else '')+'</mc:AlternateContent>')
    assert select_alternative(alternative).tag.endswith('}Choice')
