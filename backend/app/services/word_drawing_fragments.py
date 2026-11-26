"""Bounded pure-vector Word fragments; no relationships, fields or OLE."""
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
import math
import re
import hashlib

from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.shared import Pt
from lxml import etree

from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.word_legacy import select_alternative, MC, WP
from app.services.word_drawing_images import embedded_pictures,PIC
from app.services.word_drawing_fonts import freeze_fonts

V = '{urn:schemas-microsoft-com:vml}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
WPG = '{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}'
WPS = '{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
MAX_FRAGMENT_BYTES = 256 * 1024
MAX_BATCH_BYTES = 8 * 1024**2
MAX_NODES = 10000
MAX_DEPTH = 32
MAX_PAGE_PT = 1584
PROOF_MARGIN_PT = 10
PAGE_SLACK_PT = 2
_TAGS = {
    qn('w:'+name) for name in ('pict drawing txbxContent p pPr r rPr t br cr tab rFonts sz szCs color '
        'lang kern b bCs i iCs u spacing jc bidi overflowPunct noProof rtl vertAlign highlight shd '
        'contextualSpacing keepNext keepLines widowControl snapToGrid textAlignment').split()
}
_TAGS.update(V+name for name in 'group shape line rect roundrect oval polyline curve arc stroke fill textbox path formulas f handles h imagedata'.split())
_TAGS.update(A+name for name in ('graphic graphicData xfrm off ext chOff chExt avLst gdLst gd ahLst '
    'cxnLst cxn rect pathLst path moveTo lnTo arcTo cubicBezTo quadBezTo close pt prstGeom custGeom '
    'solidFill noFill srgbClr sysClr alpha tint shade lumMod lumOff ln miter round bevel prstDash '
    'custDash ds headEnd tailEnd style lnRef fillRef effectRef fontRef noAutofit spAutoFit normAutofit '
    'spLocks graphicFrameLocks bodyPr lstStyle p pPr r rPr t endParaRPr latin ea cs blip stretch fillRect srcRect tile picLocks').split())
_TAGS.update(PIC+name for name in 'pic nvPicPr cNvPr cNvPicPr blipFill spPr'.split())
_TAGS.update(WP+name for name in 'anchor inline simplePos positionH positionV posOffset align extent effectExtent wrapNone docPr cNvGraphicFramePr'.split())
_TAGS.update(WPG+name for name in 'wgp cNvGrpSpPr grpSpPr grpSp'.split())
_TAGS.update(WPS+name for name in 'wsp cNvPr cNvSpPr spPr txbx bodyPr style'.split())
_TAGS.add('{urn:schemas-microsoft-com:office:word}wrap')
_STYLE_NAMES = set(('position left top width height margin-left margin-top margin-right margin-bottom '
    'rotation flip z-index visibility mso-wrap-style mso-position-horizontal mso-position-horizontal-relative '
    'mso-position-vertical mso-position-vertical-relative mso-wrap-distance-left mso-wrap-distance-right '
    'mso-wrap-distance-top mso-wrap-distance-bottom v-text-anchor font-family font-size font-weight '
    'font-style text-align color').split())


def _require(condition,message='Word组合图含不支持的结构或外部内容；请转为PNG图片后导入'):
    if not condition:
        raise BadRequestError(message)


def _style(value):
    result = {}
    for item in value.lower().split(';'):
        if ':' in item:
            key,value = item.split(':',1)
            result[key.strip()] = value.strip()
    return result


def _length(value):
    match = re.fullmatch(r'(\d+(?:\.\d*)?|\.\d+)\s*(pt|pc|in|cm|mm|px)',value) if len(value)<=64 else None
    _require(match is not None,'Word组合图缺少明确的显示尺寸；请保留图片宽高后导入')
    factor = {'pt':Fraction(1),'pc':Fraction(12),'in':Fraction(72),'cm':Fraction(3600,127),
              'mm':Fraction(360,127),'px':Fraction(3,4)}[match[2]]
    points = Fraction(match[1])*factor
    _require(points>0,'Word组合图显示尺寸必须为正数')
    return points


@dataclass(frozen=True)
class DrawingFragment:
    node: object
    xml: bytes
    width_pt: Fraction
    height_pt: Fraction
    pictures: tuple = ()


