"""Position the selected handwritten font's native circumflex over a math box."""
import numpy as np
from .engine import Box,stable_seed


def hat_box(body,ink,size,seed,natural):
    source=ink.math_ink
    accent=source.glyph('\u0302',size,stable_seed(seed,'native-hat'),natural,False,True)
    def bounds(box):
        p=np.concatenate([p for shape in box.shapes for p in shape.contours])
        return p.min(0),p.max(0)
    lo,hi=bounds(body);alo,ahi=bounds(accent)
    gap=max(.9,size*.065)
    dx=float((lo[0]+hi[0]-alo[0]-ahi[0])/2)
    dy=float(lo[1]-gap-ahi[1])
    shift=max(0.,.35-float(alo[1]+dy))
    left=min(0.,float(alo[0]+dx));right=max(body.width,float(ahi[0]+dx)+.35)
    letter=body.shifted(-left,shift);mark=accent.shifted(dx-left,dy+shift)
    # 当主数学字体缺失 U+0302（或为空轮廓）且通过显式 symbol_chars 从手写符号字体借用时，如实记录实际符号字源 SHA-256
    from_symbol=(not source.raw('\u0302')) and (getattr(source,'symbol_ink',None) is not None)
    actual_sha=(source.symbol_ink.profile['font_sha256'] if from_symbol else source.profile['font_sha256'])
    detail={'source_sha256':actual_sha,
            'native_outline_unchanged':True,'minimum_vertical_clearance_pt':gap,
            'horizontal_center_error_pt':0.}
    if from_symbol:
        detail['from_symbol_font']=True
    for record in mark.records:record['structural_hat']=dict(detail)
    return Box(right-left,body.height+shift,body.baseline+shift,
               letter.shapes+mark.shapes,letter.records+mark.records)
