"""Select calibrated providers without changing historical font behavior."""
from pathlib import Path
import copy
import hashlib
import math

import numpy as np

from .engine import Box,Shape,FontInk,INLINE_ASCII_MATH,stable_seed,native_math_sources
from .math_weight import weight_options, apply_math_weight
from .region_layout import region_alignment_option

_BODY_UNITS=frozenset('℃±')

def _finite(value,name,low,high):
    if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
        raise ValueError(f'{name} must be finite within {low}..{high}')
    return float(value)

def _math_options(profile):
    adjustment=profile.get('math_adjustment')
    if adjustment is None:
        return None
    if (not isinstance(adjustment,dict) or not {'source_id'}<set(adjustment)
            or not set(adjustment)<={'source_id','digit_scale','character_scales'}
            or not isinstance(adjustment['source_id'],str) or not adjustment['source_id']):
        raise ValueError('Math adjustment requires source_id plus digit_scale and/or character_scales')
    if 'digit_scale' in adjustment:
        _finite(adjustment['digit_scale'],'Math digit scale',.5,1.5)
    if 'character_scales' in adjustment:
        scales=adjustment['character_scales']
        if (not isinstance(scales,dict) or not scales or len(scales)>128
                or any(not isinstance(c,str) or len(c)!=1 or c.isspace() for c in scales)):
            raise ValueError('Math character_scales requires a nonempty map of distinct nonspace glyphs')
        for char,value in scales.items():
            _finite(value,'Math character scale '+char,.5,1.5)
        if 'digit_scale' in adjustment and any(c in '0123456789' for c in scales):
            raise ValueError('Math digit_scale and character_scales must not overlap')
    return adjustment

def _implementation():
    """在源码或 PyInstaller 冻结态下返回样式加载模块哈希。"""
    path = Path(__file__)
    digest = (
        hashlib.sha256(path.read_bytes()).hexdigest()
        if path.is_file()
        else hashlib.sha256(f"frozen:{__name__}".encode("utf-8")).hexdigest()
    )
    return {'module': 'handwritten_lab.style_loader', 'sha256': digest}

class PlacementOnlyInk(FontInk):
    """Translate original body glyphs; keep inline math fixed unless disabled."""
    baseline_em=.045
    gap_em=.025

    def glyph(self,ch,size,seed,natural=1,preview=False,math_mode=False):
        if math_mode:
            return super().glyph(ch,size,seed,natural,preview,math_mode=True)
        if not ch.isspace() and not self.raw(ch):
            allowed=self.profile.get('body_symbol_fallback_chars',[])
            if ch in allowed:
                if self.math_ink is None or not self.math_ink.raw(ch):
                    raise ValueError('Approved body unit provider unavailable: '+ch)
                box=self.math_ink.glyph(ch,size,seed,natural,preview,math_mode=True)
                box.records=[dict(r,explicit_unit_fallback=True,original_character=ch,
                    missing_in_chinese_source=self.profile['id'],fallback_whitelist=''.join(allowed)) for r in box.records]
                return box
            if not preview:
                raise ValueError('Body glyph missing outside approved unit whitelist: '+ch)
            path=np.array([[0,0],[size*.8,0],[size*.8,size*.8],[0,size*.8]])
            return Box(size,size,size*.82,[Shape([path],.6)],
                       [{'char':ch,'source':'MISSING_PREVIEW','seed':seed}])
        return super().glyph(ch,size,seed,0,preview,math_mode=False)

    def run(self,text,size,seed,natural=1,preview=False,math_mode=False):
        if math_mode:
            return super().run(text,size,seed,natural,preview,math_mode=True)
        supplied=_finite(natural,'Placement naturalness',0,1.5)
        strength=min(1.5,supplied*self.profile.get('placement_default_strength',1))
        # The accepted placement trials hold inline math at its selected default.
        # An explicit "none" must nevertheless disable ALL additional variation.
        math_natural=0 if strength==0 else 1
        glyphs=[]
        for index,char in enumerate(text):
            glyph_seed=stable_seed(seed,index,char)
            if char in INLINE_ASCII_MATH and self.math_ink is not None:
                glyph=self.math_ink.glyph(char,size,glyph_seed,math_natural,preview,math_mode=True)
            else:
                glyph=self.glyph(char,size,glyph_seed,math_natural,preview)
            glyphs.append((char,glyph))
        if not glyphs:
            return Box(0,0,0)
        baseline=max(g.baseline for _,g in glyphs)
        below=max(g.height-g.baseline for _,g in glyphs)
        phase=np.random.default_rng(stable_seed(seed,'placement-only')).uniform(0,2*np.pi,2)
        x,shapes,records=0.0,[],[]
        max_drift=size*self.baseline_em*strength
        for index,(char,glyph) in enumerate(glyphs):
            wave=.64*np.sin(index*.45+phase[0])+.36*np.sin(index*.9+phase[1])
            drift=max_drift*(.5+.5*wave)
            shifted=glyph.shifted(x,baseline-glyph.baseline+drift)
            shapes.extend(shifted.shapes)
            records.extend(dict(r,placement_naturalness=strength,
                placement_baseline_offset_pt=float(drift),placement_only=True) for r in shifted.records)
            x+=glyph.width
            if index+1<len(glyphs):
                wave_gap=.65*np.sin(index*.6+phase[1])+.35*np.sin(index*.15+phase[0])
                gap=size*.055+size*self.gap_em*strength*wave_gap
                assert gap>0
                x+=gap
        return Box(x,baseline+below+max_drift,baseline,shapes,records)