def _validated(node,*,allow_images=False):
    stack=[(node,0)];count=used=0
    while stack:
        element,depth=stack.pop();count+=1
        if count>4096 or depth>MAX_DEPTH:
            raise PayloadTooLargeError('Word组合图节点或嵌套深度超过上限')
        _require(isinstance(element.tag,str) and element.tag in _TAGS)
        _require(allow_images or element.tag not in (V+'imagedata',A+'blip'))
        values=[element.tag,element.text or '',element.tail or '']
        for name,value in element.attrib.items():
            local=name.split('}')[-1].lower()
            owned_image_ref=(allow_images and (element.tag==V+'imagedata' and name==REL+'id'
                             or element.tag==A+'blip' and name==REL+'embed'))
            _require((not name.startswith(REL) or owned_image_ref) and local not in ('href','src','base','instr','macro','relid','gfxdata','ole')
                     and (not local.startswith('on') or local=='on'))
            schema_identifier=(element.tag==A+'graphicData' and name=='uri' and value in (WPG[1:-1],PIC[1:-1]))
            _require(schema_identifier or not re.search(r'(?:https?|file|ftp|smb|data|javascript):|url\s*\(|expression\s*\(',value,re.I))
            if local=='style':
                _require('\\' not in value and '@' not in value and set(_style(value))<=_STYLE_NAMES)
            values.extend((name,value))
        for value in values:
            if len(value)>MAX_FRAGMENT_BYTES:
                raise PayloadTooLargeError('Word组合图XML字节超过上限')
            used+=len(value.encode('utf-8'))
        if used>MAX_FRAGMENT_BYTES:
            raise PayloadTooLargeError('Word组合图XML字节超过上限')
        stack.extend((child,depth+1) for child in element)
    return count


def _fragment(node,*,part=None,budget=None,image_cache=None):
    count=_validated(node,allow_images=part is not None)
    clone=deepcopy(node)
    freeze_fonts(clone, part)
    count=_validated(clone,allow_images=part is not None)
    if node.tag==qn('w:pict'):
        groups=list(clone.findall(V+'group'))
        _require(len(groups)==1 and len(clone)==1)
        group=groups[0];style=_style(group.get('style',''))
        width,height=(_length(style.get(name,'')) for name in ('width','height'))
        retained={key:value for key,value in style.items() if key not in ('position','left','top','margin-left','margin-top','width','height') and not key.startswith('mso-position-')}
        retained.update({'position':'absolute','margin-left':'2pt','margin-top':'2pt',
            'width':f'{float(width):.8f}pt','height':f'{float(height):.8f}pt',
            'mso-position-horizontal-relative':'page','mso-position-vertical-relative':'page'})
        group.set('style',';'.join(f'{key}:{value}' for key,value in retained.items()))
    else:
        anchor=clone.find(WP+'anchor')
        _require(anchor is not None,'Word组合图仅支持具有明确锚点的DrawingML；请转为PNG图片后导入')
        extent=anchor.find(WP+'extent');_require(extent is not None)
        dimensions=[extent.get(name,'') for name in ('cx','cy')]
        _require(all(len(value)<=20 and re.fullmatch(r'\d+',value) and int(value)>0 for value in dimensions),'Word组合图缺少有效显示尺寸')
        width,height=(Fraction(int(value),12700) for value in dimensions)
        anchor.set('simplePos','0')
        for axis in ('H','V'):
            position=anchor.find(WP+'position'+axis)
            _require(position is not None)
            position.set('relativeFrom','page')
            for child in list(position):position.remove(child)
            etree.SubElement(position,WP+'posOffset').text='25400'
    if width+4+2*PROOF_MARGIN_PT+PAGE_SLACK_PT>MAX_PAGE_PT or height+4+2*PROOF_MARGIN_PT+PAGE_SLACK_PT>MAX_PAGE_PT:
        raise PayloadTooLargeError('Word组合图尺寸超过兼容引擎页面上限')
    etree.cleanup_namespaces(clone)
    serialized=etree.tostring(clone)
    if len(serialized)>MAX_FRAGMENT_BYTES:
        raise PayloadTooLargeError('Word组合图XML字节超过上限')
    pictures=embedded_pictures(node,part,budget,image_cache) if part is not None else ()
    return DrawingFragment(node,serialized,width,height,pictures),count


