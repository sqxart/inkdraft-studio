"""Font contours, coherent nonlinear variation, semantic wrapping, and math boxes.

No model inference, network access, system fonts, or historical paths here.
Coordinates are PDF points, with y pointing down and an explicit baseline.
"""
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import math
import unicodedata
import numpy as np
from fontTools.ttLib import TTFont
from fontTools.pens.basePen import BasePen
from .glyph_edits import edit_digit


def stable_seed(*parts):
    return int.from_bytes(hashlib.sha256('|'.join(map(str, parts)).encode()).digest()[:8], 'little')


class FlattenPen(BasePen):
    def __init__(self, glyphset):
        super().__init__(glyphset)
        self.contours = []
        self.current = []

    def _moveTo(self, pt):
        if self.current:
            self._endPath()
        self.current = [np.array(pt, float)]

    def _lineTo(self, pt):
        self.current.append(np.array(pt, float))

    def _curveToOne(self, p1, p2, p3):
        p0 = self.current[-1]
        p1, p2, p3 = map(lambda p: np.array(p, float), (p1, p2, p3))
        distance = np.linalg.norm(p1-p0) + np.linalg.norm(p2-p1) + np.linalg.norm(p3-p2)
        t = np.linspace(0, 1, max(5, min(40, int(distance / 24))))[1:, None]
        self.current.extend((1-t)**3*p0 + 3*(1-t)**2*t*p1 + 3*(1-t)*t*t*p2 + t**3*p3)

    def _qCurveToOne(self, p1, p2):
        p0 = self.current[-1]
        p1, p2 = np.array(p1, float), np.array(p2, float)
        distance = np.linalg.norm(p1-p0) + np.linalg.norm(p2-p1)
        t = np.linspace(0, 1, max(5, min(32, int(distance / 24))))[1:, None]
        self.current.extend((1-t)**2*p0 + 2*(1-t)*t*p1 + t*t*p2)

    def _closePath(self):
        self._endPath()

    def _endPath(self):
        if len(self.current) >= 3:
            self.contours.append(np.array(self.current))
        self.current = []


@dataclass
class Shape:
    contours: list
    stroke: float = 0
    image: object = None
    outline_width: float = 0
    ink_delta: float = 0
    preserve_color: bool = False


@dataclass
class Box:
    width: float
    height: float
    baseline: float
    shapes: list = field(default_factory=list)
    records: list = field(default_factory=list)

    def shifted(self, dx, dy):
        return Box(self.width, self.height, self.baseline,
                   [Shape([p + [dx, dy] for p in s.contours], s.stroke, s.image, s.outline_width, s.ink_delta, s.preserve_color) for s in self.shapes],
                   [dict(r, x=r.get('x', 0)+dx, y=r.get('y', 0)+dy) for r in self.records])


PROTECTED = set('.,;:+−-=±×/|[]()°')
PHRASES = sorted(set(('发射换能器 接收换能器 换能器 连续正弦波 谐振频率 发射参考信号 接收信号 '
                      '接收振幅最大 正交合成模式 示波器 时域模式 同一方向 同方向 斜直线 整波长 半波长 '
                      '平均波长 平均声速 环境温度 极大位置 五组逐差 三组逐差 传播时延 对应波头 '
                      '单一方向 固定时延 距离零点偏差 时基 频率 波长 声速 减小 因此 机械振动').split()), key=lambda x: -len(x))
CLOSING = set('，。；、：！？）》】,.?!;:)]')
INLINE_ASCII_MATH = frozenset('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.,;:+-=/()%[]')


def semantic_units(text):
    units = []
    i = 0
    while i < len(text):
        if text[i] in CLOSING and units:
            units[-1] += text[i]
            i += 1
            continue
        word = next((w for w in PHRASES if text.startswith(w, i)), text[i])
        units.append(word)
        i += len(word)
    return units


