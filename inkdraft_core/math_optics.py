"""Optional bounded structure placement, without replacing mathematical ASTs."""
import math,copy
import numpy as np
from .engine import stable_seed

def validate(choice):
    limits={'fraction_scale_jitter':.03,'fraction_x_em':.06,'script_scale_jitter':.03,
            'script_xy_em':.04,'limit_xy_em':.03}
    if not isinstance(choice,dict) or set(choice)!={'model',*limits} or choice['model']!='bounded-optics-v1':
        raise ValueError('Math optics needs model and complete bounded settings')
    for key,hi in limits.items():
        value=choice[key]
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=hi:
            raise ValueError('Math optics setting outside range: '+key)
    return dict(choice)

def parameters(ink,op,size,seed,strength):
    choice=ink.profile.get('private_math_optics')
    if choice is None or not strength:return None
    choice=validate(choice);strength=min(max(float(strength),0.),1.5)
    u=np.random.default_rng(stable_seed(seed,'math-optics-v1',op)).uniform(-1,1,8)*strength
    return {'model':choice['model'],'op':op,'seed':int(seed),'nominal_size_pt':size,
        'numerator_scale':1+choice['fraction_scale_jitter']*float(.8*u[0]+.2*u[1]),
        'denominator_scale':1+choice['fraction_scale_jitter']*float(.8*u[0]+.2*u[2]),
        'numerator_dx_pt':choice['fraction_x_em']*size*float(u[3]),
        'denominator_dx_pt':choice['fraction_x_em']*size*float(u[4]),
        'script_scale':1+choice['script_scale_jitter']*float(u[0]),
        'script_dx_pt':choice['script_xy_em']*size*float(u[1]),
        'script_dy_pt':choice['script_xy_em']*size*float(u[2]),
        'upper_dx_pt':choice['limit_xy_em']*size*float(u[3]),
        'upper_dy_pt':choice['limit_xy_em']*size*float(u[4]),
        'lower_dx_pt':choice['limit_xy_em']*size*float(u[5]),
        'lower_dy_pt':choice['limit_xy_em']*size*float(u[6])}

def record(ink,settings,**actual):
    if settings is None:return
    if not hasattr(ink,'_math_optics_trace'):ink._math_optics_trace=[]
    ink._math_optics_trace.append(dict(copy.deepcopy(settings),**actual,source_ast_unchanged=True,
        coordinate_space='local mathematical box before enclosing boxes/row effects'))
