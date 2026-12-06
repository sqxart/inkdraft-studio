"""Absolute-value delimiters from the selected handwritten font, not rules."""
import copy,hashlib
import numpy as np
from .engine import Box,Shape,stable_seed

def validate(choice):
    if (not isinstance(choice,dict) or set(choice)!={'model','source_id','font_sha256'}
        or choice['model']!='native-handwritten-abs-v1'):
        raise ValueError('Native absolute rule needs model and explicit source fingerprint')
    return copy.deepcopy(choice)

def native_absolute_box(inner,ink,size,seed,natural):
    choice=validate(ink.profile['private_absolute_rule']);source=ink.math_ink
    if (choice['source_id']!=source.profile.get('source_id') or
        choice['font_sha256']!=source.profile['font_sha256'] or not source.raw('|')):
        raise ValueError('Native absolute source/glyph fingerprint mismatch')
    points=np.concatenate([p for s in inner.shapes for p in s.contours])
    pen=max((max(s.stroke,s.outline_width) for s in inner.shapes),default=0)*.5
    top=max(.2,float(points[:,1].min()-pen-.55))
    bottom=min(inner.height-.2,float(points[:,1].max()+pen+.55))
    if bottom<=top:raise ValueError('Absolute-value content has no positive ink height')
    shapes=[];records=[];traces=[]
    for side,center in [('left',.65),('right',inner.width+4.15)]:
        bar=source.glyph('|',size,stable_seed(seed,'native-absolute',side),natural,False,True)
        native=np.concatenate([p for s in bar.shapes for p in s.contours]);lo=native.min(0);hi=native.max(0)
        height=float(hi[1]-lo[1]);delta=bottom-top-height
        low=lo[1]+height*.20;high=lo[1]+height*.80
        if 1+delta/(high-low)<=0:raise ValueError('Absolute value is too short for its native terminal strokes')
        fitted=[]
        for s in bar.shapes:
            if s.stroke or s.image is not None:raise ValueError('Native absolute delimiter must be a filled handwritten outline')
            contours=[]
            for p in s.contours:
                q=p.copy();q[:,1]+=delta*np.clip((q[:,1]-low)/(high-low),0,1)
                q[:,0]+=center-float((lo[0]+hi[0])/2);q[:,1]+=top-lo[1];contours.append(q)
            fitted.append(Shape(contours,0,None,s.outline_width))
        digest=hashlib.sha256(b''.join(p.tobytes() for s in fitted for p in s.contours)).hexdigest()
        detail={'model':choice['model'],'side':side,'source_character':'|',
                'source_sha256':source.profile['font_sha256'],'native_terminal_shapes_retained':True,
                'horizontal_scale':1.,'middle_extension_pt':float(delta),'filled_native_outline':True}
        records.extend(dict(r,source_geometry_sha256=r['geometry_sha256'],geometry_sha256=digest,
                            structural_abs=copy.deepcopy(detail)) for r in bar.records)
        shapes+=fitted;traces.append(detail)
    moved=inner.shifted(2.4,0)
    trace={'role':'absolute-value','model':choice['model'],'seed':int(seed),
           'source_sha256':source.profile['font_sha256'],'source_character':'|',
           'bars':traces,'top_pt':top,'bottom_pt':bottom,'inner_translation':[2.4,0],
           'outer_metrics_preserved':True,'no_geometric_rule_substitution':True}
    if not hasattr(ink,'_absolute_rule_trace'):ink._absolute_rule_trace=[]
    ink._absolute_rule_trace.append(trace)
    return Box(inner.width+4.8,inner.height,inner.baseline,shapes+moved.shapes,records+moved.records)