class FontInk:
    def __init__(self, path, profile, pen_paths):
        self.path = Path(path)
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        if profile.get('font_sha256') and profile['font_sha256'] != digest:
            raise ValueError('Font source hash mismatch: '+profile['id'])
        self.profile = dict(profile, font_sha256=digest)
        self.font = TTFont(path)
        self.cmap = self.font.getBestCmap()
        self.glyphset = self.font.getGlyphSet()
        self.upem = self.font['head'].unitsPerEm
        self.pen_paths = pen_paths
        self.math_ink = None
        self.symbol_ink = None
        self.symbol_chars = frozenset()
        # One style-level calibration, never normalise each rendered glyph to
        # its changed bounds (which would erase the intended internal variation).
        refs = [self.raw(c) for c in profile.get('reference_glyphs', '记录波长') if ord(c) in self.cmap]
        heights = [np.ptp(np.concatenate(p)[:, 1]) for p in refs if p]
        self.calibration = profile.get('reference_height_em', .90)*self.upem/float(np.median(heights)) if heights else 1

    @lru_cache(maxsize=4096)
    def raw(self, ch):
        if ord(ch) not in self.cmap:
            return None
        pen = FlattenPen(self.glyphset)
        self.glyphset[self.cmap[ord(ch)]].draw(pen)
        pen._endPath()
        return pen.contours

    def glyph(self, ch, size, seed, natural=1.0, preview=False, math_mode=False):
        if ch.isspace():
            return Box(size * .30, size, size * .82)
        source = self.raw(ch)
        if not source:
            if math_mode and self.symbol_ink is not None and ch in self.symbol_chars:
                return self.symbol_ink.glyph(ch, size, seed, natural, preview, math_mode=True)
            native_math = self.profile.get('native_math_font') and math_mode
            fallback_allowed = not native_math or (self.profile.get('allow_shared_symbols') and not (ch.isascii() and ch.isalnum()))
            if native_math and self.profile.get('shared_symbol_chars') is not None:
                fallback_allowed = fallback_allowed and ch in self.profile['shared_symbol_chars']
            if fallback_allowed and ch in self.pen_paths:
                return self.pen_glyph(ch, size, seed, natural)
            if not preview:
                raise ValueError(f'Missing glyph U+{ord(ch):04X} {ch!r} in {self.profile["id"]}')
            p = np.array([[0, 0], [size*.8, 0], [size*.8, size*.8], [0, size*.8]])
            return Box(size, size, size*.82, [Shape([p], .6)],
                       [{'char': ch, 'source': 'MISSING_PREVIEW', 'seed': seed}])
        outline_edit = None
        recipe = self.profile.get('glyph_edits', {}).get(ch) if math_mode else None
        if recipe:
            source, outline_edit = edit_digit(ch, source, recipe, self.upem)
        rng = np.random.default_rng(seed)
        points = np.concatenate(source) / self.upem
        n = len(points)
        # Low-frequency smooth displacement shared by ALL contours/counters of
        # one glyph. Shared fields prevent independently detached stroke parts.
        amp = self.profile['internal_em'] * natural
        if ch in PROTECTED:
            amp = min(amp, .003)
        controls = rng.normal(0, 1, (2, 4))
        x, y = points[:, 0], points[:, 1]
        basis = np.stack([np.sin(math.pi*x)*np.sin(math.pi*y),
                          np.sin(2*math.pi*x)*np.sin(math.pi*y),
                          np.sin(math.pi*x)*np.sin(2*math.pi*y),
                          np.sin(2*math.pi*x)*np.sin(2*math.pi*y)], axis=1)
        delta = basis @ controls.T
        delta -= delta.mean(axis=0)
        peak = float(np.linalg.norm(delta, axis=1).max())
        if peak > 1e-12:
            delta *= amp / peak
        changed = points + delta
        # Area ratio is a cheap counter-collapse guard. Field gradients are
        # additionally bounded by the small em displacement, not boosted for
        # punctuation or tiny closed marks.
        offset = 0
        for contour in source:
            count = len(contour)
            a, b = points[offset:offset+count], changed[offset:offset+count]
            area_a = np.sum(a[:, 0]*np.roll(a[:, 1], -1)-a[:, 1]*np.roll(a[:, 0], -1))
            area_b = np.sum(b[:, 0]*np.roll(b[:, 1], -1)-b[:, 1]*np.roll(b[:, 0], -1))
            if abs(area_a) > .0001 and (area_a*area_b <= 0 or abs(area_b/area_a) < .55):
                # Reject the field; keep the same deterministic source shape.
                changed, amp = points.copy(), 0
                break
            offset += count
        theta = math.radians(rng.normal(0, self.profile['tilt_deg'])*natural)
        rot = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
        changed = (changed-[.5, .4]) @ rot.T + [.5, .4]
        optical_scale = self.profile.get('glyph_scale', {}).get(ch, 1)
        factor = size*self.calibration*optical_scale
        changed *= factor
        changed[:, 1] *= -1
        baseline = .86*size
        changed[:, 1] += baseline
        top_shift = max(0, .35-float(changed[:, 1].min()))
        changed[:, 1] += top_shift
        baseline += top_shift
        # Preserve within-font proportions, adjust only a conservative side
        # bearing; all placement calculations use the resulting actual ink.
        left = float(changed[:, 0].min())
        changed[:, 0] += .35-left
        right = float(changed[:, 0].max())
        contours = list(np.split(changed, np.cumsum([len(p) for p in source])[:-1]))
        width = max(right+.35, size*.15)
        outline = size*self.profile.get('outline_em', 0)
        return Box(width, max(size*1.18, float(changed[:, 1].max())+.3), baseline,
                   [Shape(contours, outline_width=outline)], [{'char': ch, 'source': self.profile['id'], 'seed': seed, 'nominal_size_pt': size,
                                       'internal_peak_em': amp, 'angle_deg': math.degrees(theta),
                                       'optical_scale': optical_scale, 'outline_pt': outline,
                                       'outline_edit': outline_edit,
                                       'geometry_sha256': hashlib.sha256(changed.tobytes()).hexdigest()}])

    def pen_glyph(self, ch, size, seed, natural=1):
        raw = [np.asarray(p, float) for p in self.pen_paths[ch]]
        design = self.profile.get('math_design')
        if design:
            return designed_pen_glyph(raw, ch, size, seed, natural, design)
        # Piecewise-linear legacy designs are smoothly interpolated once at
        # export, then varied here by a small coherent continuous field.
        rng = np.random.default_rng(seed)
        phase = rng.uniform(0, 2*math.pi, 2)
        amp = (.003 if ch in PROTECTED else .016)*natural
        paths = []
        for p in raw:
            d = np.stack([np.sin(p[:, 1]*4+phase[0]), np.sin(p[:, 0]*4+phase[1])], axis=1)*amp
            paths.append((p+d)*size*.82)
        allp = np.concatenate(paths)
        lo, hi = allp.min(0), allp.max(0)
        # Preserve the original design's y position. Cropping every symbol to
        # its own y bbox incorrectly raises minus signs and equal signs.
        paths = [p+[-lo[0]+.35, size*.22] for p in paths]
        pen = max(.40 if size <= 7 else .32, size*self.profile['pen_em'])
        return Box(float(hi[0]-lo[0])+.7, float(hi[1]+size*.22)+.4, size*1.04,
                   [Shape(paths, pen)], [{'char': ch, 'source': 'shared-pen', 'seed': seed, 'nominal_size_pt': size,
                                         'internal_peak_em': amp, 'pen_pt': pen}])

    def run(self, text, size, seed, natural=1, preview=False, math_mode=False):
        if math_mode and getattr(self, 'math_ink', None) is not None:
            return self.math_ink.run(text, size, seed, natural, preview, math_mode=True)
        boxes = []
        for i, c in enumerate(text):
            glyph_seed = stable_seed(seed, i, c)
            if (not math_mode and self.profile.get('inline_ascii_math') and getattr(self, 'math_ink', None) is not None
                    and c in INLINE_ASCII_MATH):
                boxes.append(self.math_ink.glyph(c, size, glyph_seed, natural, preview, math_mode=True))
            elif math_mode and self.profile.get('math_source') == 'shared-pen' and c in self.pen_paths:
                boxes.append(self.pen_glyph(c, size, glyph_seed, natural))
            else:
                boxes.append(self.glyph(c, size, glyph_seed, natural, preview, math_mode))
        if self.profile.get('private_semantic_spacing') is not None:
            from .semantic_spacing import pack_run
            return pack_run(boxes,text,self,size,math_mode)
        return hpack(boxes, size*.055)


