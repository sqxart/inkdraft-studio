"""扩展理工数学节点渲染：向量箭头、高次根号、分段函数、对齐方程组与极限上下限。"""

from __future__ import annotations

import math

import numpy as np

from .engine import Box, Shape, math_box, rule_width, stable_seed


def _ink_bounds(box: Box) -> tuple[float, float, float, float]:
    """返回盒内真实墨迹外包盒 (x0, y0, x1, y1)。"""
    contours = [p for s in box.shapes for p in s.contours if len(p)]
    if not contours:
        return (0.0, 0.0, float(box.width), float(box.height))
    points = np.concatenate(contours)
    pen = max((max(s.stroke, s.outline_width) for s in box.shapes), default=0.0) * 0.55
    return (
        float(points[:, 0].min() - pen),
        float(points[:, 1].min() - pen),
        float(points[:, 0].max() + pen),
        float(points[:, 1].max() + pen),
    )


def _arrow_pen(ink, size: float) -> float:
    if getattr(ink, "math_ink", None) is not None:
        try:
            from .math_strokes import equals_width

            return max(0.36, equals_width(ink, size) * 0.72)
        except ValueError:
            pass
    return max(0.36, rule_width(ink, size) * 0.95)


def vec_box(body: Box, ink, size: float, seed: int, natural: float) -> Box:
    """在向量主干上方居中绘制手写质感右向箭头。"""
    bx0, by0, bx1, _ = _ink_bounds(body)
    pen = _arrow_pen(ink, size)
    strength = min(max(float(natural), 0.0), 1.5)
    rng = np.random.default_rng(stable_seed(seed, "vec-arrow"))

    body_w = max(0.0, bx1 - bx0)
    span = max(body_w + size * 0.18, size * 0.62)
    cx = (bx0 + bx1) * 0.5
    x0 = cx - span * 0.5
    x1 = cx + span * 0.5

    head_len = min(span * 0.42, max(2.6, size * 0.22))
    head_wing = head_len * 0.58
    gap = max(1.6, size * 0.11)
    y_shaft = by0 - gap - head_wing * 0.85 - pen * 0.5

    t = np.linspace(0.0, 1.0, 17)
    tilt = float(rng.uniform(-0.015, 0.015)) * size * strength * (t - 0.5)
    bow = float(rng.uniform(-0.014, 0.014)) * size * strength * 4.0 * t * (1.0 - t)
    shaft = np.column_stack([x0 + span * t, y_shaft + tilt + bow])
    tip_x = float(shaft[-1, 0])
    tip_y = float(shaft[-1, 1])

    wing_jitter = float(rng.uniform(-0.08, 0.08)) * head_wing * strength
    upper_wing = np.array([
        [tip_x - head_len, tip_y - head_wing + wing_jitter],
        [tip_x - head_len * 0.45, tip_y - head_wing * 0.48],
        [tip_x, tip_y],
    ])
    lower_wing = np.array([
        [tip_x, tip_y],
        [tip_x - head_len * 0.48, tip_y + head_wing * 0.44],
        [tip_x - head_len * 0.96, tip_y + head_wing * 0.88 + wing_jitter * 0.5],
    ])

    arrow_shapes = [Shape([shaft], pen), Shape([upper_wing, lower_wing], pen * 0.94)]
    min_y = min(float(shaft[:, 1].min()), float(upper_wing[:, 1].min())) - pen * 0.6
    shift_y = max(0.0, 0.35 - min_y)
    shift_x = max(0.0, 0.35 - (x0 - pen * 0.5))

    if shift_x or shift_y:
        arrow_shapes = [
            Shape([c + [shift_x, shift_y] for c in s.contours], s.stroke)
            for s in arrow_shapes
        ]
    moved_body = body.shifted(shift_x, shift_y)
    width = max(moved_body.width, x1 + shift_x + pen * 0.6 + 0.35)
    height = max(moved_body.height, float(lower_wing[:, 1].max()) + shift_y + pen * 0.6 + 0.35)
    return Box(width, height, moved_body.baseline, arrow_shapes + moved_body.shapes, moved_body.records)


