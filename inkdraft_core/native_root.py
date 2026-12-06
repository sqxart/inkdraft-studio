"""Fit the selected native handwritten radical and extend its overbar."""
from pathlib import Path
import copy,hashlib,math
import numpy as np
from .engine import Box,Shape,stable_seed,rule_width
from .math_weight import FilledWeightInk

def _implementation_sha():
    """在源码或 PyInstaller 冻结态下返回稳定模块实现哈希。"""
    path = Path(__file__)
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(f"frozen:{__name__}".encode("utf-8")).hexdigest()


def validate_root_rule(choice):
    if not isinstance(choice,dict) or set(choice)!={'model','source_id','font_sha256'} or choice['model'] not in ('native-root-v1','native-root-v2','native-root-v3'):
        raise ValueError('Native root needs model, source_id and font_sha256')
    return dict(choice)

def bounds(box):
    pts=np.concatenate([p for s in box.shapes for p in s.contours])
    pen=max((max(s.stroke,s.outline_width) for s in box.shapes),default=0)*.6
    return np.array([pts[:,0].min()-pen,pts[:,1].min()-pen,pts[:,0].max()+pen,pts[:,1].max()+pen])

def bar_band(box):
    pts=np.concatenate([p for s in box.shapes for p in s.contours]);lo=pts.min(0);hi=pts.max(0)
    band=pts[(pts[:,0]>=lo[0]+.38*(hi[0]-lo[0])) & (pts[:,1]<=lo[1]+.40*(hi[1]-lo[1]))]
    if len(band)<3:raise ValueError('Native radical has no supported overbar band')
    tail=pts[pts[:,0]>=hi[0]-max(.15,(hi[0]-lo[0])*.04)]
    return lo,hi,float(band[:,1].max()),float(np.median(tail[:,1]))

def native_root_box(body,ink,size,seed,natural):
    choice=validate_root_rule(ink.profile['private_root_rule']);source=ink.math_ink
    if choice['source_id']!=source.profile.get('source_id') or choice['font_sha256']!=source.profile['font_sha256'] or not source.raw('√'):
        raise ValueError('Native root source/glyph fingerprint mismatch')
    if choice['model']=='native-root-v3':
        return joined_native_root(body,ink,size,seed,natural)
    if choice['model']=='native-root-v2':
        return extensible_native_root(body,ink,size,seed,natural)
    body_bounds=bounds(body);body_height=body_bounds[3]-body_bounds[1]
    glyph_seed=stable_seed(seed,'native-root-glyph')
    base=source.glyph('√',size,glyph_seed,natural,False,True)
    _,hi,band_bottom,_=bar_band(base)
    clearance=max(1.8,size*.12)
    actual_size=float(size*(body_height+clearance+1.)/(hi[1]-band_bottom))
    for attempt in range(3):
        # Compensation offsets uniform structural enlargement, not random pen
        # pressure. Topology guards may limit how far a native stroke can thin.
        ratio=max(.20,min(1.,size/actual_size))
        profile=copy.deepcopy(source.profile)
        profile.update(weight_target_area_ratio=ratio,weight_characters='√',outline_em=0)
        provider=FilledWeightInk(source.path,profile,source.pen_paths)
        root=provider.glyph('√',actual_size,glyph_seed,natural,False,True)
        lo,hi,bar_bottom,tip_y=bar_band(root)
        root=root.shifted(.4-lo[0],.4-lo[1])
        lo,hi,bar_bottom,tip_y=bar_band(root)
        inner_x=lo[0]+.38*(hi[0]-lo[0])+max(.8,size*.05)
        bx=inner_x-body_bounds[0]
        end_x=bx+body_bounds[2]+.7
        extension=None
        pen=rule_width(ink,size)
        if end_x>hi[0]:
            rng=np.random.default_rng(stable_seed(seed,'native-root-overbar'))
            t=np.linspace(0.,1.,21);strength=min(max(float(natural),0.),1.5)
            delta=float(rng.uniform(-1,1))*size*.015*strength*t
            delta+=float(rng.uniform(-1,1))*size*.012*strength*4*t*(1-t)
            if delta.min()<.15-tip_y and tip_y>.15:delta*=min(1.,(tip_y-.15)/(-delta.min()))
            extension=np.column_stack([np.linspace(hi[0]-.08,end_x,21),tip_y+delta])
            bar_bottom=max(bar_bottom,float(extension[:,1].max())+pen*.65)
        by=bar_bottom+clearance-body_bounds[1]
        if by+body_bounds[3]<=hi[1]+.6:break
        actual_size*=1.10
    else:raise ValueError('Native root could not cover the full radicand height')
    moved=body.shifted(bx,by);shapes=root.shapes[:]
    if extension is not None:shapes.append(Shape([extension],pen))
    shapes+=moved.shapes
    records=[dict(r,structural_root={'model':'native-root-v1','nominal_body_size_pt':size,
                    'actual_glyph_size_pt':actual_size,'uniform_size_compensation':True}) for r in root.records]+moved.records
    width=max(float(hi[0]),end_x,bx+body.width)+.5
    height=max(float(hi[1]),by+body.height)+.5
    trace={'role':'sqrt','source':'native-handwritten-font-plus-extended-overbar',
           'seed':int(seed),'source_sha256':source.profile['font_sha256'],
           'actual_glyph_size_pt':actual_size,'compensating_target_area_ratio':ratio,
           'actual_glyph_weight':root.records[0].get('math_weight'),
           'radicand_bounds_local':body_bounds.tolist(),'radicand_shift':[bx,by],
           'overbar_covers_full_width':bool(max(float(hi[0]),end_x)>=bx+body_bounds[2]+.6),
           'minimum_vertical_clearance_pt':by+body_bounds[1]-bar_bottom,
           'extension_path':extension.tolist() if extension is not None else None,
           'coordinate_space':'root box before parent/row placement',
           'implementation':{'module':'handwritten_lab.native_root','sha256':_implementation_sha()}}
    if not hasattr(ink,'_sqrt_rule_trace'):ink._sqrt_rule_trace=[]
    ink._sqrt_rule_trace.append(trace)
    return Box(width,height,body.baseline+by,shapes,records)

