"""Optional filled-outline weight calibration; no font or layout mutation."""
from functools import lru_cache
import copy
from pathlib import Path
import hashlib
import math

import numpy as np
from .engine import Box, Shape, FontInk, native_math_sources

SCALE = 100000
VERSION = '1.4.0'

def weight_options(profile):
    options = profile.get('math_weight')
    if options is None:
        return None
    if (not isinstance(options, dict) or not {'source_id','target_area_ratio'}<=set(options)
            or not set(options)<={'source_id','target_area_ratio','characters'}
            or not isinstance(options['source_id'], str) or not options['source_id']):
        raise ValueError('Math weight requires source_id and target_area_ratio, plus optional characters')
    ratio = options['target_area_ratio']
    if type(ratio) not in (int, float) or not math.isfinite(ratio) or not .4 <= ratio <= 1:
        raise ValueError('Math weight target_area_ratio must be finite within .4..1')
    if 'characters' in options:
        chars=options['characters']
        if (not isinstance(chars,list) or not chars or len(chars)>128
                or any(not isinstance(c,str) or len(c)!=1 or c.isspace() for c in chars)
                or len(set(chars))!=len(chars)):
            raise ValueError('Math weight characters must be a nonempty distinct glyph list')
    return options

@lru_cache(maxsize=1)
def implementation():
    """在源码或 PyInstaller 冻结态下返回字重模块哈希。"""
    path = Path(__file__)
    digest = (
        hashlib.sha256(path.read_bytes()).hexdigest()
        if path.is_file()
        else hashlib.sha256(f"frozen:{__name__}".encode("utf-8")).hexdigest()
    )
    return {'module': 'handwritten_lab.math_weight', 'sha256': digest}

def dependency():
    try:
        import pyclipper
    except ImportError as exc:
        raise ValueError('Math weight needs optional requirements-math-weight.txt in this Python environment') from exc
    if pyclipper.__version__ != VERSION:
        raise ValueError('Math weight needs pyclipper==' + VERSION)
    return pyclipper

class FilledWeightInk(FontInk):
    """Keep native advance/baseline/size and edit only filled native outlines."""
    def __init__(self, path, profile, pen_paths):
        self.clipper = dependency()
        super().__init__(path, profile, pen_paths)

    def glyph(self, ch, size, seed, natural=1, preview=False, math_mode=False):
        box = super().glyph(ch, size, seed, natural, preview, math_mode)
        target = self.profile['weight_target_area_ratio']
        if not box.shapes or target == 1:
            return box
        if 'weight_characters' in self.profile and ch not in self.profile['weight_characters']:
            return box
        # An explicit symbol/curve fallback has its own source, outside this
        # source-bound operation. Describe the exception instead of altering it.
        if any(r['source'] != self.profile['id'] for r in box.records):
            box.records = [dict(r, math_weight_not_applied='different-source-provider') for r in box.records]
            return box
        if (type(size) not in (int, float) or not math.isfinite(size) or size <= 0
                or len(box.shapes) != 1):
            raise ValueError('Math weight requires a positive finite size and one native filled shape')
        shape = box.shapes[0]
        if shape.stroke or shape.outline_width or shape.image is not None:
            raise ValueError('Math weight requires filled native contours without an extra outline')
        pc = self.clipper
        paths = []
        for contour in shape.contours:
            if (len(contour) < 3 or not np.isfinite(contour).all()
                    or float(np.abs(contour).max()) * SCALE >= 2**60):
                raise ValueError('Invalid or out-of-range native contour for math weight')
            paths.append(np.rint(contour * SCALE).astype(np.int64).tolist())
        clip = pc.Pyclipper()
        clip.AddPaths(paths, pc.PT_SUBJECT, True)
        paths = clip.Execute(pc.CT_UNION, pc.PFT_NONZERO, pc.PFT_NONZERO)
        def topology(p):
            return (sum(pc.Area(c) > 0 for c in p), sum(pc.Area(c) < 0 for c in p))
        original_topology = topology(paths)
        original_area = sum(pc.Area(p) for p in paths)
        if not paths or original_area <= 0:
            raise ValueError('Native glyph has no valid filled area for math weight: ' + ch)
        low, high, best, achieved = 0.0, size * .05, paths, 1.0
        for _ in range(24):
            middle = (low + high) / 2
            offset = pc.PyclipperOffset(2, .002 * SCALE)
            offset.AddPaths(paths, pc.JT_ROUND, pc.ET_CLOSEDPOLYGON)
            candidate = offset.Execute(-middle * SCALE)
            ratio = sum(pc.Area(p) for p in candidate) / original_area
            if candidate and topology(candidate) == original_topology and ratio >= target:
                low, best, achieved = middle, candidate, ratio
            else:
                high = middle
        if not (0 < low and target - 1e-8 <= achieved < 1):
            raise ValueError('Cannot retain native glyph structure while thinning: ' + ch)
        contours = [np.asarray(p, dtype=float) / SCALE for p in best]
        digest = hashlib.sha256(b''.join(p.tobytes() for p in contours)).hexdigest()
        records = [dict(r, source_geometry_sha256=r['geometry_sha256'], geometry_sha256=digest,
            math_weight={'method': 'round-negative-offset-with-target-filled-area',
                'target_area_ratio': target, 'filled_area_ratio': achieved,
                'applied_inset_pt': low, 'guard_limited': achieved > target + .01,
                'components_before_after': list(original_topology),
                'advance_size_baseline_unchanged': True, 'implementation': implementation(),
                'pyclipper': VERSION}) for r in box.records]
        return Box(box.width, box.height, box.baseline, [Shape(contours)], records)

