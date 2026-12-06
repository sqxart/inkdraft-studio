"""Opt-in rigid placement inside immutable writing rectangles; never scale ink."""
import math

MODE='minimal-translation-v1'

def region_alignment_option(profile):
    mode=profile.get('region_alignment')
    if mode is not None and mode!=MODE:
        raise ValueError('Unknown region alignment mode: '+str(mode))
    return mode

def solve_region_translation(bounds,width,height):
    if not isinstance(bounds,(list,tuple)) or len(bounds)!=4:
        raise ValueError('Region alignment requires four finite ink coordinates')
    values=list(bounds)+[width,height]
    if (len(bounds)!=4 or any(type(v) not in (int,float) or not math.isfinite(v) for v in values)
            or width<=0 or height<=0 or bounds[2]<bounds[0] or bounds[3]<bounds[1]):
        raise ValueError('Region alignment requires finite ordered ink bounds and positive region size')
    x0,y0,x1,y1=map(float,bounds)
    original=x0>=0 and y0>=0 and x1<=width and y1<=height
    state={'mode':MODE,'bounds_before':[x0,y0,x1,y1],'region_size':[float(width),float(height)],
        'fits_original':original,'can_fit':True,'shift_pt':[0.0,0.0],
        'bounds_after':[x0,y0,x1,y1],'guard_pt':[0.0,0.0],'scale_or_clip_applied':False}
    if original:
        return state
    spare_x,spare_y=width-(x1-x0),height-(y1-y0)
    if spare_x<0 or spare_y<0:
        state['can_fit']=False
        state['reason']='Actual ink span exceeds immutable region; revise the new answer.'
        return state
    gx,gy=min(.15,spare_x/2),min(.15,spare_y/2)
    lower_x,upper_x=gx-x0,width-gx-x1
    lower_y,upper_y=gy-y0,height-gy-y1
    dx,dy=min(max(0.0,lower_x),upper_x),min(max(0.0,lower_y),upper_y)
    state.update(shift_pt=[float(dx),float(dy)],guard_pt=[float(gx),float(gy)],
        bounds_after=[x0+dx,y0+dy,x1+dx,y1+dy])
    return state
