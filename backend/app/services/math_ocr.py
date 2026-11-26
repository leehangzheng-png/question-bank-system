"""Optional offline CPU formula OCR; called only inside the protected PDF worker."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics

ENGINE = 'pix2text-1.1.7-mfr-1.5'
MANIFEST = Path(__file__).with_name('math_ocr_models.json')
DEFAULT_ROOT = Path(__file__).resolve().parents[2] / '.runtime/math-ocr/models'
FALLBACK = '〔公式见原题图〕'
_QUESTION = re.compile(r'^\s*(\d{1,3})[.．、，,:：]')
_CHOICE_LABEL = re.compile(r'^([A-D])[.．、。]$',re.IGNORECASE)


def _box(item):
    points=item['position']
    return min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)


def _section(text):
    match=re.match(r'^[一二三四五六七八九十]+[、.．]\s*(选择|单选|多选|填空|解答|简答|判断)题',text)
    return (match[1] in ('选择','单选','多选')) if match else None


def rapid_option_ocr(engine,image):
    # Full-page detection deliberately enlarges small writing. That same
    # minimum-short-side policy can turn an 80x2400 option strip into a
    # 2000x60000 tensor. Bound the detector's *long* side for local re-reads.
    from rapidocr_onnxruntime.ch_ppocr_det.utils import DetPreProcess
    detector=engine.text_det
    previous=detector.get_preprocess
    def preprocess(pixels):
        height,width=pixels.shape[:2]
        scale=min(2000/min(height,width),4000/max(height,width),
                  (4_000_000/(height*width))**.5)
        limit,mode=(min(height,width)*scale,'min') if scale>=1 else (max(height,width)*scale,'max')
        return DetPreProcess(limit,mode,detector.mean,detector.std)(pixels)
    detector.get_preprocess=lambda _:preprocess
    try:
        return engine(image)
    finally:
        detector.get_preprocess=previous


def graphic_option_boxes(pieces,top,bottom,width,image=None):
    """Only four isolated horizontal labels, no formula/text options guessed."""
    labels={}
    headers=[]
    for part in pieces:
        x,y,right,end=_box(part)
        if y<top-2 or y>=bottom: continue
        text=part['text'].strip()
        if _QUESTION.match(text):
            headers.append(end);continue
        label=_CHOICE_LABEL.fullmatch(text)
        if not label or label[1].upper() in labels:
            return []
        labels[label[1].upper()]=(x,y,right,end)
    if set(labels)!=set('ABCD') or not headers: return []
    ordered=[labels[c] for c in 'ABCD']
    heights=[b[3]-b[1] for b in ordered]
    if (any(a[2]>=b[0] for a,b in zip(ordered,ordered[1:]))
            or max(b[1] for b in ordered)-min(b[1] for b in ordered)>statistics.median(heights)):
        return []
    # Label height says nothing about the height of a diagram above it.
    # Preserve the entire strip following the detected question heading.
    crop_top=max(headers)+2
    crop_bottom=bottom-3
    if crop_top>=crop_bottom: return []
    centers=[(b[0]+b[2])/2 for b in ordered]
    spacing=statistics.median(b-a for a,b in zip(centers,centers[1:]))
    boundaries=[max(0,centers[0]-spacing/2),
                *[(a+b)/2 for a,b in zip(centers,centers[1:])],min(width,centers[-1]+spacing/2)]
    if image is not None:
        import numpy as np
        # Labels may be centred below a diagram or sit at its left. Locate
        # actual white gutters rather than assuming either alignment.
        ink=np.asarray(image.convert('L').crop((0,int(crop_top),int(width),int(crop_bottom))))<100
        occupied=ink.any(axis=0)
        cuts=[]
        for left,right in zip(ordered,ordered[1:]):
            start,end=int(left[2])+3,int(right[0])-3
            runs=[];begin=None
            for x in range(start,end+1):
                blank=x<end and not occupied[x]
                if blank and begin is None: begin=x
                if not blank and begin is not None:
                    runs.append((x-begin,(x+begin)/2));begin=None
            if not runs or max(runs)[0]<4: return []
            cuts.append(max(runs)[1])
        used=np.flatnonzero(occupied)
        if not len(used): return []
        boundaries=[max(0,int(used[0])-3),*cuts,min(width,int(used[-1])+4)]
    return [{'label':label,'bbox':[boundaries[i],crop_top,boundaries[i+1],crop_bottom]}
            for i,label in enumerate('ABCD')]


def supplemental_label(part,peers):
    text=part['text'].strip().upper();score=float(part['score'])
    match=_CHOICE_LABEL.fullmatch(text)
    if match and score>=.9: return match[1]
    if not re.fullmatch('[A-D]',text) or score<.95: return None
    known={m[1].upper():_box(p) for p in peers
           if (m:=_CHOICE_LABEL.fullmatch(p['text'].strip()))}
    if set(known)!=set('ABCD')-{text}: return None
    ordered=sorted(known.items())
    spacing=statistics.median(((b[0]+b[2]-a[0]-a[2])/2)/(ord(cb)-ord(ca))
        for (ca,a),(cb,b) in zip(ordered,ordered[1:]))
    if spacing<=0: return None
    height=statistics.median(b[3]-b[1] for b in known.values())
    baseline=statistics.median((b[1]+b[3])/2 for b in known.values())
    expected=statistics.median((b[0]+b[2])/2+(ord(text)-ord(c))*spacing for c,b in known.items())
    x,y,right,bottom=_box(part)
    if (abs((x+right)/2-expected)<=spacing*.3
            and abs((y+bottom)/2-baseline)<=height*.6
            and height*.5<=bottom-y<=height*2): return text
    return None


def supplement_options(engine,image,pieces,in_choice):
    """Re-read only incomplete choice regions, never overwrite math recognition."""
    import numpy as np
    pieces=list(pieces)
    events=sorted(pieces,key=lambda p:_box(p)[1])
    boundaries=[]
    for part in events:
        mode=_section(part['text'].strip())
        if mode is not None:
            in_choice=mode
            boundaries.append((_box(part)[1],None,False))
        match=_QUESTION.match(part['text'].strip())
        if match and _box(part)[0]<image.width*.35:
            boundaries.append((_box(part)[1],match[1],in_choice))
    graphics={}
    for i,(top,number,choice) in enumerate(boundaries):
        if not choice or number is None: continue
        bottom=boundaries[i+1][0] if i+1<len(boundaries) else image.height*.94
        if bottom<=top: continue
        region=[p for p in pieces if top<=_box(p)[1]<bottom]
        labels={m[1].upper() for p in region if (m:=re.match(r'^([A-D])[.．、。]',p['text'].strip(),re.IGNORECASE))}
        if labels!=set('ABCD'):
            left=max(0,min((_box(p)[0] for p in region),default=0)-20)
            right=min(image.width,image.width*.92)
            # A bounded recognition copy; no extra native process/model.
            zoom=min(2.,(8_000_000/((right-left)*(bottom-top)))**.5,2400/(right-left))
            for attempt in range(3):
                found=[p for p in pieces if top<=_box(p)[1]<bottom and
                       re.match(r'^[A-D][.．、。]',p['text'].strip(),re.IGNORECASE)]
                crop_top,crop_bottom=top,bottom
                if attempt and found:
                    crop_top=max(top,min(_box(p)[1] for p in found)-20)
                    crop_bottom=min(bottom,max(_box(p)[3] for p in found)+20)
                elif attempt==1:
                    crop_top=top+(bottom-top)*.55
                elif attempt: break
                # Small labels under graphic options need a closer read.
                # Overlapping tiles give resolution without one huge tensor;
                # only recognized A-D labels are accepted, never inferred.
                tiles=[(left,right)] if not attempt else [(max(left,left+(right-left)*i/4-20),
                    min(right,left+(right-left)*(i+1)/4+20)) for i in range(4)]
                for tile_left,tile_right in tiles:
                    crop=image.crop((int(tile_left),int(crop_top),int(tile_right),int(crop_bottom)))
                    crop=crop.resize((max(1,round(crop.width*zoom)),max(1,round(crop.height*zoom))))
                    for part in engine.text_ocr.ocr(np.asarray(crop)):
                        position=np.asarray(part['position'],dtype=float)/zoom+[int(tile_left),int(crop_top)]
                        candidate={**part,'position':position}
                        label=supplemental_label(candidate,[p for p in pieces if top<=_box(p)[1]<bottom])
                        if not label or label in labels: continue
                        pieces.append({'text':label+'.','type':'text','score':float(part['score']),'position':position})
                        labels.add(label)
                if labels==set('ABCD'): break
            region=[p for p in pieces if top<=_box(p)[1]<bottom]
        crops=graphic_option_boxes(region,top,bottom,image.width,image)
        if crops: graphics[number]=crops
    return pieces,graphics


def validate_models(root):
    root = Path(root)
    if not root.is_absolute():
        raise ValueError('math model root must be absolute')
    for entry in json.loads(MANIFEST.read_text(encoding='utf-8'))['files']:
        path = root / entry['path']
        if (any(parent.is_symlink() for parent in (path, *path.parents))
                or not path.is_file() or path.stat().st_size != entry['size']):
            raise ValueError('math model missing or invalid')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                raise ValueError('math model digest mismatch')
    return root


def resolve_model_root(config):
    from app.config import application_path
    # The 200MB digest check belongs in the protected worker, not the API's
    # event loop. Native text PDFs do not need the optional models at all.
    return str(application_path(config.MATH_OCR_MODEL_DIR) if config.MATH_OCR_MODEL_DIR else DEFAULT_ROOT)


def _formula(source):
    # A converter can silently consume an unmatched environment: verify it
    # before using the shared bounded MathML validation (no font rendering).
    environments = []
    for match in re.finditer(r'\\(begin|end)\{([^{}]+)\}', source):
        kind, name = match.groups()
        if kind == 'begin':
            environments.append(name)
        elif not environments or environments.pop() != name:
            return FALLBACK
    if environments or '$' in source:
        return FALLBACK
    try:
        from app.services.exporters.math_validation import checked_mathml
        checked_mathml(source, False)
    except Exception:
        # Untrusted recognizer text is never promoted to a valid formula.
        # Every result keeps its original question image for correction.
        return FALLBACK
    return f'${source}$'


def merge_lines(pieces, width, height):
    """Join by physical baseline then x; model line ids can mix unrelated rows."""
    if len(pieces) > 5000:
        raise ValueError('math OCR line budget exceeded')
    segments = []
    counts = {'formula_count': 0, 'formula_fallback_count': 0}
    for item in pieces:
        points = item['position']
        if (len(points) != 4 or any(len(p) != 2 or not all(math.isfinite(float(v)) for v in p)
                                   for p in points)):
            raise ValueError('invalid math OCR geometry')
        x, y = min(p[0] for p in points), min(p[1] for p in points)
        right, bottom = max(p[0] for p in points), max(p[1] for p in points)
        if not (0 <= x < right <= width+1 and 0 <= y < bottom <= height+1):
            raise ValueError('invalid math OCR geometry')
        text = item['text'].strip()
        if not text:
            continue
        # Formula detection occasionally classifies an option label as math.
        label = re.fullmatch(r'(?:\\(?:mathbf|mathrm)\{)?\s*([A-Da-d])\s*[.．、。]\s*\}?', text)
        if label:
            text = label[1].upper() + '.'
        elif item['type'] != 'text':
            counts['formula_count'] += 1
            text = _formula(text)
            counts['formula_fallback_count'] += text == FALLBACK
        else:
            # Scans often confuse opening/closing Chinese quotes. Canonical
            # straight quotes are line-local in the shared literal parser,
            # so a wrong glyph cannot hide a later generated question marker.
            text = text.translate(str.maketrans({'“':'"','”':'"','「':'"','」':'"',
                                                '‘':"'",'’':"'",'『':"'",'』':"'"}))
            text = re.sub(r'^([A-Da-d])[．、。.]', lambda m:m[1].upper()+'.', text)
            # A comma confused with a question stop, only at the left body
            # margin and followed by prose; decimal numbers remain intact.
            if x < width*.35:
                text = re.sub(r'^(\d{1,3})[，,](?=[^\d\s])', r'\1.', text)
        score = float(item.get('score', 0))
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError('invalid math OCR confidence')
        segments.append((x,y,right,bottom,text,score))
    rows = []
    for segment in sorted(segments,key=lambda s:((s[1]+s[3])/2,s[0])):
        x,y,right,bottom,_,_ = segment
        cy, h = (y+bottom)/2, bottom-y
        candidate = next((row for row in reversed(rows[-8:])
                          if abs(cy-row['cy']) <= .4*min(h,row['height'])
                          and (max(h,row['height']) <= 2*min(h,row['height'])
                               or any(max(0,x-part[2],part[0]-right) <= 3*min(h,row['height'])
                                      for part in row['parts']))), None)
        if candidate is None:
            rows.append({'cy':cy,'height':h,'parts':[segment]})
        else:
            candidate['parts'].append(segment)
    lines = []
    for row in rows:
        parts = sorted(row['parts'],key=lambda s:s[0])
        # A small diagram label to the left cannot become a question prefix.
        split = next((i for i,s in enumerate(parts) if i and
                      re.match(r'^\d{1,3}\s*[.．、:：]',s[4]) and
                      parts[i-1][2] < s[0]-row['height']*1.5), None)
        groups = [parts] if split is None else [parts[:split],parts[split:]]
        for group in groups:
            x,y = min(s[0] for s in group),min(s[1] for s in group)
            right,bottom = max(s[2] for s in group),max(s[3] for s in group)
            lines.append([[[x,y],[right,y],[right,bottom],[x,bottom]],
                          ' '.join(s[4] for s in group), min(s[5] for s in group)])
    return sorted(lines,key=lambda line:(line[0][0][1],line[0][0][0])), counts


def create_engine(root):
    from app.exceptions import BadRequestError
    try:
        root = validate_models(root)
    except (OSError, ValueError) as exc:
        raise BadRequestError('数学OCR模型缺失或损坏，请运行tools/setup_math_ocr.py检查模型') from exc
    # Explicit local paths and offline flags prevent model discovery/download
    # in an upload request. Cache writes stay in the worker's private temp dir.
    for key in ('PIX2TEXT_HOME','CNOCR_HOME','CNSTD_HOME','HF_HOME','TORCH_HOME','YOLO_CONFIG_DIR'):
        os.environ[key] = str(Path(os.environ.get('TEMP', '.')) / 'math-ocr-cache' / key)
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',
                      HF_HUB_DISABLE_XET='1',OMP_NUM_THREADS='2',MKL_NUM_THREADS='2',
                      YOLO_AUTOINSTALL='false',YOLO_OFFLINE='true')
    import socket
    def offline(*args, **kwargs):
        raise OSError('Math OCR worker is offline')
    socket.socket.connect = offline
    socket.socket.connect_ex = offline
    socket.create_connection = offline
    import torch
    torch.set_num_threads(2)
    import onnxruntime as ort
    from pix2text.text_formula_ocr import TextFormulaOCR
    from pix2text.formula_detector import MathFormulaDetector
    from pix2text.latex_ocr import LatexOCR
    from pix2text.ocr_engine import TextOcrEngine
    from rapidocr_onnxruntime import RapidOCR
    import cv2
    import numpy as np

    class RapidAdapter(TextOcrEngine):
        name = 'rapidocr'

        def __init__(self):
            self.languages = ('en','ch_sim')
            self.engine = RapidOCR(intra_op_num_threads=2,inter_op_num_threads=2,det_limit_side_len=2000)

        def detect_only(self,img,**kwargs):
            boxes,_ = self.engine.text_det(cv2.cvtColor(img,cv2.COLOR_RGB2BGR))
            return {'detected_texts':[{'position':b} for b in boxes]} if boxes is not None else {'detected_texts':[]}

        def recognize_only(self,img,**kwargs):
            result,_ = self.engine.text_rec([cv2.cvtColor(img,cv2.COLOR_RGB2BGR)])
            return {'text':result[0][0],'score':float(result[0][1])} if result else {'text':'','score':0.0}

        def ocr(self,img,**kwargs):
            result,_ = rapid_option_ocr(self.engine,cv2.cvtColor(img,cv2.COLOR_RGB2BGR))
            return [{'text':r[1],'score':float(r[2]),'position':np.asarray(r[0])} for r in result or []]

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 2
    return TextFormulaOCR(text_ocr=RapidAdapter(), spellchecker=None,
        mfd=MathFormulaDetector(device='cpu',model_path=root/'mfd-1.5-onnx/pix2text-mfd-1.5.onnx'),
        latex_ocr=LatexOCR(device='cpu',model_dir=root/'mfr-1.5-onnx',
            more_processor_configs={'local_files_only':True},
            more_model_configs={'provider':'CPUExecutionProvider','session_options':options,'local_files_only':True}))