def nroot_box(degree_node, body_node, ink, size: float, seed: int, natural: float, preview: bool = False) -> Box:
    """高次根号：将缩小后的根指数置于根号左上勾上方并防止重叠。"""
    root = math_box(("sqrt", body_node), ink, size, stable_seed(seed, "nroot-sqrt"), natural, preview)
    deg_size = max(6.8, size * 0.50)
    deg = math_box(degree_node, ink, deg_size, stable_seed(seed, "nroot-deg"), natural * 0.75, preview)
    for rec in deg.records:
        rec["role"] = "root-index"

    rx0, ry0, rx1, ry1 = _ink_bounds(root)
    dx0, dy0, dx1, dy1 = _ink_bounds(deg)
    deg_w = max(0.5, dx1 - dx0)
    deg_h = max(0.5, dy1 - dy0)

    # 测定根号左侧 V 勾大致水平区间的顶部位置，让根指数落在左勾外上方
    root_pts = np.concatenate([p for s in root.shapes for p in s.contours if len(p)])
    hook_zone = root_pts[root_pts[:, 0] <= rx0 + max(size * 0.42, (rx1 - rx0) * 0.25)]
    hook_y = float(hook_zone[:, 1].min()) if len(hook_zone) else (ry0 + (ry1 - ry0) * 0.42)
    # 若左勾几乎与顶部等高（例如极矮小根号），以根号高度 45% 处作为指数承托基准
    hook_y = max(hook_y, ry0 + (ry1 - ry0) * 0.38)

    # 尽量将根指数放在根号左斜肩左上方，与根号主体保留净距
    gap_y = max(1.0, size * 0.06)
    gap_x = max(1.0, size * 0.05)
    deg_target_x = rx0 + size * 0.26 - deg_w - dx0
    deg_target_y = hook_y - gap_y - dy1

    # 检测在 [deg_target_y..hook_y] 水平带上根号左侧墨迹的最小 X，避免右上斜杠穿过根指数
    upper_band = root_pts[(root_pts[:, 1] >= deg_target_y + dy0 - 0.5) & (root_pts[:, 1] <= hook_y + 0.5)]
    if len(upper_band):
        wall_x = float(upper_band[:, 0].min())
        if deg_target_x + dx1 > wall_x - gap_x:
            deg_target_x = wall_x - gap_x - dx1

    shift_x = max(0.0, 0.35 - (deg_target_x + dx0))
    shift_y = max(0.0, 0.35 - (deg_target_y + dy0))

    moved_deg = deg.shifted(deg_target_x + shift_x, deg_target_y + shift_y)
    moved_root = root.shifted(shift_x, shift_y)

    width = max(moved_root.width, deg_target_x + shift_x + dx1 + 0.4)
    height = max(moved_root.height, deg_target_y + shift_y + dy1 + 0.4)
    return Box(
        width,
        height,
        moved_root.baseline,
        moved_deg.shapes + moved_root.shapes,
        moved_deg.records + moved_root.records,
    )


def _hand_left_brace(x_left: float, width: float, y_top: float, y_bottom: float, size: float, seed: int, natural: float, pen: float) -> Shape:
    """绘制与正文字迹协调的手写左大括号（中尖唯一且不劈叉）。"""
    rng = np.random.default_rng(stable_seed(seed, "cases-brace"))
    strength = min(max(float(natural), 0.0), 1.5)
    height = max(size * 1.4, y_bottom - y_top)
    y_mid = (y_top + y_bottom) * 0.5
    x_outer = x_left + width
    x_stem = x_left + width * 0.52
    x_tip = x_left

    def half_curve(y0: float, y1: float, flip: float) -> np.ndarray:
        n = 28
        t = np.linspace(0.0, 1.0, n)
        # 前段向内弯折进竖干，后段光滑收敛到尖峰
        ys = y0 + (y1 - y0) * t
        s1 = 0.5 * (1.0 - np.cos(np.pi * np.clip(t / 0.28, 0.0, 1.0)))
        s2 = 0.5 * (1.0 - np.cos(np.pi * np.clip((t - 0.72) / 0.28, 0.0, 1.0)))
        xs = x_outer - (x_outer - x_stem) * s1 - (x_stem - x_tip) * s2
        wiggle = float(rng.uniform(-0.04, 0.04)) * width * strength * np.sin(np.pi * t)
        xs = xs + flip * wiggle
        return np.column_stack([xs, ys])

    upper = half_curve(y_top, y_mid, 1.0)
    lower = half_curve(y_bottom, y_mid, -1.0)
    full = np.vstack([upper, lower[-2::-1]])
    return Shape([full], pen)