def create_chinese_ink(path,profile,pen_paths):
    """Profiles without a new provider keep the original FontInk path exactly."""
    _math_options(profile)
    weight_options(profile)
    region_alignment_option(profile)
    from .pen_effects import effect_options
    effect_options(profile)
    kind=profile.get('provider','native-font')
    if kind=='native-font':
        if any(k in profile for k in ('placement','body_symbol_fallback_chars','placement_default_strength')):
            raise ValueError('Placement/body-unit options require placement-only provider')
        return FontInk(path,profile,pen_paths)
    if kind!='placement-only':
        raise ValueError('Unknown font provider: '+str(kind))
    placement=profile.get('placement',{'baseline_em':.045,'gap_em':.025})
    if not isinstance(placement,dict) or set(placement)!={'baseline_em','gap_em'}:
        raise ValueError('Placement requires exactly baseline_em and gap_em')
    baseline=_finite(placement['baseline_em'],'Placement baseline_em',0,.10)
    gap=_finite(placement['gap_em'],'Placement gap_em',0,.035)
    if 'placement_default_strength' in profile:
        _finite(profile['placement_default_strength'],'Placement default strength',.1,1.5)
    chars=profile.get('body_symbol_fallback_chars',[])
    if (not isinstance(chars,list) or any(not isinstance(c,str) or len(c)!=1 or c not in _BODY_UNITS for c in chars)
            or len(set(chars))!=len(chars)):
        raise ValueError('Body symbol fallback is limited to missing ℃ and ±')
    if any(type(profile.get(key,0)) not in (int,float) or profile.get(key,0)!=0
           for key in ('internal_em','tilt_deg','outline_em')):
        raise ValueError('Placement-only body glyphs require zero warp, tilt and outline')
    params=dict(profile,internal_em=0,tilt_deg=0,outline_em=0,
        provider_audit=dict(_implementation(),inline_math_variation='fixed-default-except-none'))
    ink=PlacementOnlyInk(path,params,pen_paths)
    ink.baseline_em,ink.gap_em=baseline,gap
    return ink

def _apply_digit_adjustment(ink):
    """Apply source-bound relative sizes once; undeclared glyphs keep source defaults."""
    options=_math_options(ink.profile)
    if options is None:
        return ink
    math_ink=getattr(ink,'math_ink',None)
    if math_ink is None or math_ink.profile.get('source_id')!=options['source_id']:
        raise ValueError('Style math adjustment requires native source '+options['source_id'])
    source=next((s for s in native_math_sources() if s['id']==options['source_id']),None)
    actual_sha=hashlib.sha256(math_ink.path.read_bytes()).hexdigest()
    if source is None or actual_sha!=source['sha256'] or math_ink.profile['font_sha256']!=actual_sha:
        raise ValueError('Style math adjustment source fingerprint differs from its registration')
    for char in options.get('character_scales',{}):
        if not math_ink.raw(char):
            raise ValueError('Math character scale absent in primary native source: '+char)
    descriptor=dict(copy.deepcopy(options),source_sha256=math_ink.profile['font_sha256'],implementation=_implementation())
    applied=getattr(ink,'_style_math_adjustment_applied',None)
    if applied is not None and getattr(ink,'_style_adjusted_math_provider',None) is math_ink:
        if applied!=descriptor:
            raise ValueError('Style math adjustment changed after application')
        return ink
    scales=dict(math_ink.profile.get('glyph_scale',{}))
    if 'digit_scale' in options:
        scales.update({ch:scales.get(ch,1)*options['digit_scale'] for ch in '0123456789'})
    scales.update({ch:scales.get(ch,1)*value for ch,value in options.get('character_scales',{}).items()})
    adjusted=FontInk(math_ink.path,dict(math_ink.profile,glyph_scale=scales),math_ink.pen_paths)
    adjusted.symbol_ink,adjusted.symbol_chars=math_ink.symbol_ink,math_ink.symbol_chars
    ink.math_ink=adjusted
    ink.profile=dict(ink.profile,math_font=dict(ink.profile['math_font'],
        profile=adjusted.profile,calibration=adjusted.calibration),applied_math_adjustment=copy.deepcopy(descriptor))
    ink._style_math_adjustment_applied=copy.deepcopy(descriptor)
    ink._style_adjusted_math_provider=adjusted
    return ink

def apply_style_math_adjustment(ink):
    """Compose opt-in source-bound digit size and filled-outline weight once."""
    weight_options(ink.profile)
    _apply_digit_adjustment(ink)
    return apply_math_weight(ink)
