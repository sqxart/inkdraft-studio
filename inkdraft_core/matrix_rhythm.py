"""Correlated translations of native matrix cells; no glyph scaling or weight edits."""
import copy,math
import numpy as np


def validate(choice):
    limits={'row_shift_em':(0.,.06),'row_tilt_deg':(0.,.45),
            'column_shift_em':(0.,.04),'cell_shift_em':(0.,.015)}
    if not isinstance(choice,dict) or set(choice)!={'model',*limits} or choice['model']!='matrix-row-pace-v1':
        raise ValueError('Matrix rhythm requires complete bounded parameters')
    for k,(lo,hi) in limits.items():
        v=choice[k]
        if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:raise ValueError('Matrix rhythm outside range: '+k)
    return copy.deepcopy(choice)


def field(choice,rows,columns,size,seed,natural):
    from .engine import stable_seed
    choice=validate(choice);strength=min(1.25,max(0.,float(natural)))
    rng=np.random.default_rng(stable_seed(seed,'matrix-row-pace'))
    # Adjacent rows share a slow control field; columns retain one common
    # horizontal shift across the entire matrix rather than drifting apart.
    row_knots=rng.uniform(-1,1,(3,2));column_knots=rng.uniform(-1,1,columns)
    result=[]
    for r in range(rows):
        t=r/max(1,rows-1)*2;i=min(1,int(t));u=t-i;u=u*u*(3-2*u)
        state=(1-u)*row_knots[i]+u*row_knots[i+1]
        for c in range(columns):
            residual=float(np.random.default_rng(stable_seed(seed,'cell-pace',r,c)).uniform(-1,1))
            result.append({'row':r,'column':c,
                'row_dy_pt':float(state[0])*choice['row_shift_em']*size*strength,
                'row_tilt_deg':float(state[1])*choice['row_tilt_deg']*strength,
                'column_dx_pt':float(column_knots[c])*choice['column_shift_em']*size*strength,
                'cell_dy_pt':residual*choice['cell_shift_em']*size*strength,
                'native_outline_unchanged':True,'size_and_weight_unchanged':True})
    return result