def cases_box(rows: list[list], ink, size: float, seed: int, natural: float, preview: bool = False) -> Box:
    """分段函数渲染：自适应高度手写左大括号 + 表达式与条件两列对齐。"""
    row_boxes: list[list[Box | None]] = []
    row_bounds: list[list[tuple[float, float, float, float] | None]] = []
    for r, row in enumerate(rows):
        boxes_r: list[Box | None] = []
        bounds_r: list[tuple[float, float, float, float] | None] = []
        for c, cell in enumerate(row):
            if cell == "":
                boxes_r.append(None)
                bounds_r.append(None)
            else:
                b = math_box(cell, ink, size, stable_seed(seed, "cases", r, c), natural, preview)
                boxes_r.append(b)
                bounds_r.append(_ink_bounds(b))
        row_boxes.append(boxes_r)
        row_bounds.append(bounds_r)

    col0_w = max(b[0].width for b in row_boxes if b[0] is not None)
    has_col1 = any(len(b) > 1 and b[1] is not None for b in row_boxes)
    col1_w = max((b[1].width for b in row_boxes if len(b) > 1 and b[1] is not None), default=0.0)
    col_gap = size * 0.95 if has_col1 else 0.0

    asc = []
    desc = []
    for boxes_r, bounds_r in zip(row_boxes, row_bounds):
        a = max(box.baseline - bnd[1] for box, bnd in zip(boxes_r, bounds_r) if box is not None and bnd is not None)
        d = max(bnd[3] - box.baseline for box, bnd in zip(boxes_r, bounds_r) if box is not None and bnd is not None)
        asc.append(max(a, size * 0.55))
        desc.append(max(d, size * 0.15))

    pad_y = size * 0.22
    baselines = [pad_y + asc[0]]
    for r in range(1, len(rows)):
        baselines.append(baselines[-1] + max(size * 1.42, desc[r - 1] + asc[r] + size * 0.38))
    total_h = baselines[-1] + desc[-1] + pad_y

    brace_pad_left = size * 0.12
    brace_w = max(size * 0.44, min(size * 0.72, total_h * 0.14))
    brace_gap = size * 0.34
    content_x = brace_pad_left + brace_w + brace_gap
    pen = max(0.40, rule_width(ink, size) * 1.05)

    shapes = [_hand_left_brace(brace_pad_left, brace_w, pad_y * 0.45, total_h - pad_y * 0.45, size, seed, natural, pen)]
    records = []
    for r, boxes_r in enumerate(row_boxes):
        b0 = boxes_r[0]
        if b0 is not None:
            placed0 = b0.shifted(content_x, baselines[r] - b0.baseline)
            shapes.extend(placed0.shapes)
            records.extend(placed0.records)
        if len(boxes_r) > 1 and boxes_r[1] is not None:
            b1 = boxes_r[1]
            placed1 = b1.shifted(content_x + col0_w + col_gap, baselines[r] - b1.baseline)
            shapes.extend(placed1.shapes)
            records.extend(placed1.records)

    total_w = content_x + col0_w + (col_gap + col1_w if has_col1 else 0.0) + size * 0.15
    baseline = total_h * 0.5 + size * 0.30
    return Box(total_w, total_h, baseline, shapes, records)


