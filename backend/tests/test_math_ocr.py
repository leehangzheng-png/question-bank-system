"""Geometry and invalid formula safeguards, without loading optional models."""
import copy
import pytest


def item(text, x, y, w=80, h=24, kind='text'):
    return {'text': text, 'type': kind, 'score': .9,
            'position': [[x,y],[x+w,y],[x+w,y+h],[x,y+h]]}


def test_formulas_and_choices_follow_physical_rows():
    from app.services.math_ocr import merge_lines
    pieces = [item('B.',300,102), item('x^{2}',340,100,kind='embedding'),
              item('A.',100,103), item(r'\frac{1}{2}',140,98,h=32,kind='embedding'),
              item('D.',300,143),item('C。',100,141)]
    lines, stats = merge_lines(pieces, 800, 1000)
    assert [line[1] for line in lines] == [r'A. $\frac{1}{2}$ B. $x^{2}$', 'C. D.']
    assert stats == {'formula_count':2,'formula_fallback_count':0}


def test_diagram_label_cannot_hide_question_number():
    from app.services.math_ocr import merge_lines
    lines, _ = merge_lines([item('1',40,100,w=15), item('6，如图',200,104,w=200)], 1000,1000)
    assert any(line[1] == '6.如图' for line in lines)
    assert any(line[1] == '1' for line in lines)


def test_mixed_ocr_quotes_cannot_swallow_later_question_boundaries():
    from app.services.math_ocr import merge_lines
    from app.services.question_blocks import question_blocks
    lines,_=merge_lines([item('填“>”“=”或“<"',100,100,w=250)],600,500)
    source='【题目11】'+lines[0][1]+'\n【题目12】下一题\n【题目13】选中“黄鹤楼”的概率'
    assert len(question_blocks(source))==3


def test_tall_inline_fraction_stays_with_question_number():
    from app.services.math_ocr import merge_lines
    source=r'\frac{1}{\frac{x}{2}}'
    lines,_=merge_lines([item('1. 计算',40,40,w=100,h=20),
        item(source,150,20,w=60,h=60,kind='embedding'),item('的值',220,40,w=70,h=20)],500,500)
    assert len(lines)==1
    assert lines[0][1]==f'1. 计算 ${source}$ 的值'


def test_missing_choice_label_is_recovered_without_replacing_formula():
    from app.services.math_ocr import supplement_options
    from PIL import Image
    import numpy as np
    pieces=[item('一、选择题',100,10),item('1. 下列计算',100,50,w=240),
            item('A.',100,120,w=20),item('x',125,120,kind='embedding'),
            item('B.',300,120,w=20),item('D.',300,170,w=20)]
    class Text:
        def ocr(self,img):
            return [{'text':'C.','score':.98,'position':np.array([[0,240],[40,240],[40,280],[0,280]])}]
    class Engine: text_ocr=Text()
    output,graphics=supplement_options(Engine(),Image.new('RGB',(600,300)),pieces,True)
    assert any(p['text']=='C.' for p in output)
    assert any(p['type']=='embedding' and p['text']=='x' for p in output)
    assert graphics=={}


@pytest.mark.parametrize('text,score,x,y,accepted',[
    ('D',.99,460,120,True),('D',.94,460,120,False),
    ('D',.99,460,50,False),('D',.99,580,120,False),('E',.99,460,120,False)])
def test_bare_option_letter_requires_three_peers_and_matching_geometry(text,score,x,y,accepted):
    from app.services.math_ocr import supplemental_label
    peers=[item(c+'.',100+i*120,120,w=20) for i,c in enumerate('ABC')]
    candidate=item(text,x,y,w=20);candidate['score']=score
    assert (supplemental_label(candidate,peers) is not None)==accepted
    assert supplemental_label(candidate,peers[:2]) is None


