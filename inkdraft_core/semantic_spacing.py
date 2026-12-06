"""Opt-in spacing from mathematical context and mixed text boundaries."""
import copy,math,re


def validate(choice):
    limits={'relation_em':(0.,.20),'binary_em':(0.,.12),'multiply_em':(0.,.12),
            'arrow_em':(0.,.18),'argument_em':(0.,.12),'list_em':(0.,.22),
            'han_math_em':(0.,.20),'punctuation_em':(0.,.08),'number_label_em':(0.,.30)}
    if not isinstance(choice,dict) or set(choice)!={'model',*limits} or choice['model']!='context-spacing-v1':
        raise ValueError('Semantic spacing needs complete bounded parameters')
    for k,(lo,hi) in limits.items():
        v=choice[k]
        if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:raise ValueError('Semantic spacing outside range: '+k)
    return copy.deepcopy(choice)


def han(c):return bool(c and '\u3400'<=c<='\u9fff')


def character_policy(text,index,choice,math_mode):
    c=text[index];left=text[:index].rstrip();right=text[index+1:].lstrip()
    prev=left[-1:] or '';next_=right[:1] or ''
    before=after=0.;kind=None
    if c in '≤≥∈':before=after=choice['relation_em'];kind='relation'
    elif c=='→':before=after=choice['arrow_em'];kind='arrow'
    elif c in '×·':before=after=choice['multiply_em'];kind='multiplication'
    elif c in '+-':
        exponent=bool(re.search(r'\d[eE]$',left))
        unary=not prev or prev in '([{,，、;；:=<>≤≥∈+-×·→' or exponent
        if not unary and next_:
            before=after=choice['binary_em'];kind='binary'
    elif c in ',，、;；' and right and (math_mode or prev and next_ and not han(prev) and not han(next_) and (prev.isalnum() or prev in ')]}') and (next_.isalnum() or next_ in '([{')):
        depth=left.count('(')+left.count('（')-left.count(')')-left.count('）')
        after=choice['argument_em'] if c in ',，' and depth>0 else choice['list_em']
        kind='argument-separator' if c in ',，' and depth>0 else 'list-separator'
    # '=' already has its accepted .20em whitespace. Digits, decimal points,
    # problem-number dots, and native unary signs are left untouched here.
    return before,after,kind


def pack_run(boxes,text,ink,size,math_mode):
    from .engine import Box,hpack
    choice=ink.profile.get('private_semantic_spacing')
    if choice is None:return hpack(boxes,size*.055)
    result=[]
    for i,(c,box) in enumerate(zip(text,boxes)):
        before,after,kind=character_policy(text,i,choice,math_mode)
        punctuation=ink.profile.get('private_math_punctuation')
        if punctuation and math_mode and c in ',，、;；':
            left=text[:i].rstrip();right=text[i+1:].lstrip()
            depth=left.count('(')+left.count('（')-left.count(')')-left.count('）')
            argument=c in ',，' and depth>0
            before=(.03 if argument else punctuation['before_em']) if left else 0.
            after=(choice['argument_em'] if argument else punctuation['after_em']) if right else 0.
            kind='handwritten-argument-separator' if argument else 'handwritten-list-separator'
        before*=size;after*=size
        if before or after:
            moved=box.shifted(before,0)
            for r in moved.records:
                r['semantic_operator_spacing']={'model':choice['model'],'kind':kind,
                    'before_pt':before,'after_pt':after,'source_advance_pt':box.width,
                    'padded_advance_pt':box.width+before+after,'native_outline_unchanged':True}
            box=Box(box.width+before+after,box.height,box.baseline,moved.shapes,moved.records)
        result.append(box)
    return hpack(result,size*.055)


def logical(node):
    from .math_nodes import math_strings
    return node if isinstance(node,str) else ''.join(math_strings(node))


def pack_ast(nodes,boxes,ink,size):
    from .engine import Box,hpack
    choice=ink.profile.get('private_semantic_spacing')
    if choice is None:return hpack(boxes,size*.08)
    texts=[logical(n) for n in nodes];parts=[];prefix=''
    punctuation=ink.profile.get('private_math_punctuation')
    for i,box in enumerate(boxes):
        if i:
            left=texts[i-1].rstrip();right=texts[i].lstrip()
            a=left[-1:];b=right[:1];gap=.055*size
            if not left or not right:gap=0.
            elif a in '([{（' or b in ')]}）':gap=.015*size
            elif b in ',，、;；':
                depth=prefix.count('(')+prefix.count('（')-prefix.count(')')-prefix.count('）')
                gap=(.03 if b in ',，' and depth>0 else punctuation['before_em'])*size if punctuation else .015*size
            elif a in ',，、;；':
                depth=prefix.count('(')+prefix.count('（')-prefix.count(')')-prefix.count('）')
                gap=(choice['argument_em'] if depth>0 and a in ',，' else punctuation['after_em'] if punctuation else choice['list_em'])*size
            elif a in '+-' or b in '+-':
                full=''.join(texts)
                position=len(prefix)-1 if a in '+-' else len(prefix)
                before,after,_=character_policy(full,position,choice,True)
                gap=max(.02,after if a in '+-' else before)*size
            elif a in '=>≤≥∈×·→' or b in '=>≤≥∈×·→':gap=.02*size
            parts.append(Box(gap,0,0))
        parts.append(box);prefix+=texts[i]
    return hpack(parts,0.)


def mixed_gap(previous,current,prefix,choice,size,legacy,punctuation=None):
    left=logical(previous.content).rstrip();right=logical(current.content).lstrip()
    if not left or not right:return legacy,'explicit-whitespace'
    a=left[-1:];b=right[:1]
    if re.fullmatch(r'\s*(?:\d+\.\d+\s*)?[（(]\d+[）)]',prefix):
        return choice['number_label_em']*size,'after-subquestion-number'
    if b in '，、。；：？！,;:)]）}':
        if punctuation and b in ',，、;；' and previous.kind=='math':return punctuation['before_em']*size,'before-handwritten-punctuation'
        return choice['punctuation_em']*size,'before-punctuation'
    if a in '，、；,;' and (previous.kind=='math' or current.kind=='math' or len(left)>1 and not han(left[-2]) and not han(b)):
        return (punctuation['after_em'] if punctuation else choice['list_em'])*size,'after-separator'
    if (han(a) and (current.kind=='math' or b.isascii() and b.isalnum()) or
        han(b) and (previous.kind=='math' or a.isascii() and a.isalnum())):
        return choice['han_math_em']*size,'han-math-boundary'
    if previous.kind=='math' or current.kind=='math':return .055*size,'math-span-boundary'
    return legacy,'ordinary-text'