def apply_math_weight(ink):
    options = weight_options(ink.profile)
    applied = getattr(ink, '_math_weight_applied', None)
    if options is None:
        if applied is not None:
            raise ValueError('Math weight changed after application')
        return ink
    source = getattr(ink, 'math_ink', None)
    if source is None or source.profile.get('source_id') != options['source_id']:
        raise ValueError('Math weight requires native source ' + options['source_id'])
    registered = next((s for s in native_math_sources() if s['id'] == options['source_id']), None)
    actual_sha = hashlib.sha256(source.path.read_bytes()).hexdigest()
    if (registered is None or actual_sha != registered['sha256']
            or source.profile['font_sha256'] != actual_sha):
        raise ValueError('Math weight source fingerprint differs from registration')
    for char in options.get('characters',[]):
        if not source.raw(char):
            raise ValueError('Math weight character absent in primary native source: '+char)
    descriptor = dict(copy.deepcopy(options), source_sha256=actual_sha, implementation=implementation())
    if applied is not None and getattr(ink, '_weighted_math_provider', None) is source:
        if descriptor != applied:
            raise ValueError('Math weight changed after application')
        return ink
    profile=dict(source.profile,weight_target_area_ratio=options['target_area_ratio'])
    if 'characters' in options:
        profile['weight_characters']=''.join(sorted(options['characters']))
    adjusted = FilledWeightInk(source.path, profile, source.pen_paths)
    adjusted.symbol_ink, adjusted.symbol_chars = source.symbol_ink, source.symbol_chars
    ink.math_ink = adjusted
    ink.profile = dict(ink.profile, math_font=dict(ink.profile['math_font'],
        profile=adjusted.profile, calibration=adjusted.calibration), applied_math_weight=copy.deepcopy(descriptor))
    ink._math_weight_applied, ink._weighted_math_provider = copy.deepcopy(descriptor), adjusted
    # Keep the existing digit-scale idempotence marker on the composed provider.
    if getattr(ink, '_style_adjusted_math_provider', None) is source:
        ink._style_adjusted_math_provider = adjusted
    return ink