def native_math_sources():
    return json.loads(Path(__file__).with_name('native_math_defaults.json').read_text(encoding='utf-8'))['sources']


def attach_math_font(ink, path, allow_shared_symbols=False, symbol_font_path=None, symbol_chars='', shared_symbol_chars=None, math_source_id=None):
    """Use another actual font's glyphs instead of reusing one manual skeleton.

    Latin letters/digits must exist in that font. A separate native symbol font
    requires an explicit whitelist; it can never replace ASCII digits/letters.
    Optional shared curves remain separately identifiable in every glyph record.
    """
    path = Path(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    profile = {'id': 'math-native-'+path.stem, 'internal_em': .008, 'tilt_deg': .20,
               'pen_em': .028, 'reference_glyphs': '0123456789', 'reference_height_em': .80,
               'native_math_font': True, 'allow_shared_symbols': bool(allow_shared_symbols),
               'shared_symbol_chars': sorted(set(shared_symbol_chars)) if shared_symbol_chars is not None else None,
               'rule_em': .028, 'rule_min_pt': .30}
    source = next((s for s in native_math_sources() if s['id'] == math_source_id), None) if math_source_id else next((s for s in native_math_sources() if s['sha256'] == digest), None)
    if math_source_id and (source is None or source['sha256'] != digest):
        raise ValueError('Requested math source does not match the actual font hash')
    if source:
        profile.update(source['profile'], source_status=source['status'], source_id=source['id'])
    ink.math_ink = FontInk(path, profile, ink.pen_paths)
    if bool(symbol_font_path) != bool(symbol_chars):
        raise ValueError('A native symbol font needs an explicit nonempty character whitelist')
    if symbol_font_path:
        # 允许显式白名单包含非 ASCII 希腊字母、数学运算符，以及估计量帽号(U+0302)与中点乘号(·)；严禁任何 ASCII 字母/数字或汉字替代
        if any(not (unicodedata.name(c, '').startswith('GREEK ') or unicodedata.category(c) == 'Sm' or c in ('\u0302', '·')) or c.isascii()
               for c in symbol_chars):
            raise ValueError('Symbol whitelist is limited to non-ASCII Greek/math symbols; no Latin/digits/CJK substitution')
        symbol_font_path = Path(symbol_font_path)
        # 若符号白名单仅包含组合帽号/中点等极小符号，则以原生数字高度校准字号，避免将帽号误放大到整字高度
        symbol_refs = '0123456789' if set(symbol_chars) <= {'\u0302', '·'} else symbol_chars
        symbol_profile = dict(profile, id='math-symbol-native-'+symbol_font_path.stem,
                              reference_glyphs=symbol_refs, allow_shared_symbols=False,
                              glyph_scale={'λ': 1.30}, outline_em=.016)
        provider = FontInk(symbol_font_path, symbol_profile, {})
        if any(not provider.raw(c) for c in symbol_chars):
            raise ValueError('Native symbol font does not contain every whitelisted character')
        ink.math_ink.symbol_ink = provider
        ink.math_ink.symbol_chars = frozenset(symbol_chars)
        profile['symbol_font'] = {'file': symbol_font_path.name,
                                  'sha256': hashlib.sha256(symbol_font_path.read_bytes()).hexdigest(),
                                  'only_when_primary_missing': True, 'characters': ''.join(sorted(set(symbol_chars))),
                                  'profile': symbol_profile, 'calibration': provider.calibration}
    ink.profile = dict(ink.profile, math_source='native-font', math_font={
        'file': path.name, 'sha256': digest,
        'profile': profile, 'calibration': ink.math_ink.calibration})
    return ink


def hpack(boxes, gap=.4):
    if not boxes:
        return Box(0, 0, 0)
    baseline = max(b.baseline for b in boxes)
    below = max(b.height-b.baseline for b in boxes)
    shapes, records, x = [], [], 0
    for i, b in enumerate(boxes):
        q = b.shifted(x, baseline-b.baseline)
        shapes.extend(q.shapes)
        records.extend(q.records)
        x += b.width + (gap if i < len(boxes)-1 else 0)
    return Box(x, baseline+below, baseline, shapes, records)


def designed_pen_glyph(raw, ch, size, seed, natural, design):
    """One coherent writer profile for Latin, digits and fallback symbols.

    Continuous residual fields remove global affine movement; pressure and
    slant are writer-level settings, with small occurrence-level variation.
    This is parametric design, not an inferred distribution of real handwriting.
    """
    rng = np.random.default_rng(seed)
    points = np.concatenate(raw)
    phases = rng.uniform(0, 2*math.pi, 2)
    field = np.stack([np.sin(4*points[:, 1]+phases[0]), np.sin(4*points[:, 0]+phases[1])], axis=1)
    affine_basis = np.column_stack([points, np.ones(len(points))])
    affine = np.linalg.lstsq(affine_basis, field, rcond=None)[0]
    field -= affine_basis @ affine
    peak = float(np.linalg.norm(field, axis=1).max())
    amplitude = min(.003, design['variation_em']*natural) if ch in PROTECTED else design['variation_em']*natural
    if peak < 1e-9:
        field, amplitude = np.zeros_like(points), 0
    else:
        # The derivative of the unprojected sine field has norm <=4.
        # Bound the affine-subtracted derivative globally as well. Keeping its
        # norm <=.45 prevents folds even for very thin i/l/1 designs.
        gradient_bound = 4+float(np.linalg.norm(affine[:2].T, 2))
        factor = min(amplitude/peak, .45/gradient_bound)
        field *= factor
        amplitude = float(np.linalg.norm(field, axis=1).max())
    q = points+field
    slant = design['slant']+rng.normal(0, .012)*natural
    q[:, 0] += (1-q[:, 1])*slant
    q[:, 0] *= design.get('width_scale', 1)
    q *= size*.82
    q[:, 0] += .55-float(q[:, 0].min())
    q[:, 1] += size*.22
    pressure = max(.85, min(1.15, 1+rng.normal(0, design['pressure_jitter'])*natural))
    pen = max(.40 if size <= 7.5 else .32, size*design['pen_em'])*pressure
    if size <= 7.5:
        pen = max(.40, pen)
    # Reserve the real stroke envelope after writer-level slant/pressure.
    dx = max(0, .30+pen/2-float(q[:, 0].min()))
    dy = max(0, .30+pen/2-float(q[:, 1].min()))
    q += [dx, dy]
    paths = list(np.split(q, np.cumsum([len(p) for p in raw])[:-1]))
    return Box(float(q[:, 0].max())+pen/2+.30, float(q[:, 1].max())+pen/2+.30,
               size*1.04+dy, [Shape(paths, pen)],
               [{'char': ch, 'source': 'writer-profile-pen', 'seed': seed, 'nominal_size_pt': size,
                 'internal_peak_em': amplitude, 'pen_pt': pen, 'pressure_factor': pressure,
                 'writer_profile': design['id'], 'slant': slant,
                 'geometry_sha256': hashlib.sha256(q.tobytes()).hexdigest()}])


def rule_width(ink, size):
    if getattr(ink, 'math_ink', None) is not None:
        p = ink.math_ink.profile
        return max(p['rule_min_pt'], size*p['rule_em'])
    design = ink.profile.get('math_design')
    return max(.40, size*design['pen_em']*.90) if design else .4


def validate_fraction_rule(options):
    if isinstance(options,dict) and options.get('model')=='handwritten-slant-v3':
        if not {'model','curve_em','tilt_deg'}<=set(options) or not set(options)<={'model','curve_em','tilt_deg','weight_ratio'}:raise ValueError('Slanted fraction needs curve_em and tilt_deg')
        for key,upper in (('curve_em',.060),('tilt_deg',4.)):
            v=options[key]
            if type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=upper:raise ValueError('Slanted fraction option outside range')
        if 'weight_ratio' in options:
            v=options['weight_ratio']
            if type(v) not in (int,float) or not math.isfinite(v) or not .75<=v<=1.05:raise ValueError('Fraction weight ratio outside range')
        return dict(options)
    if not isinstance(options, dict) or not {'curve_em','tilt_em'}<=set(options) or not set(options)<={'curve_em','tilt_em','model'}:
        raise ValueError('Fraction rule needs explicit curve_em and tilt_em')
    model=options.get('model','bounded-bow-v1')
    if model not in ('bounded-bow-v1','handwritten-bow-v2'):raise ValueError('Unknown fraction rule model')
    limits=(.060,.030) if model=='handwritten-bow-v2' else (.035,.020)
    for key, upper in zip(('curve_em','tilt_em'),limits):
        value = options[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= upper:
            raise ValueError('Fraction rule '+key+' outside its limited range')
    return dict(options)


def fraction_rule_path(ink, width, y, gap, size, seed, natural):
    legacy = np.array([[0, y], [width*.45, y+.045*natural], [width, y+.015*natural]])
    options = ink.profile.get('private_fraction_rule')
    if options is None:
        return legacy
    options = validate_fraction_rule(options)
    strength = min(max(float(natural), 0.), 1.5)
    if options.get('model')=='handwritten-slant-v3':
        rng=np.random.default_rng(stable_seed(seed,'private-fraction-slant-v3'))
        angle=float(rng.choice([-1,1]))*float(rng.uniform(.4,1))*options['tilt_deg']*strength
        t=np.linspace(0.,1.,21)
        drift=math.tan(math.radians(angle))*width
        bow=min(size*options['curve_em'],width*.035)*strength*float(rng.choice([-1,1]))*float(rng.uniform(.4,1))
        offset=drift*(t-.5)+bow*4*t*(1-t)
        path=np.column_stack([width*t,y+offset]) if strength else legacy
        bound=abs(math.tan(math.radians(options['tilt_deg']*strength))*width)/2+min(size*options['curve_em'],width*.035)*strength
        chord=np.linspace(path[0,1],path[-1,1],len(path))
        record={'role':'fraction-rule','seed':int(seed),'font_size_pt':size,'width_pt':width,
                'legacy_path':legacy.tolist(),'path':path.tolist(),'options':options,
                'relative_tilt_deg':angle,'max_vertical_offset_pt':float(np.abs(path[:,1]-y).max()),
                'max_departure_from_chord_pt':float(np.abs(path[:,1]-chord).max()),'clearance_guard_pt':bound,
                'coordinate_space':'local fraction before parent/row placement','advance_and_fraction_semantics_unchanged':True}
        if not hasattr(ink,'_fraction_rule_trace'):ink._fraction_rule_trace=[]
        ink._fraction_rule_trace.append(record)
        return path
    v2=options.get('model')=='handwritten-bow-v2'
    rng = np.random.default_rng(stable_seed(seed, 'private-fraction-rule-v2' if v2 else 'private-fraction-rule-v1'))
    t = np.linspace(0., 1., 17)
    bow = min(size*options['curve_em'], width*(.035 if v2 else .020))*strength
    bow *= float(rng.choice([-1, 1]))*float(rng.uniform(.4, 1.))
    drift = min(size*options['tilt_em'], width*(.020 if v2 else .015))*strength*float(rng.uniform(-1., 1.))
    asymmetry = float(rng.uniform(-.3, .3))
    offset = drift*(t-.5) + bow*4*t*(1-t)*(1+asymmetry*(2*t-1))
    guard = min(gap*(.32 if v2 else .25), size*(.055 if v2 else .035))
    peak = float(np.abs(offset).max())
    if peak > guard:
        offset *= guard/peak
    path = np.column_stack([width*t, y+offset]) if strength else legacy
    chord = np.linspace(path[0, 1], path[-1, 1], len(path))
    record = {'role':'fraction-rule', 'seed':int(seed), 'font_size_pt':size,
              'width_pt':width, 'legacy_path':legacy.tolist(), 'path':path.tolist(),
              'max_vertical_offset_pt':float(np.max(np.abs(path[:,1]-y))),
              'max_departure_from_chord_pt':float(np.max(np.abs(path[:,1]-chord))),
              'clearance_guard_pt':guard, 'options':options,
              'coordinate_space':'local fraction box before row rotation/placement',
              'advance_and_fraction_semantics_unchanged':True}
    if not hasattr(ink, '_fraction_rule_trace'):
        ink._fraction_rule_trace = []
    ink._fraction_rule_trace.append(record)
    return path


def math_box(node, ink, size=12, seed=1, natural=1, preview=False):
    if isinstance(node, dict):
        from .math_nodes import normalize_math
        node = normalize_math(node)
    if isinstance(node, str):
        if ink.profile.get('private_math_punctuation') is not None:
            from .math_punctuation import run_math
            return run_math(ink,node,size,seed,natural,preview)
        return ink.run(node, size, seed, natural, preview=preview, math_mode=True)
    if isinstance(node, list):
        boxes=[math_box(n, ink, size, stable_seed(seed, i), natural, preview) for i,n in enumerate(node)]
        if ink.profile.get('private_semantic_spacing') is not None:
            from .semantic_spacing import pack_ast
            return pack_ast(node,boxes,ink,size)
        return hpack(boxes,size*.08)
    op, *args = node
    if op == 'matrix':
        from .matrix_layout import matrix_box
        return matrix_box(args[0], ink, size, seed, natural, preview)
    if op == 'cases':
        from .math_extensions import cases_box
        return cases_box(args[0], ink, size, seed, natural, preview)
    if op == 'aligned':
        from .math_extensions import aligned_box
        return aligned_box(args[0], ink, size, seed, natural, preview)
    if op == 'lim':
        from .math_extensions import lim_box
        return lim_box(args[0], args[1], ink, size, seed, natural, preview)
    if op == 'vec':
        from .math_extensions import vec_box
        body = math_box(args[0], ink, size, stable_seed(seed, 'vec-body'), natural, preview)
        return vec_box(body, ink, size, seed, natural)
    if op == 'nroot':
        from .math_extensions import nroot_box
        return nroot_box(args[0], args[1], ink, size, seed, natural, preview)
    if op in ('int', 'sum', 'prod'):
        from .large_operators import large_operator_box
        return large_operator_box(op, args, ink, size, seed, natural, preview)
    if op in ('sub', 'sup'):
        from .math_optics import parameters,record as record_optics
        optics=parameters(ink,op,size,seed,natural)
        base = math_box(args[0], ink, size, stable_seed(seed, 'base'), natural, preview)
        script_size=max(7.5,size*.62*(optics['script_scale'] if optics else 1))
        sub = math_box(args[1], ink, script_size, stable_seed(seed, 'script'), natural*.6, preview)
        for record in sub.records:
            record['role'] = 'subscript' if op == 'sub' else 'superscript'
        if getattr(ink, 'math_ink', None) is not None:
            # Align SCRIPT BASELINES, not script top to base baseline. The old
            # formula placed a whole script ascent below the base and made the
            # chosen native font's indices needlessly detached and crowded.
            sy = base.baseline+size*(.27 if op == 'sub' else -.42)-sub.baseline
        else:
            sy = base.baseline-size*.06 if op == 'sub' else -size*.35
        miny = min(0, sy)
        script_gap = .9 if getattr(ink, 'math_ink', None) is not None else .45
        if optics:
            sy+=optics['script_dy_pt'];miny=min(0,sy)
            script_gap=max(.35,script_gap+optics['script_dx_pt'])
            record_optics(ink,optics,actual_script_size_pt=script_size,actual_script_gap_pt=script_gap,
                   actual_script_top_pt=sy,minimum_script_size_pt=7.5)
        b, s = base.shifted(0, -miny), sub.shifted(base.width+script_gap, sy-miny)
        return Box(base.width+sub.width+script_gap, max(base.height, sy+sub.height)-miny,
                   base.baseline-miny, b.shapes+s.shapes, b.records+s.records)
    if op == 'frac':
        from .math_optics import parameters,record as record_optics
        optics=parameters(ink,op,size,seed,natural)
        numerator_size=size*.84*(optics['numerator_scale'] if optics else 1)
        denominator_size=size*.84*(optics['denominator_scale'] if optics else 1)
        a = math_box(args[0], ink, numerator_size, stable_seed(seed, 'num'), natural, preview)
        b = math_box(args[1], ink, denominator_size, stable_seed(seed, 'den'), natural, preview)
        width = max(a.width, b.width)+size*.60
        pen=rule_width(ink,size)
        weight=ink.profile.get('private_fraction_rule',{}).get('weight_ratio')
        reference=None
        if weight is not None:
            from .math_strokes import equals_width
            reference=equals_width(ink,size);pen=reference*weight
        gap, y = max(1.5, size*.15), a.height+size*.15
        if weight is not None:
            gap=max(gap,1.5+pen/2);y=a.height+gap
        ax=(width-a.width)/2+(optics['numerator_dx_pt'] if optics else 0)
        bx=(width-b.width)/2+(optics['denominator_dx_pt'] if optics else 0)
        aa, bb = a.shifted(ax, 0), b.shifted(bx, y+gap)
        if optics:record_optics(ink,optics,actual_numerator_size_pt=numerator_size,actual_denominator_size_pt=denominator_size,
                         actual_numerator_left_pt=ax,actual_denominator_left_pt=bx,fraction_width_pt=width)
        # Existing styles keep the exact legacy rule. Private opt-in variation
        # stays inside the numerator/denominator clearance and original width.
        line = fraction_rule_path(ink, width, y, gap, size, seed, natural)
        if ink.profile.get('private_fraction_rule',{}).get('model')=='handwritten-slant-v3':
            upper=max(0.,y-float(line[:,1].min()));lower=max(0.,float(line[:,1].max())-y)
            line=line+[0,upper]
            bb=b.shifted(bx,y+gap+upper+lower)
            trace=ink._fraction_rule_trace[-1]
            trace.update(path=line.tolist(),added_upper_clearance_pt=upper,added_lower_clearance_pt=lower,
                         minimum_numerator_gap_pt=float(line[:,1].min())-a.height,
                         minimum_denominator_gap_pt=y+gap+upper+lower-float(line[:,1].max()))
            if weight is not None:
                trace.update(stroke_width_pt=pen,reference_equals_width_pt=reference,
                    minimum_numerator_ink_gap_pt=trace['minimum_numerator_gap_pt']-pen/2,
                    minimum_denominator_ink_gap_pt=trace['minimum_denominator_gap_pt']-pen/2)
            return Box(width,y+gap+upper+lower+b.height,y+upper+size*.30,
                       aa.shapes+[Shape([line],pen)]+bb.shapes,aa.records+bb.records)
        return Box(width, y+gap+b.height, y+size*.30,
                   aa.shapes+[Shape([line], rule_width(ink, size))]+bb.shapes, aa.records+bb.records)
    if op == 'hat':
        from .native_hat import hat_box
        body=math_box(args[0],ink,size,stable_seed(seed,'hat-body'),natural,preview)
        return hat_box(body,ink,size,seed,natural)
    if op == 'bar':
        from .math_strokes import mean_bar_box
        body=math_box(args[0],ink,size,stable_seed(seed,'bar-body'),natural,preview)
        return mean_bar_box(body,ink,size,seed,natural,args[0])
    if op == 'sqrt':
        b = math_box(args[0], ink, size, stable_seed(seed, 'root'), natural, preview)
        if ink.profile.get('private_root_rule') is not None:
            from .native_root import native_root_box
            return native_root_box(b,ink,size,seed,natural)
        dx, dy = size*.85, 2.1
        inner = b.shifted(dx, dy)
        path = np.array([[0, b.height*.60], [size*.20, b.height*.54], [size*.39, b.height+.7],
                         [size*.73, .4], [dx+b.width+.4, .4]])
        return Box(dx+b.width+.8, b.height+dy, b.baseline+dy, [Shape([path], rule_width(ink, size))]+inner.shapes, inner.records)
    if op == 'abs':
        inner = math_box(args[0], ink, size, stable_seed(seed, 'in'), natural, preview)
        if ink.profile.get('private_absolute_rule') is not None:
            from .native_absolute import native_absolute_box
            return native_absolute_box(inner,ink,size,seed,natural)
        moved = inner.shifted(2.4, 0)
        paths = [np.array([[.5, .2], [.55, inner.height-.2]]),
                 np.array([[inner.width+4.2, .2], [inner.width+4.15, inner.height-.2]])]
        return Box(inner.width+4.8, inner.height, inner.baseline,
                   [Shape(paths, rule_width(ink, size))]+moved.shapes, moved.records)
    raise ValueError('Unsupported math node: ' + str(op))


def paragraph(text, ink, size, width, leading, seed=1, natural=1, preview=False):
    units = semantic_units(text)
    lines, current, used = [], [], 0
    for i, unit in enumerate(units):
        box = ink.run(unit, size, stable_seed(seed, i, unit), natural, preview)
        if box.width > width:
            raise ValueError(f'Semantic unit exceeds region: {unit!r}')
        gap = .20 + .15*natural*(1+math.sin(i*.77))
        if current and used+gap+box.width > width:
            lines.append(current)
            current, used = [], 0
        current.append((unit, box, gap if current else 0))
        used += box.width + current[-1][2]
    if current:
        lines.append(current)
    shapes, records, meta = [], [], []
    for row, items in enumerate(lines):
        x = 0
        for i, (unit, box, gap) in enumerate(items):
            x += gap
            # Slow, correlated baseline motion across the line, not independent
            # random jumps at every character. The row envelope stays bounded.
            drift = natural*size*.018*math.sin(x/width*math.pi*1.4 + row*.9)
            q = box.shifted(x, row*leading+drift)
            shapes.extend(q.shapes)
            records.extend(q.records)
            x += box.width
        meta.append({'text': ''.join(t for t, _, _ in items), 'width_pt': x})
    height = max((p[:, 1].max() for s in shapes for p in s.contours), default=0)+1
    return Box(width, height, size*.86, shapes, records), meta


def draw_box(canvas, box, x, top, page_height, color=(.10, .11, .12), weight=1):
    canvas.setFillColorRGB(*color)
    canvas.setStrokeColorRGB(*color)
    active_delta = 0
    active_color = color
    for shape in box.shapes:
        if shape.ink_delta != active_delta:
            active_color = tuple(max(.01, min(.23, c+shape.ink_delta)) for c in color) if shape.ink_delta else color
            canvas.setFillColorRGB(*active_color)
            canvas.setStrokeColorRGB(*active_color)
            active_delta = shape.ink_delta
        if shape.image is not None:
            from PIL import Image
            from reportlab.lib.utils import ImageReader
            source = shape.image.convert('RGBA')
            if shape.preserve_color:
                stamp = source
            else:
                stamp = Image.new('RGBA', source.size, tuple(round(v*255) for v in active_color)+(255,))
                stamp.putalpha(source.getchannel('A'))
            # 若轮廓为顺时针四角点 [tl, tr, br, bl]，按边向量精确还原旋转角与尺寸。
            if len(shape.contours) == 1 and len(shape.contours[0]) == 4:
                tl, tr, _, bl = shape.contours[0]
                vx = tr - tl
                vy = bl - tl
                w_pt = float(np.hypot(vx[0], vx[1]))
                h_pt = float(np.hypot(vy[0], vy[1]))
                angle_rad = math.atan2(float(vx[1]), float(vx[0]))
                if w_pt > 1e-6 and h_pt > 1e-6:
                    bx = x + float(bl[0])
                    by = page_height - top - float(bl[1])
                    if abs(angle_rad) > 1e-5:
                        canvas.saveState()
                        canvas.translate(bx, by)
                        canvas.rotate(-math.degrees(angle_rad))
                        canvas.drawImage(ImageReader(stamp), 0.0, 0.0, width=w_pt, height=h_pt, mask='auto')
                        canvas.restoreState()
                    else:
                        canvas.drawImage(ImageReader(stamp), bx, by, width=w_pt, height=h_pt, mask='auto')
                    continue
            points = np.concatenate(shape.contours)
            lo, hi = points.min(0), points.max(0)
            canvas.drawImage(ImageReader(stamp), x+lo[0], page_height-top-hi[1],
                             width=hi[0]-lo[0], height=hi[1]-lo[1], mask='auto')
            continue
        path = canvas.beginPath()
        for contour in shape.contours:
            path.moveTo(x+contour[0, 0], page_height-top-contour[0, 1])
            for px, py in contour[1:]:
                path.lineTo(x+px, page_height-top-py)
            if not shape.stroke:
                path.close()
        if shape.stroke:
            canvas.setLineWidth(shape.stroke*weight)
            canvas.setLineCap(1)
            canvas.setLineJoin(1)
            canvas.drawPath(path, fill=0, stroke=1)
        else:
            if shape.outline_width:
                canvas.setLineWidth(shape.outline_width*weight)
                canvas.setLineCap(1)
                canvas.setLineJoin(1)
            canvas.drawPath(path, fill=1, stroke=bool(shape.outline_width), fillMode=1)
