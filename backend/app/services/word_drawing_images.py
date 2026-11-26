"""Admit owned raster parts for composite drawings; never follow links."""
from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
import re

from PIL import Image

from app.config import settings
from app.exceptions import BadRequestError,PayloadTooLargeError
from app.services.image_validation import validate_image

V='{urn:schemas-microsoft-com:vml}'
A='{http://schemas.openxmlformats.org/drawingml/2006/main}'
PIC='{http://schemas.openxmlformats.org/drawingml/2006/picture}'
REL='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
_MIME={'png':'image/png','jpg':'image/jpeg','gif':'image/gif','bmp':'image/bmp','webp':'image/webp'}


@dataclass(frozen=True)
class EmbeddedPicture:
    rid: str
    data: bytes
    suffix: str
    content_type: str


def _require(condition):
    if not condition:
        raise BadRequestError('Word组合图嵌图关系或显示尺寸不完整；请转为PNG图片后导入')


def _dimensions(node):
    if node.tag==V+'imagedata':
        shape=next((p for p in node.iterancestors() if p.tag==V+'shape'),None)
        _require(shape is not None)
        style={}
        for declaration in shape.get('style','').lower().split(';'):
            if ':' in declaration:
                name,value=declaration.split(':',1);style[name.strip()]=value.strip()
        for name in ('width','height'):
            value=style.get(name,'')
            match=re.fullmatch(r'(\d+(?:\.\d*)?|\.\d+)\s*(?:pt|pc|in|cm|mm|px)?',value) if len(value)<=64 else None
            _require(match is not None and Fraction(match[1])>0)
    else:
        picture=next((p for p in node.iterancestors() if p.tag==PIC+'pic'),None)
        _require(picture is not None)
        extent=picture.find(PIC+'spPr/'+A+'xfrm/'+A+'ext')
        _require(extent is not None)
        _require(all(len(extent.get(key,''))<=20 and re.fullmatch(r'\d+',extent.get(key,''))
                     and int(extent.get(key))>0 for key in ('cx','cy')))


def embedded_pictures(node,part,budget,cache):
    pictures=[];seen=set()
    for element in node.iter():
        if element.tag not in (V+'imagedata',A+'blip'):continue
        _dimensions(element)
        rid=element.get(REL+('id' if element.tag==V+'imagedata' else 'embed'))
        _require(bool(rid) and part is not None)
        relation=part.rels.get(rid)
        _require(relation is not None and not relation.is_external and relation.reltype.endswith('/image'))
        target=relation.target_part;key=id(target)
        entry=cache.get(key)
        if entry is None:
            data=target.blob
            if sum(len(cached[1]) for cached in cache.values())+len(data)>settings.SMART_DOC_MAX_UPLOAD_MB*1024**2:
                raise PayloadTooLargeError('Word组合图累计嵌图字节超过上限')
            suffix=validate_image(data)
            with Image.open(BytesIO(data)) as image:
                while True:
                    budget.admit(*image.size)
                    try:image.seek(image.tell()+1)
                    except EOFError:break
            entry=(target,data,suffix)
            cache[key]=entry  # Retain target identity; Python ids cannot be reused.
        if rid not in seen:
            pictures.append(EmbeddedPicture(rid,entry[1],entry[2],_MIME[entry[2]]));seen.add(rid)
    return tuple(pictures)
