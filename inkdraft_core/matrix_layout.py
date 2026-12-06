"""Small explicit matrices: native cells and constant-width hand-drawn brackets."""
import copy
import numpy as np


def matrix_box(rows, ink, size, seed, natural, preview=False):
    from .engine import Box, Shape, math_box, stable_seed, rule_width
    from .template import _ink_bounds
    boxes=[[math_box(c,ink,size,stable_seed(seed,'cell',r,k),natural,preview)
            for k,c in enumerate(row)] for r,row in enumerate(rows)]
    bounds=[[_ink_bounds(b,{'pen_weight':.8}) for b in row] for row in boxes]
    if any(b[2]<=b[0] or b[3]<=b[1] for row in bounds for b in row):
        raise ValueError('Matrix cells must contain visible ink')
    widths=[max(bounds[r][c][2]-bounds[r][c][0] for r in range(len(rows)))
            for c in range(len(rows[0]))]
    asc=[max(box.baseline-b[1] for box,b in zip(row,bb)) for row,bb in zip(boxes,bounds)]
    desc=[max(b[3]-box.baseline for box,b in zip(row,bb)) for row,bb in zip(boxes,bounds)]
    baselines=[size*.20+asc[0]]
    for r in range(1,len(rows)):
        baselines.append(baselines[-1]+max(size*1.35,desc[r-1]+asc[r]+size*.35))
    height=baselines[-1]+desc[-1]+size*.20
    pad=size*.75;gap=size*.75;content_width=sum(widths)+gap*(len(widths)-1)
    width=2*pad+content_width;shapes=[];records=[];cells=[]
    rhythm=None
    if ink.profile.get('private_matrix_rhythm') is not None:
        from .matrix_rhythm import field
        rhythm=field(ink.profile['private_matrix_rhythm'],len(rows),len(rows[0]),size,seed,natural)
    rng=np.random.default_rng(stable_seed(seed,'matrix-brackets'))
    for r,row in enumerate(boxes):
        x=pad
        for c,box in enumerate(row):
            b=bounds[r][c]
            dx=x+(widths[c]-(b[2]-b[0]))/2-b[0]
            dy=baselines[r]-box.baseline
            effect=None
            if rhythm is not None:
                effect=copy.deepcopy(rhythm[r*len(row)+c])
                effect['row_tilt_dy_pt']=float(np.tan(np.radians(effect['row_tilt_deg']))*(x+widths[c]/2-pad-content_width/2))
                effect['total_dx_pt']=effect['column_dx_pt']
                effect['total_dy_pt']=effect['row_dy_pt']+effect['row_tilt_dy_pt']+effect['cell_dy_pt']
                dx+=effect['total_dx_pt'];dy+=effect['total_dy_pt']
            moved=box.shifted(dx,dy);shapes.extend(moved.shapes)
            for record in moved.records:
                record['matrix_cell']={'matrix_seed':seed,'row':r,'column':c}
                if effect is not None:record['matrix_cell']['rhythm']=copy.deepcopy(effect)
            records.extend(moved.records)
            cells.append({'row':r,'column':c,'source_ast':copy.deepcopy(rows[r][c]),
                          'ink_bounds':[b[0]+dx,b[1]+dy,b[2]+dx,b[3]+dy]})
            if effect is not None:cells[-1]['rhythm']=effect
            x+=widths[c]+gap
    # Draw the full-height bracket as a pen path. A tall font glyph would
    # enlarge its end strokes and make them heavier than the native digits.
    paths=[];gestures=[]
    for side in (0,1):
        if ink.profile.get('private_matrix_brackets')=='bounded-pen-bracket-v2':
            from .pen_bracket import bracket
            shape,gesture=bracket(side,width,height,size,seed,natural,rule_width(ink,size))
            shapes.append(shape);paths.append(shape.contours[0]);gestures.append(gesture)
            continue
        outer=size*.12 if side==0 else width-size*.12
        inner=size*.42 if side==0 else width-size*.42
        wiggle=float(rng.uniform(-.025,.025))*size*natural
        path=np.array([[inner,size*.045],[outer,0.],
                       [outer+wiggle,height*.48],[outer+wiggle*.35,height],
                       [inner+wiggle*.35,height-size*.035]])
        paths.append(path);shapes.append(Shape([path],rule_width(ink,size)))
    trace={'model':'native-cell-pen-brackets-v1','seed':seed,'rows':len(rows),
           'columns':len(rows[0]),'cells':cells,'bracket_paths':[p.tolist() for p in paths],
           'stroke_pt':rule_width(ink,size),'brackets_are_generated_strokes':True,
           'coordinate_space':'matrix-local-before-parent-translation-or-rotation'}
    if gestures:
        trace['model']='native-cell-pen-brackets-v2';trace['bracket_gestures']=gestures
    if rhythm is not None:trace['matrix_rhythm']=copy.deepcopy(ink.profile['private_matrix_rhythm'])
    if not hasattr(ink,'_matrix_trace'):ink._matrix_trace=[]
    ink._matrix_trace.append(trace)
    return Box(width,height,height/2+size*.25,shapes,records)
