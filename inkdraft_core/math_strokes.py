"""Private mathematical rules measured against the selected native pen font."""
import math
import numpy as np
from .engine import Box,Shape,stable_seed

def vertical_intersections(contour,x):
    hits=[]
    for a,b in zip(contour,np.roll(contour,-1,axis=0)):
        if (a[0]<=x<b[0]) or (b[0]<=x<a[0]):
            slope=float((b[1]-a[1])/(b[0]-a[0]))
            hits.append((float(a[1]+(x-a[0])*slope),slope))
    return sorted(hits)

def equals_width(ink,size):
    source=ink.math_ink
    glyph=source.glyph('=',size,stable_seed('native-rule-reference',source.profile['source_id']),0,False,True)
    points=np.concatenate([p for s in glyph.shapes for p in s.contours])
    x=float((points[:,0].min()+points[:,0].max())/2)
    hits=sorted(y for s in glyph.shapes for p in s.contours for y,_ in vertical_intersections(p,x))
    widths=[b-a for a,b in zip(hits[::2],hits[1::2]) if b-a>1e-7]
    if not widths:raise ValueError('Selected native equals has no measurable horizontal stroke')
    return float(np.median(widths))

def mean_bar_box(body,ink,size,seed,natural,source_ast):
    points=np.concatenate([p for s in body.shapes for p in s.contours])
    lo=points.min(0);hi=points.max(0)
    pen=equals_width(ink,size)*.78
    gap=max(.9,size*.065)
    rng=np.random.default_rng(stable_seed(seed,'mean-overbar'))
    strength=min(max(float(natural),0),1.5)
    width=float(hi[0]-lo[0]);t=np.linspace(0,1,25)
    angle=float(rng.uniform(-1.,1.))*strength
    bow=float(rng.uniform(-.008,.008))*size*strength
    y=float(lo[1]-gap-pen/2)
    path=np.column_stack([lo[0]+width*t,y+math.tan(math.radians(angle))*width*(t-.5)+bow*4*t*(1-t)])
    # The actual lowest part of the rule remains clear of the native letter.
    path[:,1]-=max(0.,float(path[:,1].max()+pen/2-(lo[1]-gap)))
    shift=max(0.,.35-float(path[:,1].min()-pen/2))
    moved=body.shifted(0,shift);path[:,1]+=shift
    trace={'role':'mean-overbar','seed':int(seed),'source_ast':source_ast,
           'source':'procedural-handwritten-rule-matched-to-native-equals',
           'source_sha256':ink.math_ink.profile['font_sha256'],'width_pt':width,'stroke_width_pt':pen,
           'path':path.tolist(),'native_letter_outline_unchanged':True,
           'minimum_vertical_clearance_pt':float(lo[1]+shift-path[:,1].max()-pen/2)}
    if not hasattr(ink,'_bar_rule_trace'):ink._bar_rule_trace=[]
    ink._bar_rule_trace.append(trace)
    return Box(body.width,body.height+shift,body.baseline+shift,
               [Shape([path],pen)]+moved.shapes,moved.records)

def join_native_overbar(contour,cut,end_x,size,seed,natural):
    """Replace only the native terminal cap by one tangent-matched outline."""
    hits=vertical_intersections(contour,cut)
    if len(hits)!=2:raise ValueError('Native root terminal must have exactly two boundary crossings')
    (top,top_slope),(bottom,bottom_slope)=hits
    width0=bottom-top;center0=(top+bottom)/2
    slope0=(top_slope+bottom_slope)/2;dw0=bottom_slope-top_slope
    length=end_x-cut
    if length<=0 or width0<=0:raise ValueError('Native root extension must have positive length and width')
    decay=min(size*.18,length*.25)
    t=np.unique(np.r_[np.linspace(0,length,max(25,int(math.ceil(length/.15))+1)),.001,.005,.01,.02,.04,.08])
    t=t[t<=length];u=t/length
    rng=np.random.default_rng(stable_seed(seed,'joined-native-root-overbar'))
    strength=min(max(float(natural),0),1.5)
    drift=float(rng.uniform(-.012,.012))*size*strength
    bow=float(rng.uniform(-.010,.010))*size*strength
    center=center0+slope0*decay*(-np.expm1(-t/decay))+drift*u*u+bow*np.sin(np.pi*u)**2
    widths=width0+dw0*t*np.exp(-t/decay)
    if widths.min()<width0*.6:raise ValueError('Native terminal width cannot be smoothly extended')
    upper=np.column_stack([cut+t,center-widths/2]);lower=np.column_stack([cut+t,center+widths/2])
    upper[0]=[cut,top];lower[0]=[cut,bottom]
    radius=float(widths[-1]/2);angles=np.linspace(-np.pi/2,np.pi/2,17)
    cap=np.column_stack([end_x+radius*np.cos(angles),center[-1]+radius*np.sin(angles)])
    outline=np.vstack([upper,cap[1:-1],lower[::-1]])
    clipped=[]
    for a,b in zip(np.roll(contour,1,axis=0),contour):
        inside_a=a[0]<=cut;inside_b=b[0]<=cut
        if inside_a!=inside_b:
            clipped.append(a+(b-a)*((cut-a[0])/(b[0]-a[0])))
        if inside_b:clipped.append(b.copy())
    clipped=np.array(clipped);joined=[];found=0
    for i,a in enumerate(clipped):
        b=clipped[(i+1)%len(clipped)];joined.append(a)
        if abs(a[0]-cut)<1e-8 and abs(b[0]-cut)<1e-8 and abs(a[1]-b[1])>1e-7:
            addition=outline if a[1]<b[1] else outline[::-1]
            joined.extend(addition[1:-1]);found+=1
    if found!=1:raise ValueError('Native root has no unique terminal edge to join')
    trace={'cut_x_pt':float(cut),'native_width_pt':float(width0),'extension_width_at_join_pt':float(widths[0]),
           'native_center_slope':float(slope0),'tangent_jump_deg':0.,'one_filled_contour':True,
           'source_terminal_cap_replaced_only':True,'minimum_extension_width_pt':float(widths.min())}
    return np.array(joined),outline,trace