def test_four_isolated_labels_produce_bounded_graphic_crops():
    from app.services.math_ocr import graphic_option_boxes
    pieces=[item('1. 如图选择',100,50,w=400),*[item(label+'.',100+i*100,160,w=20) for i,label in enumerate('ABCD')]]
    boxes=graphic_option_boxes(pieces,50,220,600)
    assert [b['label'] for b in boxes]==list('ABCD')
    assert all(0<=b['bbox'][0]<b['bbox'][2]<=600 and 74<=b['bbox'][1]<b['bbox'][3]<=220 for b in boxes)
    assert graphic_option_boxes(pieces+[item('A. 文字选项',100,110)],50,220,600)==[]


def test_graphic_crops_never_cut_top_of_tall_diagrams():
    from app.services.math_ocr import graphic_option_boxes
    pieces=[item('1. 选择图形',100,50,w=400),*[item(c+'.',100+i*100,260,w=20,h=20) for i,c in enumerate('ABCD')]]
    boxes=graphic_option_boxes(pieces,50,320,600)
    assert len(boxes)==4
    assert all(b['bbox'][1]<=80 for b in boxes)


def test_centered_graphic_labels_keep_whole_columns():
    from app.services.math_ocr import graphic_option_boxes
    pieces=[item('1. 选择图形',60,50,w=460),*[item(c+'.',100+i*120,260,w=20,h=20) for i,c in enumerate('ABCD')]]
    boxes=graphic_option_boxes(pieces,50,320,600)
    for i,box in enumerate(boxes):
        left,_,right,_=box['bbox']
        assert left<=60+i*120 and right>=160+i*120
        if i<3: assert right<=180+i*120


@pytest.mark.parametrize('offset',[-40,25])
def test_graphic_columns_follow_pixel_gutters_for_both_label_positions(offset):
    from app.services.math_ocr import graphic_option_boxes
    from PIL import Image,ImageDraw
    image=Image.new('RGB',(700,320),'white');draw=ImageDraw.Draw(image)
    pieces=[item('1. 选择图形',60,50,w=500)]
    for i,c in enumerate('ABCD'):
        x=100+i*140
        pieces.append(item(c+'.',x,260,w=20,h=20))
        draw.rectangle((x+offset,90,x+offset+80,240),fill='black')
        draw.rectangle((x,260,x+20,280),fill='black')
    boxes=graphic_option_boxes(pieces,50,320,700,image)
    assert len(boxes)==4
    for i,b in enumerate(boxes):
        x=100+i*140
        assert b['bbox'][0]<=x+offset and b['bbox'][2]>=x+offset+80
        if i<3: assert b['bbox'][2]<x+offset+140


