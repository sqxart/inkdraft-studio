"""Optional bounded line angle, ink tone and native-fill area variation.

This post-layout model leaves intrinsic glyph records intact and records its
actual painted geometry separately. It is not an inferred physical pen model.
"""
import hashlib
import math
import numpy as np
from .engine import Box, Shape, stable_seed

MODEL='bounded-pen-v1'
LIMITS={'row_angle_deg':.55,'ink_delta':.035,
        'fill_area_relative_variation':.06,'rule_width_relative_variation':.08}
SCALE=100000

def effect_options(profile):
    if 'pen_effects' not in profile:
        return None
    options=profile['pen_effects']
    if not isinstance(options,dict) or set(options)!={'model',*LIMITS} or options['model']!=MODEL:
        raise ValueError('Pen effects require bounded-pen-v1 and its four bounded dimensions')
    for key,limit in LIMITS.items():
        value=options[key]
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=limit:
            raise ValueError('Pen effect outside finite bounded range: '+key)
    return dict(options)

def points_hash(contours):
    return hashlib.sha256(b''.join(p.tobytes() for p in contours)).hexdigest()

def offset_contours(contours,target,size):
    """Offset fill while preserving component/hole counts; report guard limits."""
    try:
        import pyclipper as pc
    except ImportError as exc:
        raise ValueError('Pen fill variation needs optional requirements-math-weight.txt (pyclipper1.4.0)') from exc
    clip=pc.Pyclipper()
    clip.AddPaths([np.rint(p*SCALE).astype(np.int64).tolist() for p in contours],pc.PT_SUBJECT,True)
    paths=clip.Execute(pc.CT_UNION,pc.PFT_NONZERO,pc.PFT_NONZERO)
    area=sum(pc.Area(p) for p in paths)
    def topology(p):
        return (sum(pc.Area(c)>0 for c in p),sum(pc.Area(c)<0 for c in p))
    topo=topology(paths)
    if not paths or area<=0 or not math.isfinite(target) or not .4<=target<=1.12:
        raise ValueError('Invalid bounded fill-area input')
    direction=1 if target>1 else -1
    low,high,best,achieved=0.0,size*.05,paths,1.0
    for _ in range(24):
        middle=(low+high)/2
        offset=pc.PyclipperOffset(2,.002*SCALE)
        offset.AddPaths(paths,pc.JT_ROUND,pc.ET_CLOSEDPOLYGON)
        candidate=offset.Execute(direction*middle*SCALE)
        ratio=sum(pc.Area(p) for p in candidate)/area
        acceptable=ratio<=target if direction>0 else ratio>=target
        if candidate and topology(candidate)==topo and acceptable:
            low,best,achieved=middle,candidate,ratio
        else:
            high=middle
    return [np.asarray(p,dtype=float)/SCALE for p in best],{
        'target_area_ratio':float(target),'actual_area_ratio':float(achieved),'signed_offset_pt':float(direction*low),
        'components_and_holes':list(topo),'guard_limited':bool(abs(achieved-target)>.002)}

def apply_pen_effects(box,seed,key,size,leading,options,strength=1):
    """Apply once to a freshly laid out box, before bounded region alignment."""
    options=effect_options({'pen_effects':options})
    if type(strength) not in (int,float) or not math.isfinite(strength) or not 0<=strength<=1.5:
        raise ValueError('Pen effect strength outside finite 0..1.5')
    if strength==0 or not any(options[k] for k in LIMITS):
        return box,{'identity':True,'model':MODEL,'strength':strength,'rows':{},'filled_area_changes':[]}
    if any(s.image is not None or s.outline_width or s.ink_delta for s in box.shapes):
        raise ValueError('Pen effects require unmodified vector fills and generated strokes')
    filled=[i for i,s in enumerate(box.shapes) if not s.stroke]
    if len(filled)!=len(box.records):
        raise ValueError('Pen effects require one native filled shape per glyph record')
    if any('pen_effects' in r for r in box.records):
        raise ValueError('Pen effects already applied to this box')
    if any(not s.contours for s in box.shapes):
        raise ValueError('Pen effects require nonempty vector contours')
    records=[dict(r) for r in box.records]
    shapes=[Shape([p.copy() for p in s.contours],s.stroke,s.image,s.outline_width) for s in box.shapes]
    record_by_shape={shape:index for index,shape in enumerate(filled)}
    row_by_shape={shape:int(round(records[index].get('y',0)/leading)) if leading else 0
                  for shape,index in record_by_shape.items()}
    for i in range(len(shapes)): row_by_shape.setdefault(i,0)
    row_points={}
    for i,s in enumerate(shapes): row_points.setdefault(row_by_shape[i],[]).extend(s.contours)
    pivots={row:(float(np.concatenate(ps)[:,0].min()+np.concatenate(ps)[:,0].max())/2,
                 row*leading+size*.86 if leading else box.baseline) for row,ps in row_points.items()}
    row_angles={row:float(np.random.default_rng(stable_seed(seed,key,'row-angle',row)).uniform(-.55,.55))
                *strength*(options['row_angle_deg']/.55) for row in row_points}
    phase_pressure=np.random.default_rng(stable_seed(seed,key,'fill-pressure')).uniform(0,2*np.pi,2)
    phase_ink=np.random.default_rng(stable_seed(seed,key,'ink')).uniform(0,2*np.pi,2)
    area_changes=[]
    for i,s in enumerate(shapes):
        wave=.7*np.sin(i*.42+phase_pressure[0])+.3*np.sin(i*1.15+phase_pressure[1])
        pressure=None
        if s.stroke:
            s.stroke*=1+options['rule_width_relative_variation']*wave*strength
        elif options['fill_area_relative_variation']:
            s.contours,pressure=offset_contours(s.contours,1+options['fill_area_relative_variation']*wave*strength,size)
            area_changes.append(pressure)
        angle=row_angles[row_by_shape[i]]
        if angle:
            theta=math.radians(angle);rot=np.array([[math.cos(theta),-math.sin(theta)],[math.sin(theta),math.cos(theta)]])
            pivot=np.asarray(pivots[row_by_shape[i]])
            s.contours=[(p-pivot)@rot.T+pivot for p in s.contours]
        delta=options['ink_delta']*(.7*np.sin(i*.38+phase_ink[0])+.3*np.sin(i*.95+phase_ink[1]))*strength
        s.ink_delta=float(delta)
        index=record_by_shape.get(i)
        if index is not None:
            records[index]=dict(records[index],pen_effects={'row':row_by_shape[i],'row_angle_deg':angle,
                'ink_delta':float(delta),'filled_area':pressure,'post_effect_geometry_sha256':points_hash(s.contours),
                'source_intrinsic_geometry_sha256':records[index]['geometry_sha256']})
    return Box(box.width,box.height,box.baseline,shapes,records),{
        'identity':False,'model':MODEL,'strength':strength,'dimensions':dict(options),
        'rows':row_angles,'filled_area_changes':area_changes,'seed':seed,'phase_key':key,
        'original_advance_and_nominal_size_unchanged':True,
        'per_shape_ink_deltas':[s.ink_delta for s in shapes],
        'structural_stroke_widths':[s.stroke for s in shapes if s.stroke]}
