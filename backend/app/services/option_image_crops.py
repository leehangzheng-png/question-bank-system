"""Validate visual locations and crop original pixels; no network or file side effects."""
from __future__ import annotations

from io import BytesIO
import math
import cv2
import numpy as np
from PIL import Image
from app.services.image_validation import validate_image


def _components(data):
    validate_image(data)
    with Image.open(BytesIO(data)) as source:
        if getattr(source,'n_frames',1)!=1:raise ValueError('animated source')
        rgba=source.convert('RGBA');image=Image.new('RGB',source.size,'white')
        image.paste(rgba,mask=rgba.getchannel('A'))
    rgb=np.asarray(image).astype(np.int16)
    # Ignore pale gray watermark connections but retain saturated colored figures.
    foreground=((np.min(rgb,axis=2)<160) | ((np.max(rgb,axis=2)-np.min(rgb,axis=2)>35)
                & (np.min(rgb,axis=2)<235))).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(foreground,8)
    components={index:(int(x),int(y),int(x+bw),int(y+bh))
                for index,(x,y,bw,bh,area) in enumerate(stats[1:],1) if area>=3}
    largest=sorted(components,key=lambda index:int(stats[index,4]),reverse=True)[:32]
    return image,components,set(largest)


def describe_regions(data: bytes, request_size: tuple[int,int]) -> list[dict]:
    """Stable original component IDs and request-pixel bounds; at most 32 per image."""
    image,components,offered=_components(data)
    sx,sy=request_size[0]/image.width,request_size[1]/image.height
    return [{'region_id':index,'bbox':[round(c[0]*sx),round(c[1]*sy),round(c[2]*sx),round(c[3]*sy)]}
            for index,c in components.items() if index in offered]


