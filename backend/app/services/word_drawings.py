"""Render validated pure-vector groups as one owned, bounded Office batch."""
from io import BytesIO
import json
import math
from pathlib import Path
import subprocess
import sys

from PIL import Image

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.image_validation import validate_image
from app.services.office_conversion import office_workspace,run_office
from app.services.word_drawing_fragments import collect_fragments,build_fragment_document,PAGE_SLACK_PT

_WORKER=Path(__file__).with_name('word_drawings_worker.py')


class WordDrawingRenderer:
    def __init__(self,body,*,max_images,budget,part=None):
        self.fragments=collect_fragments(body,max_images=max_images,budget=budget,part=part)
        self._indices={fragment.node:index for index,fragment in enumerate(self.fragments)}
        self._images=None

    def contains(self,node):
        return node in self._indices

    def image(self,node):
        if node not in self._indices:
            raise BadRequestError('Word组合图没有可读取的图形内容')
        if self._images is None:self._render()
        return self._images[self._indices[node]]

    def _render(self):
        with office_workspace(prefix='qbank-drawings-') as (engine,work):
            pages=build_fragment_document(self.fragments,work/'drawings.docx')
            maximum=min(8,settings.MAX_UPLOAD_SIZE_MB)*1024**2
            (work/'request.json').write_text(json.dumps({'pages':pages,
                'page_slack_pt':PAGE_SLACK_PT,
                'max_bytes':settings.SMART_DOC_MAX_UPLOAD_MB*1024**2,
                'max_image_bytes':maximum,'max_frame_pixels':settings.IMAGE_MAX_FRAME_PIXELS}),encoding='utf-8')
            try:
                run_office(engine,work,settings.OFFICE_CONVERT_TIMEOUT_SECONDS,worker=_WORKER,
                    extra_args=(Path(sys.prefix)/'Lib/site-packages',))
            except (OSError,subprocess.SubprocessError,BadRequestError) as exc:
                raise BadRequestError('Word组合图转换失败或超时；请转为PNG图片后导入') from exc
            files=list((work/'output').glob('image-*.png'))
            if len(files)!=len(pages):
                raise BadRequestError('Word组合图转换输出数量不完整，请转为PNG图片后导入')
            images=[]
            for index,page in enumerate(pages):
                output=work/f'output/image-{index}.png'
                if not output.is_file() or output.is_symlink():
                    raise BadRequestError('Word组合图转换输出不完整')
                if output.stat().st_size>maximum:
                    raise PayloadTooLargeError('Word组合图输出图片超过字节上限')
                png=output.read_bytes()
                if validate_image(png)!='png':
                    raise BadRequestError('Word组合图转换输出不是PNG图片')
                with Image.open(BytesIO(png),formats=['PNG']) as image:
                    expected=tuple(math.ceil(value*2) for value in page['canvas'])
                    if any(abs(actual-wanted)>1 for actual,wanted in zip(image.size,expected)):
                        raise BadRequestError('Word组合图转换输出尺寸不一致')
                    if image.convert('L').getextrema()[0]==255:
                        raise BadRequestError('Word组合图未生成可见内容，请转为PNG图片后导入')
                images.append(png)
            self._images=images
