"""Native paper rounding has a bounded allowance; image geometry stays fixed."""
from io import BytesIO
import json
import math
from types import SimpleNamespace
import sys

import fitz
from PIL import Image
import pytest

from app.services import word_drawings_worker as worker


@pytest.mark.parametrize('height,expected',[(147.40158,0),(149.25,129)])
def test_paper_adjustment_is_bounded_and_does_not_resize_the_canvas(tmp_path,monkeypatch,height,expected):
    monkeypatch.setattr(sys,'path',list(sys.path))
    output=tmp_path/'output';output.mkdir();(output/'drawings.pdf').write_bytes(b'controlled synthetic PDF')
    request={'pages':[{'page':[139.5,146.25],'canvas':[119.5,126.25],'origin':[10,10]}],
        'page_slack_pt':2,'max_bytes':1000,'max_frame_pixels':200000,'max_image_bytes':10000}
    (tmp_path/'request.json').write_text(json.dumps(request),encoding='utf-8')
    class Page:
        rect=fitz.Rect(0,0,139.49292,height)
        def get_bboxlog(self):return [('stroke-path',(14,14,16,16))]
        def get_pixmap(self,**kwargs):
            assert expected==0,'page limit must run before raster allocation'
            size=(math.ceil(self.rect.width*2),math.ceil(self.rect.height*2))
            image=Image.new('RGB',size,'white');image.putpixel((30,30),(0,0,0))
            return SimpleNamespace(width=size[0],height=size[1],samples=image.tobytes())
    class PDF(list):
        def __enter__(self):return self
        def __exit__(self,*args):return False
    module=SimpleNamespace(open=lambda path:PDF([Page()]),Rect=fitz.Rect,Matrix=fitz.Matrix)
    monkeypatch.setitem(sys.modules,'fitz',module)
    monkeypatch.setattr(worker.subprocess,'run',lambda *args,**kwargs:SimpleNamespace(returncode=0))
    monkeypatch.setattr(worker.subprocess,'CREATE_NO_WINDOW',0,raising=False)
    monkeypatch.setattr(sys,'stdin',SimpleNamespace(buffer=BytesIO(b'G')))
    monkeypatch.setattr(sys,'argv',['worker',str(tmp_path),'engine',str(tmp_path)])
    assert worker.main()==expected
    if expected==0:
        with Image.open(output/'image-0.png') as image:assert image.size==(239,253)
    else:assert not (output/'image-0.png').exists()