def extensible_native_root(body,ink,size,seed,natural):
    """Extend the middle stem, retaining native hook/overbar and nominal weight."""
    source=ink.math_ink
    root=source.glyph('√',float(size),stable_seed(seed,'native-root-glyph'),natural,False,True)
    lo,hi,_,tip_y=bar_band(root)
    root=root.shifted(.4-lo[0],.4-lo[1])
    pts=np.concatenate([p for s in root.shapes for p in s.contours]);lo=pts.min(0);hi=pts.max(0)
    width,height=hi-lo
    band=pts[(pts[:,0]>=lo[0]+.38*width)&(pts[:,1]<=lo[1]+.29*height)]
    bar_bottom=float(band[:,1].max())
    tail=pts[pts[:,0]>=hi[0]-max(.15,width*.04)]
    tip_y=float(np.median(tail[:,1]))
    body_bounds=bounds(body);clearance=max(1.8,size*.12)
    bx=float(lo[0]+.38*width+max(.8,size*.05)-body_bounds[0])
    end_x=float(bx+body_bounds[2]+.7)
    pen=rule_width(ink,size);extension=None
    if end_x>hi[0]:
        rng=np.random.default_rng(stable_seed(seed,'native-root-overbar'))
        t=np.linspace(0.,1.,21);strength=min(max(float(natural),0.),1.5)
        delta=float(rng.uniform(-1,1))*size*.015*strength*t
        delta+=float(rng.uniform(-1,1))*size*.012*strength*4*t*(1-t)
        extension=np.column_stack([np.linspace(hi[0]-.08,end_x,21),tip_y+delta])
        bar_bottom=max(bar_bottom,float(extension[:,1].max())+pen*.65)
    by=float(bar_bottom+clearance-body_bounds[1])
    elongation=max(0.,float(by+body_bounds[3]+.5-hi[1]))
    stretch_top=float(max(bar_bottom+.3,lo[1]+height*.34))
    stretch_bottom=float(lo[1]+height*.72)
    if stretch_bottom<=stretch_top:raise ValueError('Native root has no extensible central stem')
    shapes=[]
    for s in root.shapes:
        contours=[]
        for contour in s.contours:
            p=contour.copy()
            p[:,1]+=elongation*np.clip((p[:,1]-stretch_top)/(stretch_bottom-stretch_top),0.,1.)
            contours.append(p)
        shapes.append(Shape(contours,s.stroke,s.image,s.outline_width))
    digest=hashlib.sha256(b''.join(p.tobytes() for s in shapes for p in s.contours)).hexdigest()
    records=[dict(r,source_geometry_sha256=r['geometry_sha256'],geometry_sha256=digest,
        structural_root={'model':'native-root-v2','nominal_body_size_pt':size,'actual_glyph_size_pt':size,
                         'uniform_size_compensation':False,'middle_stem_extension_pt':elongation,
                         'original_hook_and_overbar_retained':True}) for r in root.records]
    if extension is not None:shapes.append(Shape([extension],pen))
    moved=body.shifted(bx,by);shapes+=moved.shapes;records+=moved.records
    trace={'role':'sqrt','source':'native-handwritten-font-plus-extended-overbar','model':'native-root-v2',
           'seed':int(seed),'source_sha256':source.profile['font_sha256'],'actual_glyph_size_pt':float(size),
           'middle_stem_extension_pt':elongation,'stretch_interval_local':[stretch_top,stretch_bottom],
           'original_hook_and_overbar_retained':True,'no_weight_erosion':True,
           'radicand_bounds_local':body_bounds.tolist(),'radicand_shift':[bx,by],
           'overbar_covers_full_width':bool(max(float(hi[0]),end_x)>=bx+body_bounds[2]+.6),
           'minimum_vertical_clearance_pt':float(by+body_bounds[1]-bar_bottom),
           'extension_path':extension.tolist() if extension is not None else None,
           'coordinate_space':'root box before parent/row placement',
           'implementation':{'module':'handwritten_lab.native_root','sha256':_implementation_sha()}}
    if not hasattr(ink,'_sqrt_rule_trace'):ink._sqrt_rule_trace=[]
    ink._sqrt_rule_trace.append(trace)
    return Box(max(float(hi[0]),end_x,bx+body.width)+.5,
               max(float(hi[1])+elongation,by+body.height)+.5,body.baseline+by,shapes,records)

