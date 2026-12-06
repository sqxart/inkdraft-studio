"""Versioned, explicit mathematical digit edits on copied source contours.

The original TTF, Chinese glyphs, and every other math glyph stay untouched.
"""
import numpy as np

EDIT_ID = 'lab-chen-digit-fit-v1'
FLAT_SEVEN_ID = 'lab-chen-seven-flat-v2'


def _clip_below(points, ceiling):
    clipped = []
    for a, b in zip(points, np.roll(points, -1, axis=0)):
        ai, bi = a[1] <= ceiling, b[1] <= ceiling
        if ai:
            clipped.append(a.copy())
        if ai != bi:
            t = (ceiling-a[1])/(b[1]-a[1])
            clipped.append(a+t*(b-a))
    return np.asarray(clipped)


def _horizontal_span(points, y):
    crossings = []
    for a, b in zip(points, np.roll(points, -1, axis=0)):
        if (a[1] <= y < b[1]) or (b[1] <= y < a[1]):
            crossings.append(a[0]+(y-a[1])*(b[0]-a[0])/(b[1]-a[1]))
    crossings.sort()
    if len(crossings) != 2:
        raise ValueError('Digit stem is not a single interval at the validated trim height')
    return crossings


def edit_digit(ch, source, recipe, upem):
    if recipe['id'] not in [EDIT_ID, FLAT_SEVEN_ID] or upem != 1024 or len(source) != 1:
        raise ValueError('Digit edit does not match its validated source geometry')
    p = np.array(source[0], dtype=float, copy=True)
    if ch == '1' and recipe['id'] == EDIT_ID and recipe['operation'] == 'stem-only-upright':
        ceiling = 450.0
        stem = _clip_below(p, ceiling)
        ys = np.linspace(125, 425, 9)
        centers = np.array([sum(_horizontal_span(p, y))/2 for y in ys])
        slope, _ = np.polyfit(ys, centers, 1)
        # Straighten the original stem's global lean while retaining its
        # existing edge/width variations. No flick, serif, or foot is added.
        stem[:, 0] -= slope*(stem[:, 1]-ceiling)
        edges = [i for i in range(len(stem)) if np.isclose(stem[i, 1], ceiling)
                 and np.isclose(stem[(i+1) % len(stem), 1], ceiling)]
        if len(edges) != 1:
            raise ValueError('Cannot locate the unique trimmed stem cap')
        i = edges[0]
        a, b = stem[i], stem[(i+1) % len(stem)]
        if a[0] >= b[0]:
            raise ValueError('Unexpected source outline winding')
        cx, radius = (a[0]+b[0])/2, (b[0]-a[0])/2
        top = float(p[:, 1].max())
        theta = np.linspace(np.pi, 0, 20)
        cap = np.column_stack([cx+radius*np.cos(theta), top-radius+radius*np.sin(theta)])
        changed = np.concatenate([stem[:i+1], cap, stem[i+1:]])
        detail = {'id': EDIT_ID, 'operation': recipe['operation'], 'source_digit': ch,
                  'trim_at_font_y': ceiling, 'removed_stem_lean': float(slope),
                  'top_flick_removed': True, 'new_head_added': False}
    elif ch == '7' and recipe['id'] == EDIT_ID and recipe['operation'] == 'extend-top-left':
        amount = float(recipe['extension_factor'])
        if not 0 < amount <= .5:
            raise ValueError('Top-bar extension exceeds its limited adjustment range')
        changed = p.copy()
        t = np.clip((p[:, 1]-480)/80, 0, 1)
        blend = t*t*(3-2*t)
        changed[:, 0] -= amount*np.maximum(0, 230-p[:, 0])*blend
        detail = {'id': EDIT_ID, 'operation': recipe['operation'], 'source_digit': ch,
                  'extension_factor': amount, 'unchanged_below_font_y': 480,
                  'left_extension_font_units': float(p[:, 0].min()-changed[:, 0].min()),
                  'middle_crossbar_added': False}
    elif ch == '7' and recipe['id'] == FLAT_SEVEN_ID and recipe['operation'] == 'flat-extended-top':
        # Keep the actual native lower body. Rebuild only the curved cap above
        # the same trim height as two flat bar edges and modest rounded turns.
        ceiling = 480.0
        lower = _clip_below(p, ceiling)
        edges = [i for i in range(len(lower)) if np.isclose(lower[i, 1], ceiling)
                 and np.isclose(lower[(i+1) % len(lower), 1], ceiling)]
        if len(edges) != 1:
            raise ValueError('Cannot locate the unique seven cap')
        i = edges[0]
        a, b = lower[i], lower[(i+1) % len(lower)]
        if a[0] >= b[0]:
            raise ValueError('Unexpected source outline winding')
        top = float(p[:, 1].max())
        thickness = float(recipe['bar_thickness_font_units'])
        extension = float(recipe['left_extension_font_units'])
        if not 30 <= thickness <= 55 or not 30 <= extension <= 80:
            raise ValueError('Seven cap exceeds its validated size range')
        bottom, radius = top-thickness, thickness/2
        left = float(p[:, 0].min())-extension
        left_cx, outer_x = left+radius, b[0]
        # The inner turn joins the unchanged stem without a thick roof/hump.
        turn = min(20.0, (bottom-ceiling)/4)
        start = np.array([a[0], bottom-turn])
        control = np.array([a[0], bottom])
        finish = np.array([a[0]-turn, bottom])
        t = np.linspace(0, 1, 16)[:, None]
        inner = (1-t)**2*start+2*(1-t)*t*control+t*t*finish
        theta = np.linspace(-np.pi/2, -3*np.pi/2, 20)
        left_cap = np.column_stack([left_cx+radius*np.cos(theta), top-radius+radius*np.sin(theta)])
        theta = np.linspace(np.pi/2, 0, 12)
        outer_turn = np.column_stack([outer_x-radius+radius*np.cos(theta), top-radius+radius*np.sin(theta)])
        head = np.concatenate([inner, left_cap, outer_turn])
        changed = np.concatenate([lower[:i+1], head, lower[i+1:]])
        detail = {'id': FLAT_SEVEN_ID, 'operation': recipe['operation'], 'source_digit': ch,
                  'unchanged_below_font_y': ceiling, 'bar_thickness_font_units': thickness,
                  'left_extension_font_units': float(p[:, 0].min()-changed[:, 0].min()),
                  'top_bar_slope': 0, 'curved_roof_removed': True, 'middle_crossbar_added': False}
    else:
        raise ValueError('Unsupported digit edit')
    return [changed], detail
