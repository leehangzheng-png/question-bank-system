import importlib
import importlib.util
import io
import pytest
from PIL import Image,ImageDraw


def cropper():
    assert importlib.util.find_spec('app.services.option_image_crops'), '缺少验证及边缘修正裁剪模块'
    return importlib.import_module('app.services.option_image_crops').crop_options


@pytest.mark.parametrize('layout',['horizontal','vertical','grid','scaled','shifted'])
def test_tight_boxes_preserve_full_colored_figures_in_all_layouts(layout):
    centers={'horizontal':[(80,100),(220,100),(360,100),(500,100)],
             'vertical':[(100,80),(100,220),(100,360),(100,500)],
             'grid':[(100,100),(300,100),(100,300),(300,300)],
             'shifted':[(80,100),(220,100),(360,100),(500,100)],
             'scaled':[(160,200),(440,200),(720,200),(1000,200)]}[layout]
    size={'horizontal':(600,200),'vertical':(200,600),'grid':(400,400),'scaled':(1200,400),'shifted':(600,200)}[layout]
    scale=2 if layout=='scaled' else 1
    image=Image.new('RGB',size,'white');draw=ImageDraw.Draw(image)
    locations=[]
    for label,(x,y) in zip('ABCD',centers):
        draw.rectangle((x-45*scale,y-40*scale,x+45*scale,y+40*scale),fill='orange')
        # Disconnected dot to the right is part of the figure too.
        draw.rectangle((x+48*scale,y-4*scale,x+52*scale,y+4*scale),fill='orange')
        locations.append({'label':label,'image_index':7,'coordinate_space':'pixels',
                          'image_size':[size[0]//scale,size[1]//scale],
                          'bbox':[x//scale-35,y//scale-32,x//scale+42,y//scale+32]})
        if layout=='shifted':locations[-1]['bbox']=[max(0,x-105),y-32,x-30,y+32]
    buf=io.BytesIO();image.save(buf,format='PNG')
    results=cropper()({7:buf.getvalue()},{7:(size[0]//scale,size[1]//scale)},locations,4)
    assert [r['label'] for r in results]==list('ABCD')
    for result in results:
        with Image.open(io.BytesIO(result['data'])) as part:
            assert part.width>=98*scale
            assert part.height>=81*scale
            assert part.getpixel((part.width//2,part.height//2))==(255,165,0)


def test_empty_source_does_not_make_blank_options():
    image=Image.new('RGB',(400,200),'white');buf=io.BytesIO();image.save(buf,format='PNG')
    loc=[{'label':'A','image_index':0,'coordinate_space':'pixels','image_size':[400,200],'bbox':[10,10,100,100]}]
    with pytest.raises(ValueError):
        cropper()({0:buf.getvalue()},{0:(400,200)},loc,2)


def test_edge_repair_does_not_collect_neighboring_option_letter():
    image=Image.new('RGB',(200,180),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((35,50,125,130),fill='black')
    # Separate option letter outside the model's figure box, not a figure stroke.
    draw.rectangle((17,110,25,127),fill='black')
    buf=io.BytesIO();image.save(buf,format='PNG')
    loc=[{'label':'A','image_index':0,'coordinate_space':'pixels','image_size':[200,180],'bbox':[43,57,115,125]}]
    result=cropper()({0:buf.getvalue()},{0:(200,180)},loc,2)
    assert result[0]['bbox']==[32,47,129,134], '边缘修正不能把选项标签也裁进图形'


def test_ambiguous_close_letter_outside_figure_box_requires_manual_review():
    image=Image.new('RGB',(200,180),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((35,50,125,130),fill='black')
    draw.rectangle((26,110,31,127),fill='black')
    buf=io.BytesIO();image.save(buf,format='PNG')
    loc=[{'label':'A','image_index':0,'coordinate_space':'pixels','image_size':[200,180],'bbox':[43,57,115,125]}]
    with pytest.raises(ValueError,match='ambiguous'):
        cropper()({0:buf.getvalue()},{0:(200,180)},loc,2)


def test_ai_selected_local_regions_exclude_close_label_and_preserve_original_pixels():
    image=Image.new('RGB',(200,180),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((35,50,125,130),fill='black');draw.rectangle((26,110,31,127),fill='black')
    buf=io.BytesIO();image.save(buf,format='PNG')
    module=importlib.import_module('app.services.option_image_crops')
    describe=getattr(module,'describe_regions',None)
    assert describe is not None,'缺少原图候选区域，不能要求模型可靠选择原图形'
    candidates=describe(buf.getvalue(),(200,180))
    region=next(r for r in candidates if r['bbox']==[35,50,126,131])
    loc=[{'label':'A','image_index':0,'coordinate_space':'pixels','image_size':[200,180],
          'bbox':[30,45,130,135],'region_ids':[region['region_id']]}]
    result=cropper()({0:buf.getvalue()},{0:(200,180)},loc,2)
    assert result[0]['bbox']==[32,47,129,134]
    with Image.open(io.BytesIO(result[0]['data'])) as part:
        assert part.getpixel((0,part.height//2))==(255,255,255)


@pytest.mark.parametrize('damage',['unknown','reused','wide_bbox'])
def test_selected_region_ids_must_agree_with_real_location(damage):
    image=Image.new('RGB',(300,180),'white');draw=ImageDraw.Draw(image)
    draw.rectangle((35,50,125,130),fill='black');draw.rectangle((180,50,270,130),fill='black')
    buf=io.BytesIO();image.save(buf,format='PNG')
    locations=[{'label':'A','image_index':0,'coordinate_space':'pixels','image_size':[300,180],
                'bbox':[35,50,126,131],'region_ids':[1]},
               {'label':'B','image_index':0,'coordinate_space':'pixels','image_size':[300,180],
                'bbox':[180,50,271,131],'region_ids':[2]}]
    if damage=='unknown':locations[0]['region_ids']=[99999]
    if damage=='reused':locations[1]['region_ids']=[1]
    if damage=='wide_bbox':locations[0]['bbox']=[0,0,150,180]
    with pytest.raises(ValueError):cropper()({0:buf.getvalue()},{0:(300,180)},locations,2)
