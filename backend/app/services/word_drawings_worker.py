"""No native imports or Office process before the parent's Job/GO handshake."""
import json
import math
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import threading


def main():
    timer=threading.Timer(5,lambda:os._exit(124));timer.daemon=True;timer.start()
    if sys.stdin.buffer.read(1)!=b'G':return 125
    timer.cancel()
    work,engine,site=map(Path,sys.argv[1:])
    request=json.loads((work/'request.json').read_text(encoding='utf-8'))
    result=subprocess.run([str(engine),'-env:UserInstallation='+(work/'profile').as_uri(),
        '--headless','--nologo','--nodefault','--norestore','--convert-to','pdf:writer_pdf_Export',
        '--outdir',str(work/'output'),str(work/'drawings.docx')],stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,check=False)
    if result.returncode:return 126
    pdf=work/'output/drawings.pdf'
    if not pdf.is_file() or pdf.stat().st_size>request['max_bytes']:return 127
    sys.path.insert(0,str(site))
    import fitz
    from PIL import Image,ImageChops
    with fitz.open(pdf) as document:
        if len(document)!=len(request['pages']):return 128
        for index,(page,expected) in enumerate(zip(document,request['pages'])):
            if any(abs(actual-wanted)>request['page_slack_pt'] for actual,wanted in zip((page.rect.width,page.rect.height),expected['page'])):return 129
            # A PDF stroke bbox may include ten times its width for miter
            # joins. Prove actual ink against an overscanned page instead.
            visible_page=page.rect+(-10,-10,10,10)
            for _,box in page.get_bboxlog():
                if not all(math.isfinite(value) for value in box):return 130
                rectangle=fitz.Rect(box)
                if not rectangle.is_empty and not visible_page.contains(rectangle):return 130
            if expected.get('embedded_raster') and not page.get_image_info():return 133
            predicted=math.ceil(page.rect.width*2)*math.ceil(page.rect.height*2)
            if predicted>request['max_frame_pixels']:return 131
            pixmap=page.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False)
            if pixmap.width*pixmap.height>request['max_frame_pixels']:return 131
            rgb=Image.frombytes('RGB',(pixmap.width,pixmap.height),pixmap.samples)
            left,top=(round(value*2) for value in expected['origin'])
            width,height=(math.ceil(value*2) for value in expected['canvas'])
            crop=(left,top,left+width,top+height)
            if crop[2]>rgb.width or crop[3]>rgb.height:return 129
            outside=rgb.copy();outside.paste('white',crop)
            if ImageChops.difference(outside,Image.new('RGB',rgb.size,'white')).getbbox() is not None:return 130
            output=BytesIO();rgb.crop(crop).save(output,format='PNG',dpi=(144,144));png=output.getvalue()
            if len(png)>request['max_image_bytes']:return 132
            (work/f'output/image-{index}.png').write_bytes(png)
    return 0


if __name__=='__main__':raise SystemExit(main())