def joined_native_root(body,ink,size,seed,natural):
    """Keep the native hook/stem, joining its roof as one filled contour."""
    from .math_strokes import join_native_overbar
    source=ink.math_ink
    root=source.glyph('√',float(size),stable_seed(seed,'native-root-glyph'),natural,False,True)
    lo,_,_,_=bar_band(root);root=root.shifted(.4-lo[0],.4-lo[1])
    if len(root.shapes)!=1 or root.shapes[0].stroke or len(root.shapes[0].contours)!=1:
        raise ValueError('Joined native root requires one filled native outline')
    original=root.shapes[0].contours[0]
    lo=original.min(0);hi=original.max(0);width,height=hi-lo
    body_bounds=bounds(body);clearance=max(1.8,size*.12)
    bx=float(lo[0]+.38*width+max(.8,size*.05)-body_bounds[0])
    end_x=float(max(bx+body_bounds[2]+.7,hi[0]))
    cut=float(hi[0]-max(width*.16,.30))
    contour,roof,join=join_native_overbar(original,cut,end_x,size,seed,natural)
    band=original[(original[:,0]>=lo[0]+.38*width)&(original[:,1]<=lo[1]+.29*height)]
    bar_bottom=float(max(band[:,1].max(),roof[:,1].max()))
    by=float(bar_bottom+clearance-body_bounds[1])
    elongation=max(0.,float(by+body_bounds[3]+.5-hi[1]))
    stretch_top=float(max(bar_bottom+.3,lo[1]+height*.34));stretch_bottom=float(lo[1]+height*.72)
    if stretch_bottom<=stretch_top:raise ValueError('Native root has no extensible central stem')
    contour[:,1]+=elongation*np.clip((contour[:,1]-stretch_top)/(stretch_bottom-stretch_top),0.,1.)
    shape=root.shapes[0];shapes=[Shape([contour],0,shape.image,shape.outline_width)]
    digest=hashlib.sha256(contour.tobytes()).hexdigest()
    records=[dict(r,source_geometry_sha256=r['geometry_sha256'],geometry_sha256=digest,
        structural_root={'model':'native-root-v3','nominal_body_size_pt':size,'actual_glyph_size_pt':size,
            'uniform_size_compensation':False,'middle_stem_extension_pt':elongation,
            'native_hook_retained':True,'joined_filled_overbar':True}) for r in root.records]
    moved=body.shifted(bx,by);shapes+=moved.shapes;records+=moved.records
    trace={'role':'sqrt','source':'native-handwritten-font-with-tangent-joined-overbar','model':'native-root-v3',
        'seed':int(seed),'source_sha256':source.profile['font_sha256'],'actual_glyph_size_pt':float(size),
        'middle_stem_extension_pt':elongation,'native_hook_retained':True,'no_weight_erosion':True,
        'radicand_bounds_local':body_bounds.tolist(),'radicand_shift':[bx,by],
        'overbar_covers_full_width':bool(contour[:,0].max()>=bx+body_bounds[2]+.6),
        'minimum_vertical_clearance_pt':float(by+body_bounds[1]-bar_bottom),'join':join,
        'coordinate_space':'root box before parent/row placement',
        'implementation':{'module':'handwritten_lab.native_root','sha256':_implementation_sha()}}
    if not hasattr(ink,'_sqrt_rule_trace'):ink._sqrt_rule_trace=[]
    ink._sqrt_rule_trace.append(trace)
    return Box(max(float(contour[:,0].max()),bx+body.width)+.5,
               max(float(contour[:,1].max()),by+body.height)+.5,body.baseline+by,shapes,records)