def collect_fragments(body,*,max_images,budget,part=None):
    fragments=[];total_bytes=total_nodes=0
    image_cache={}
    def walk(element):
        nonlocal total_bytes,total_nodes
        if element.tag in (qn('w:object'),qn('m:oMath'),qn('m:oMathPara')):
            return  # Owned by the equation/OLE paths, not independent drawings.
        if element.tag==MC+'AlternateContent':
            yield from walk(select_alternative(element));return
        grouped=(element.tag==qn('w:pict') and element.find(V+'group') is not None
                 or element.tag==qn('w:drawing') and next(element.iter(WPG+'wgp'),None) is not None)
        if grouped:
            yield element;return
        for child in element:yield from walk(child)
    for node in walk(body):
        if len(fragments)>=max_images:
            raise PayloadTooLargeError('Word组合图图片数量超过上限，请分批导入')
        fragment,count=_fragment(node,part=part,budget=budget,image_cache=image_cache)
        total_bytes+=len(fragment.xml);total_nodes+=count
        if total_bytes>MAX_BATCH_BYTES or total_nodes>MAX_NODES:
            raise PayloadTooLargeError('Word组合图累计XML或节点超过上限')
        # Extra pixel covers Word's twip and PDF integer-boundary rounding.
        budget.admit(math.ceil((max(72,fragment.width_pt+4+2*PROOF_MARGIN_PT)+PAGE_SLACK_PT)*2)+1,
                     math.ceil((max(72,fragment.height_pt+4+2*PROOF_MARGIN_PT)+PAGE_SLACK_PT)*2)+1)
        fragments.append(fragment)
    return fragments


def build_fragment_document(fragments,target):
    doc=Document();pages=[];parts={}
    for index,fragment in enumerate(fragments):
        section=doc.sections[0] if index==0 else doc.add_section(WD_SECTION_START.NEW_PAGE)
        width,height=float(fragment.width_pt+4),float(fragment.height_pt+4)
        page=[max(72.0,width+2*PROOF_MARGIN_PT),max(72.0,height+2*PROOF_MARGIN_PT)]
        section.page_width=Pt(page[0]);section.page_height=Pt(page[1])
        section.left_margin=section.right_margin=section.top_margin=section.bottom_margin=Pt(0)
        section.header_distance=section.footer_distance=Pt(0)
        paragraph=doc.add_paragraph()
        paragraph.paragraph_format.space_after=paragraph.paragraph_format.space_before=Pt(0)
        run=paragraph.add_run();run.font.size=Pt(1)
        element=etree.fromstring(fragment.xml)
        if element.tag==qn('w:pict'):
            group=element.find(V+'group');style=_style(group.get('style',''))
            style.update({'margin-left':f'{2+PROOF_MARGIN_PT}pt','margin-top':f'{2+PROOF_MARGIN_PT}pt'})
            group.set('style',';'.join(f'{key}:{value}' for key,value in style.items()))
        else:
            anchor=element.find(WP+'anchor')
            for axis in ('H','V'):
                anchor.find(WP+'position'+axis+'/'+WP+'posOffset').text=str((2+PROOF_MARGIN_PT)*12700)
        remap={}
        for picture in fragment.pictures:
            key=(hashlib.sha256(picture.data).digest(),picture.content_type)
            if key not in parts:
                part=Part(PackURI(f'/word/media/drawing-{len(parts)}.{picture.suffix}'),picture.content_type,picture.data,doc.part.package)
                parts[key]=part
            remap[picture.rid]=doc.part.relate_to(parts[key],RT.IMAGE)
        for child in element.iter():
            for attribute,value in list(child.attrib.items()):
                if attribute in (REL+'id',REL+'embed'):
                    _require(value in remap)
                    child.set(attribute,remap[value])
        for docpr in element.iter(WP+'docPr'):docpr.set('id',str(index+1))
        run._r.append(element)
        pages.append({'canvas':[width,height],'page':page,'origin':[float(PROOF_MARGIN_PT)]*2,
                      'embedded_raster':bool(fragment.pictures)})
    doc.save(target)
    return pages
