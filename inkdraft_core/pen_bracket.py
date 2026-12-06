"""Bounded pen gestures for matrix brackets, enabled only by a private option."""
import numpy as np


def bracket(side,width,height,size,seed,natural,stroke):
    from .engine import Shape,stable_seed
    rng=np.random.default_rng(stable_seed(seed,'pen-bracket',side))
    n=min(1.25,max(0.,natural))
    # Keep both the tip and spine within the old matrix padding. The two
    # sides have separate gestures but the same limited writing habit.
    sign=1 if side==0 else -1
    origin=size*.12 if side==0 else width-size*.12
    def local(x,y):return np.array([origin+sign*x,y])
    top=float(rng.uniform(.01,.09))*size
    bottom=height-float(rng.uniform(.01,.09))*size
    lean=float(rng.uniform(-.055,.055))*size*n
    bow=float(rng.choice([-1,1])*rng.uniform(.035,.105))*size*n
    top_length=size*(.32+float(rng.uniform(-.085,.09))*n)
    bottom_length=size*(.32+float(rng.uniform(-.085,.09))*n)
    top_rise=float(rng.uniform(-.085,.085))*size*n
    bottom_rise=float(rng.uniform(-.085,.085))*size*n
    # Quadratic rounded corners and a smooth, low-frequency spine. No
    # independent point noise or enlarged end-stroke thickness.
    radius=size*(.045+float(rng.uniform(0,.045))*n)
    spine=[]
    for t in np.linspace(0,1,22):
        spine.append(local(lean*t+bow*np.sin(np.pi*t),top+radius+(bottom-top-2*radius)*t))
    start=local(top_length,top+top_rise);corner_start=local(radius,top)
    control=local(0,top);spine_start=spine[0]
    upper=[start,corner_start]
    upper += [(1-t)**2*corner_start+2*(1-t)*t*control+t*t*spine_start for t in np.linspace(0,1,7)[1:]]
    spine_end=spine[-1];control2=local(lean,bottom);corner_end=local(lean+radius,bottom)
    lower=[(1-t)**2*spine_end+2*(1-t)*t*control2+t*t*corner_end for t in np.linspace(0,1,7)[1:]]
    lower.append(local(lean+bottom_length,bottom+bottom_rise))
    path=np.array(upper+spine[1:]+lower)
    weight=stroke*(1+float(rng.uniform(-.025,.025))*n)
    shape=Shape([path],weight)
    trace={'side':'left' if side==0 else 'right','model':'bounded-pen-bracket-v2',
           'top_length_pt':top_length,'bottom_length_pt':bottom_length,
           'top_rise_pt':top_rise,'bottom_rise_pt':bottom_rise,
           'spine_bow_pt':bow,'spine_lean_pt':lean,'corner_radius_pt':radius,
           'stroke_pt':weight,'path':path.tolist(),
           'coordinate_space':'matrix-local-before-parent-translation-or-rotation'}
    return shape,trace