def aligned_box(rows: list[list], ink, size: float, seed: int, natural: float, preview: bool = False) -> Box:
    """多行对齐方程环境：偶数列右对齐，奇数列左对齐。"""
    max_cols = max(len(r) for r in rows)
    row_boxes: list[list[Box | None]] = []
    row_bounds: list[list[tuple[float, float, float, float] | None]] = []
    for r, row in enumerate(rows):
        boxes_r: list[Box | None] = []
        bounds_r: list[tuple[float, float, float, float] | None] = []
        for c in range(max_cols):
            cell = row[c] if c < len(row) else ""
            if cell == "":
                boxes_r.append(None)
                bounds_r.append(None)
            else:
                b = math_box(cell, ink, size, stable_seed(seed, "aligned", r, c), natural, preview)
                boxes_r.append(b)
                bounds_r.append(_ink_bounds(b))
        row_boxes.append(boxes_r)
        row_bounds.append(bounds_r)

    col_widths = [
        max((row_boxes[r][c].width for r in range(len(rows)) if row_boxes[r][c] is not None), default=0.0)
        for c in range(max_cols)
    ]

    asc = []
    desc = []
    for boxes_r, bounds_r in zip(row_boxes, row_bounds):
        a = max((box.baseline - bnd[1] for box, bnd in zip(boxes_r, bounds_r) if box is not None and bnd is not None), default=size * 0.65)
        d = max((bnd[3] - box.baseline for box, bnd in zip(boxes_r, bounds_r) if box is not None and bnd is not None), default=size * 0.18)
        asc.append(max(a, size * 0.55))
        desc.append(max(d, size * 0.15))

    pad_y = size * 0.18
    baselines = [pad_y + asc[0]]
    for r in range(1, len(rows)):
        baselines.append(baselines[-1] + max(size * 1.42, desc[r - 1] + asc[r] + size * 0.38))
    total_h = baselines[-1] + desc[-1] + pad_y

    col_x = [0.0] * max_cols
    cursor = 0.0
    for c in range(max_cols):
        col_x[c] = cursor
        cursor += col_widths[c]
        if c < max_cols - 1:
            # 偶数列(左手侧)紧接奇数列(等号侧)；奇数列后留较宽组间空隙
            cursor += size * (0.14 if c % 2 == 0 else 1.15)

    shapes = []
    records = []
    for r, boxes_r in enumerate(row_boxes):
        for c, b in enumerate(boxes_r):
            if b is None:
                continue
            # 单列默认左对齐；多列按偶数列右对齐、奇数列左对齐
            dx = col_x[c] + (col_widths[c] - b.width if (max_cols > 1 and c % 2 == 0) else 0.0)
            dy = baselines[r] - b.baseline
            placed = b.shifted(dx, dy)
            shapes.extend(placed.shapes)
            records.extend(placed.records)

    baseline = total_h * 0.5 + size * 0.30
    return Box(max(cursor, size * 0.4), total_h, baseline, shapes, records)


def lim_box(lower_node, body_node, ink, size: float, seed: int, natural: float, preview: bool = False) -> Box:
    """极限排版：lim 居中下方挂条件下标，并与后续表达式基线对齐。"""
    op_box = ink.run("lim", size, stable_seed(seed, "lim-op"), natural, preview=preview, math_mode=True)
    op_bounds = _ink_bounds(op_box)

    lo_box = None
    lo_bounds = None
    if lower_node is not None:
        lo_size = max(7.2, size * 0.56)
        lo_box = math_box(lower_node, ink, lo_size, stable_seed(seed, "lim-lower"), natural * 0.8, preview)
        for rec in lo_box.records:
            rec["role"] = "limit-lower"
        lo_bounds = _ink_bounds(lo_box)

    body_box = None
    if body_node is not None:
        body_box = math_box(body_node, ink, size, stable_seed(seed, "lim-body"), natural, preview)

    head_w = max(op_box.width, lo_box.width if lo_box is not None else 0.0)
    common_baseline = max(op_box.baseline, body_box.baseline if body_box is not None else 0.0)
    op_x = (head_w - op_box.width) * 0.5
    op_y = common_baseline - op_box.baseline

    parts = [op_box.shifted(op_x, op_y)]
    max_y = op_y + max(op_box.height, op_bounds[3])

    if lo_box is not None and lo_bounds is not None:
        lo_x = (head_w - lo_box.width) * 0.5
        lo_y = op_y + op_bounds[3] + max(1.2, size * 0.10) - lo_bounds[1]
        parts.append(lo_box.shifted(lo_x, lo_y))
        max_y = max(max_y, lo_y + max(lo_box.height, lo_bounds[3]))

    total_w = head_w
    if body_box is not None:
        body_x = head_w + size * 0.22
        body_y = common_baseline - body_box.baseline
        parts.append(body_box.shifted(body_x, body_y))
        total_w = body_x + body_box.width
        max_y = max(max_y, body_y + body_box.height)

    shapes, records = [], []
    for p in parts:
        shapes.extend(p.shapes)
        records.extend(p.records)
    return Box(total_w, max_y + 0.3, common_baseline, shapes, records)
