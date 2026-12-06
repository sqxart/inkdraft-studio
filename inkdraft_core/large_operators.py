"""Compose native large operators and structured limits without stretching fonts."""
import numpy as np
from .engine import Box,math_box,stable_seed
from .math_nodes import LARGE_SYMBOLS

def _bounds(box):
    contours=[p for s in box.shapes for p in s.contours]
    if not contours: return [0.,0.,box.width,box.height]
    points=np.concatenate(contours)
    pen=max((max(s.stroke,s.outline_width) for s in box.shapes),default=0)/2
    return [float(points[:,0].min()-pen),float(points[:,1].min()-pen),
            float(points[:,0].max()+pen),float(points[:,1].max()+pen)]

def large_operator_box(op,args,ink,size,seed,natural,preview):
    if op not in LARGE_SYMBOLS or len(args)!=3:
        raise ValueError('Large operator needs lower, upper and body operands')
    lower,upper,body=args
    from .math_optics import parameters,record
    optics=parameters(ink,op,size,seed,natural)
    parts=[]
    def expression(node,key,scale=1):
        actual_size=max(7.5,size*scale) if key.endswith('-limit') else size*scale
        return math_box(node,ink,actual_size,stable_seed(seed,key),natural,preview)
    main=expression(body,'body') if body is not None else Box(0,size,size*.86)
    core=ink.run(LARGE_SYMBOLS[op],size*1.6,stable_seed(seed,'operator'),natural,preview=preview,math_mode=True)
    core_bounds=_bounds(core)
    # Align the middle of the operator ink with the body's mathematical axis.
    cy=main.baseline-size*.35
    core_y=cy-(core_bounds[1]+core_bounds[3])/2
    hi=expression(upper,'upper-limit',.58) if upper is not None else None
    lo=expression(lower,'lower-limit',.58) if lower is not None else None
    if op=='int':
        core_x=0
        side_x=core_bounds[2]+size*.10
        if hi is not None: parts.append((hi,side_x,core_y+core_bounds[1]+size*.18-hi.height,'upper-limit'))
        if lo is not None: parts.append((lo,side_x,core_y+core_bounds[3]-size*.18,'lower-limit'))
    else:
        head_width=max(core.width,hi.width if hi is not None else 0,lo.width if lo is not None else 0)
        core_x=(head_width-core.width)/2
        if hi is not None:
            hi_bounds=_bounds(hi)
            hi_y=core_y+core_bounds[1]-size*.12-hi.height
            # 仅当上下限真实墨迹与大算子本体发生垂直碰撞时进行最小必要分离，保持正常几何不变
            min_gap=max(1.0,size*.08)
            if hi_y+hi_bounds[3]>core_y+core_bounds[1]-min_gap:
                hi_y=(core_y+core_bounds[1]-min_gap)-hi_bounds[3]
            parts.append((hi,(head_width-hi.width)/2,hi_y,'upper-limit'))
        if lo is not None:
            lo_bounds=_bounds(lo)
            lo_y=core_y+core_bounds[3]+size*.12
            min_gap=max(1.0,size*.08)
            if lo_y+lo_bounds[1]<core_y+core_bounds[3]+min_gap:
                lo_y=(core_y+core_bounds[3]+min_gap)-lo_bounds[1]
            parts.append((lo,(head_width-lo.width)/2,lo_y,'lower-limit'))
    parts.insert(0,(core,core_x,core_y,'operator'))
    if optics:
        parts=[(b,x+optics['upper_dx_pt'],y+optics['upper_dy_pt'],role) if role=='upper-limit' else
               (b,x+optics['lower_dx_pt'],y+optics['lower_dy_pt'],role) if role=='lower-limit' else
               (b,x,y,role) for b,x,y,role in parts]
        record(ink,optics,actual_limit_positions=[{'slot':role,'x':float(x),'y':float(y)} for b,x,y,role in parts if role!='operator'],
               native_operator_shape_unchanged=True,limit_positions_before_origin_normalization=True)
    head_right=max(x+max(b.width,_bounds(b)[2]) for b,x,y,role in parts)
    if body is not None: parts.append((main,head_right+size*.22,0,'body'))
    left=min(0,min(x+_bounds(b)[0] for b,x,y,role in parts))
    top=min(0,min(y+_bounds(b)[1] for b,x,y,role in parts))
    right=max(x+max(b.width,_bounds(b)[2]) for b,x,y,role in parts)
    bottom=max(y+max(b.height,_bounds(b)[3]) for b,x,y,role in parts)
    shapes,records=[],[]
    for box,x,y,role in parts:
        placed=box.shifted(x-left+.2,y-top+.2)
        shapes.extend(placed.shapes)
        records.extend(dict(r,large_operator={'op':op,'slot':role,'native_operator_not_synthesized':True})
            if role!='body' else r for r in placed.records)
    return Box(right-left+.4,bottom-top+.4,main.baseline-top+.2,shapes,records)