def test_graphic_crop_preserves_drawing_below_label_and_ambiguous_outer_ink():
    from app.services.math_ocr import graphic_option_boxes
    from PIL import Image,ImageDraw
    image=Image.new('RGB',(700,320),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((5,80,15,310),fill='black')
    pieces=[item('1. 选择图形',60,50,w=500)]
    for i,c in enumerate('ABCD'):
        x=100+i*140;pieces.append(item(c+'.',x,260,w=20,h=20))
        draw.rectangle((x+25,90,x+100,305),fill='black')
    boxes=graphic_option_boxes(pieces,50,320,700,image)
    assert len(boxes)==4 and boxes[0]['bbox'][0]<=5
    assert all(b['bbox'][3]>=305 for b in boxes)


def test_wide_first_graphic_cannot_be_trimmed_by_label_spacing():
    from app.services.math_ocr import graphic_option_boxes
    from PIL import Image,ImageDraw
    image=Image.new('RGB',(700,320),'white');draw=ImageDraw.Draw(image)
    pieces=[item('1. 图形选择',20,50,w=580)]
    for i,c in enumerate('ABCD'):
        pieces.append(item(c+'.',100+i*140,260,w=20,h=20))
        left,right=(20,200) if i==0 else (80+i*140,160+i*140)
        draw.rectangle((left,90,right,305),fill='black')
    boxes=graphic_option_boxes(pieces,50,320,700,image)
    assert len(boxes)==4 and boxes[0]['bbox'][0]<=20


@pytest.mark.parametrize('fail',[False,True])
@pytest.mark.parametrize('shape',[(80,2400,3),(2400,80,3),(2400,2400,3)])
def test_supplementary_detector_caps_long_side_and_restores_page_mode(fail,shape):
    from app.services.math_ocr import rapid_option_ocr
    import numpy as np
    from rapidocr_onnxruntime.ch_ppocr_det.text_detect import TextDetector
    class Engine:
        def __init__(self):
            self.text_det=object.__new__(TextDetector)
            self.text_det.limit_type='min';self.text_det.limit_side_len=2000
            self.text_det.mean=self.text_det.std=None
        def __call__(self,image):
            tensor=self.text_det.get_preprocess(max(image.shape[:2]))(image)
            assert max(tensor.shape[-2:])<=4032
            assert tensor.shape[-2]*tensor.shape[-1]<=4_100_000
            if fail: raise ValueError('native failure')
            return ['recognized'],None
    engine=Engine()
    original=engine.text_det.get_preprocess
    if fail:
        with pytest.raises(ValueError,match='native failure'):
            rapid_option_ocr(engine,np.zeros(shape,dtype=np.uint8))
    else:
        assert rapid_option_ocr(engine,np.zeros(shape,dtype=np.uint8))==(['recognized'],None)
    assert engine.text_det.get_preprocess==original


@pytest.mark.parametrize('formula',[r'x^{2',r'x\end{matrix}',r'\begin{matrix}x',r'\href{https://x}{x}', 'x'*4097])
def test_invalid_formula_is_explicit_source_image_fallback(formula):
    from app.services.math_ocr import merge_lines
    lines, stats = merge_lines([item(formula,100,100,kind='embedding')],500,500)
    assert lines[0][1] == '〔公式见原题图〕'
    assert stats['formula_fallback_count'] == 1
    assert '$' not in lines[0][1]


def test_math_ocr_is_opt_in_and_explicit_in_worker_contract(monkeypatch):
    from app.config import Settings
    from app.services.pdf_process.contracts import PdfLimits
    config=Settings(_env_file=None, MATH_OCR_ENABLED=False)
    assert PdfLimits.from_settings(config).math_model_root is None
    monkeypatch.setattr('app.services.math_ocr.resolve_model_root', lambda _: '/verified/models')
    config.MATH_OCR_ENABLED=True
    assert PdfLimits.from_settings(config).math_model_root == '/verified/models'


def test_model_integrity_rejects_missing_and_tampered_files(tmp_path,monkeypatch):
    import hashlib,json
    from app.services import math_ocr
    manifest=tmp_path/'manifest.json'
    manifest.write_text(json.dumps({'files':[{'path':'model.onnx','size':4,
        'sha256':hashlib.sha256(b'good').hexdigest()}]}),encoding='utf-8')
    monkeypatch.setattr(math_ocr,'MANIFEST',manifest)
    with pytest.raises(ValueError,match='model'):
        math_ocr.validate_models(tmp_path)
    (tmp_path/'model.onnx').write_bytes(b'evil')
    with pytest.raises(ValueError,match='digest'):
        math_ocr.validate_models(tmp_path)
    (tmp_path/'model.onnx').write_bytes(b'good')
    assert math_ocr.validate_models(tmp_path)==tmp_path


def test_malformed_geometry_rejects_entire_math_result():
    from app.services.math_ocr import merge_lines
    bad=item('x',100,100)
    bad['position'][0][0]=float('nan')
    with pytest.raises(ValueError):
        merge_lines([bad],500,500)


def test_ocr_formula_metadata_is_validated():
    from app.services.pdf_process.contracts import OcrMetadata
    from pydantic import ValidationError
    base=dict(method='local_ocr',page_count=1,question_count=1,source_regions=[],
              required_image_indices=[],warnings=[],review_required=True,
              question_image_indices={'1':[0]},question_types={'1':1},
              math_ocr={'engine':'pix2text-1.1.7-mfr-1.5','formula_count':3,'formula_fallback_count':1})
    assert OcrMetadata.model_validate(base).math_ocr.formula_count == 3
    bad=copy.deepcopy(base); bad['math_ocr']['formula_fallback_count']=4
    with pytest.raises(ValidationError): OcrMetadata.model_validate(bad)