def crop_options(sources: dict[int, bytes], request_sizes: dict[int, tuple[int,int]],
                 locations: list[dict], option_count: int) -> list[dict]:
    if not isinstance(locations,list) or not 1<=len(locations)<=option_count<=8:
        raise ValueError('invalid option location count')
    seen=set(); plans=[]
    for loc in locations:
        label=loc.get('label'); parent=loc.get('image_index')
        if (label not in list('ABCDEFGH')[:option_count] or label in seen
                or type(parent) is not int or parent not in sources
                or loc.get('coordinate_space')!='pixels'
                or loc.get('image_size')!=list(request_sizes[parent])):
            raise ValueError('invalid option source/label/coordinate space')
        seen.add(label)
        box=loc.get('bbox')
        if (not isinstance(box,list) or len(box)!=4
                or any(type(v) not in (int,float) or not math.isfinite(v) for v in box)):
            raise ValueError('invalid option coordinates')
        w,h=request_sizes[parent]; x0,y0,x1,y1=box
        if not (0<=x0<x1<=w and 0<=y0<y1<=h) or min(x1-x0,y1-y0)<4:
            raise ValueError('option location outside image')
        ids=loc.get('region_ids')
        if ids is not None and (not isinstance(ids,list) or not 1<=len(ids)<=32
                                or any(type(i) is not int for i in ids) or len(set(ids))!=len(ids)):
            raise ValueError('invalid selected region ids')
        plans.append({'label':label,'parent_image_index':parent,'request_bbox':box,'region_ids':ids})
    # Refuse even slightly overlapping candidates instead of guessing order.
    def overlaps(a,b):
        return min(a[2],b[2])>max(a[0],b[0]) and min(a[3],b[3])>max(a[1],b[1])
    for i,a in enumerate(plans):
        for b in plans[i+1:]:
            if a['parent_image_index']==b['parent_image_index'] and overlaps(a['request_bbox'],b['request_bbox']):
                raise ValueError('overlapping option locations')
    results=[]
    for parent,data in sources.items():
        group=[p for p in plans if p['parent_image_index']==parent]
        if not group:continue
        image,region_map,offered=_components(data)
        w,h=image.size; rw,rh=request_sizes[parent]; sx,sy=w/rw,h/rh
        components=list(region_map.values())
        used_ids=set()
        if any(p['region_ids'] is not None for p in group):
            if any(p['region_ids'] is None for p in group):raise ValueError('incomplete region selection group')
            for plan in group:
                ids=set(plan['region_ids'])
                if not ids<=offered or ids&used_ids:raise ValueError('unknown or reused region')
                used_ids.update(ids)
                selected=[region_map[index] for index in ids]
                raw=plan['request_bbox'];box=[raw[0]*sx,raw[1]*sy,raw[2]*sx,raw[3]*sy]
                bounds=[min(c[0] for c in selected),min(c[1] for c in selected),max(c[2] for c in selected),max(c[3] for c in selected)]
                if not overlaps(bounds,box):raise ValueError('selected region disagrees with location')
                tolerance_x=max(6*sx,(bounds[2]-bounds[0])*.1)
                tolerance_y=max(6*sy,(bounds[3]-bounds[1])*.1)
                if any(abs(bounds[i]-box[i])>(tolerance_x if i%2==0 else tolerance_y) for i in range(4)):
                    raise ValueError('selected region extent disagrees with location')
                pad=max(2,round(3*max(sx,sy)))
                bounds=[max(0,bounds[0]-pad),max(0,bounds[1]-pad),min(w,bounds[2]+pad),min(h,bounds[3]+pad)]
                out=BytesIO();image.crop(tuple(bounds)).save(out,format='PNG')
                encoded=out.getvalue();validate_image(encoded)
                results.append({'label':plan['label'],'parent_image_index':parent,'bbox':bounds,'data':encoded})
            continue
        # Tight/shifted candidates may intersect a neighboring figure. Establish unique
        # foreground anchors first, then derive separators from the real figure centers.
        anchors=[]
        for plan in group:
            raw=plan['request_bbox']; box=[raw[0]*sx,raw[1]*sy,raw[2]*sx,raw[3]*sy]
            ranked=[]
            for index,c in enumerate(components):
                if not overlaps(c,box):continue
                overlap=(min(c[2],box[2])-max(c[0],box[0]))*(min(c[3],box[3])-max(c[1],box[1]))
                ranked.append((overlap,index))
            ranked.sort(reverse=True)
            if not ranked or (len(ranked)>1 and ranked[0][0]<ranked[1][0]*1.3):
                raise ValueError('ambiguous or blank option location')
            anchor=ranked[0][1]
            if anchor in anchors:raise ValueError('multiple options share figure')
            anchors.append(anchor)
            plan['anchor']=components[anchor]
        for plan in group:
            raw=plan['request_bbox']
            box=[raw[0]*sx,raw[1]*sy,raw[2]*sx,raw[3]*sy]
            anchor=plan['anchor']
            cx,cy=(anchor[0]+anchor[2])/2,(anchor[1]+anchor[3])/2
            cell=[0.,0.,float(w),float(h)]
            for other in group:
                if other is plan:continue
                ob=other['anchor']
                ox,oy=(ob[0]+ob[2])/2,(ob[1]+ob[3])/2
                if abs(cy-oy)<min(anchor[3]-anchor[1],ob[3]-ob[1])*0.6:
                    if ox>cx:cell[2]=min(cell[2],(cx+ox)/2)
                    else:cell[0]=max(cell[0],(cx+ox)/2)
                if abs(cx-ox)<min(anchor[2]-anchor[0],ob[2]-ob[0])*0.6:
                    if oy>cy:cell[3]=min(cell[3],(cy+oy)/2)
                    else:cell[1]=max(cell[1],(cy+oy)/2)
            seed=[anchor]
            if not seed:raise ValueError('blank option location')
            # Include nearby disconnected strokes, bounded by this option's neighboring cells.
            margin=max(5*max(sx,sy),min(box[2]-box[0],box[3]-box[1])*0.10)
            extent=[min(c[0] for c in seed),min(c[1] for c in seed),max(c[2] for c in seed),max(c[3] for c in seed)]
            nearby=[c for c in components if overlaps(c,[extent[0]-margin,extent[1]-margin,extent[2]+margin,extent[3]+margin])
                    and c[0]>=cell[0] and c[1]>=cell[1] and c[2]<=cell[2] and c[3]<=cell[3]]
            # An external narrow, tall component may be an option letter. Never
            # silently choose between a label and a detached figure stroke.
            if any(c not in seed and (c[2]-c[0])<(anchor[2]-anchor[0])*.15
                   and (c[3]-c[1])>(anchor[3]-anchor[1])*.15
                   and (c[3]-c[1])>(c[2]-c[0])*1.5 for c in nearby):
                raise ValueError('ambiguous neighboring letter or stroke')
            if any(c[0]<cell[0] or c[1]<cell[1] or c[2]>cell[2] or c[3]>cell[3] for c in seed):
                raise ValueError('figure crosses neighboring option')
            full=seed+nearby
            bounds=[min(c[0] for c in full),min(c[1] for c in full),max(c[2] for c in full),max(c[3] for c in full)]
            if bounds[2]-bounds[0]>(box[2]-box[0])*3 or bounds[3]-bounds[1]>(box[3]-box[1])*3:
                raise ValueError('unreliable figure extent')
            pad=max(2,round(3*max(sx,sy)))
            bounds=[max(math.ceil(cell[0]),bounds[0]-pad),max(math.ceil(cell[1]),bounds[1]-pad),
                    min(math.floor(cell[2]),bounds[2]+pad),min(math.floor(cell[3]),bounds[3]+pad)]
            out=BytesIO();image.crop(tuple(bounds)).save(out,format='PNG')
            encoded=out.getvalue();validate_image(encoded)
            results.append({'label':plan['label'],'parent_image_index':parent,'bbox':bounds,'data':encoded})
    for i,a in enumerate(results):
        for b in results[i+1:]:
            if a['parent_image_index']==b['parent_image_index'] and overlaps(a['bbox'],b['bbox']):
                raise ValueError('refined options overlap')
    return sorted(results,key=lambda result:result['label'])
