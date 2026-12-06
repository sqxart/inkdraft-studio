"""Opt-in use of the body handwriting for low mathematical punctuation."""
import copy,math
import numpy as np
from .engine import stable_seed

CHARACTERS=frozenset(',，、;；')

def validate(choice):
    if not isinstance(choice,dict) or set(choice)!={'model','before_em','after_em'} or choice['model']!='body-handwritten-v1':
        raise ValueError('Math punctuation needs model, before_em and after_em')
    for key,lo,hi in (('before_em',.04,.16),('after_em',.08,.24)):
        v=choice[key]
        if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:
            raise ValueError('Math punctuation spacing outside bounded range')
    return copy.deepcopy(choice)

def body_glyph(ink,char,size,seed,natural,preview=False,context='math'):
    box=ink.glyph(char,size,seed,natural,preview,False)
    points=np.concatenate([p for s in box.shapes for p in s.contours])
    effect={'model':'body-handwritten-v1','context':context,
            'source':'selected-body-handwriting','logical_character_preserved':True,
            'native_outline_unchanged':True,
            'bottom_relative_baseline_pt':float(points[:,1].max()-box.baseline)}
    box.records=[dict(r,punctuation_layout=copy.deepcopy(effect)) for r in box.records]
    return box

def run_math(ink,text,size,seed,natural,preview=False):
    from .semantic_spacing import pack_run
    boxes=[]
    for i,char in enumerate(text):
        glyph_seed=stable_seed(seed,i,char)
        if char in CHARACTERS:
            box=body_glyph(ink,char,size,glyph_seed,natural,preview)
        else:
            box=ink.math_ink.glyph(char,size,glyph_seed,natural,preview,True)
        boxes.append(box)
    return pack_run(boxes,text,ink,size,True)
