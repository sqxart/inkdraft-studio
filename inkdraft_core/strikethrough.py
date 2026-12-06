"""模板与自由作业共用的手写划改笔形。"""

import math
import random

import numpy as np

from .engine import Shape


_GESTURES = ("single_slash", "double_slash", "double_line", "cross_out", "scribble")
_WEIGHTS = (.24, .22, .20, .16, .18)
STRIKE_STYLES = frozenset((*_GESTURES, "mixed", "diagonal"))


def resolve_strike_style(style: str, rng: random.Random, prev_style: str | None = None) -> str:
    """选定本处手势，混合模式下减少相邻划改重复。"""
    if style not in STRIKE_STYLES:
        raise ValueError("未知的涂改笔画")
    if style == "mixed":
        style = rng.choices(_GESTURES, _WEIGHTS)[0]
        if style == prev_style:
            style = rng.choices(_GESTURES, _WEIGHTS)[0]
    return "single_slash" if style == "diagonal" else style


def build_strikethrough_shapes(x0: float, y0: float, x1: float, y1: float, size: float,
                               rng: random.Random, style: str, natural: float = 1.0) -> list[Shape]:
    """在错字墨迹边界附近生成独立的平滑笔画，坐标采用页面向下的纵轴。"""
    style = resolve_strike_style(style, rng)
    w, h = x1 - x0, y1 - y0
    cy = (y0 + y1) / 2

    def stroke(xs, ys):
        return Shape([np.column_stack((xs, ys))], size * rng.uniform(.036, .056))

    def sweep(slope, level):
        t = np.linspace(0., 1., rng.randint(7, 14))
        xs = np.linspace(x0 - size * rng.uniform(.01, .09), x1 + size * rng.uniform(.01, .09), len(t))
        tilt = slope + rng.uniform(-.09, .09) * natural
        wave = (rng.uniform(-.06, .06) * np.sin(math.pi * t)
                + rng.uniform(-.025, .025) * np.sin(2 * math.pi * t))
        ys = cy + h * (level + tilt * (t - .5) + natural * wave)
        return stroke(xs, ys)

    direction = rng.choice((-1., 1.))
    slope = direction * rng.uniform(.63, 1.02)
    if style == "single_slash":
        return [sweep(slope, rng.uniform(-.08, .08))]
    if style == "double_slash":
        return [sweep(slope, -.14), sweep(slope * rng.uniform(.78, 1.13), .14)]
    if style == "double_line":
        return [sweep(rng.uniform(-.12, .12), level + rng.uniform(-.04, .04)) for level in (-.14, .14)]
    if style == "cross_out":
        return [sweep(slope, rng.uniform(-.09, .09)), sweep(-slope * rng.uniform(.7, 1.2), .02)]
    # 每次折返各采一个中点，起止端略越出字面，中间转折逐步向下移动。
    folds = rng.randint(3, 5)
    t = np.linspace(0., folds, 2 * folds + 1)
    edges = [w * (-rng.uniform(0., .07) if i % 2 == 0 else rng.uniform(.93, 1.07))
             for i in range(folds + 1)]
    xs = x0 + np.interp(t, np.arange(folds + 1), edges)
    ys = y0 + h * (.16 + .68 * t / folds + rng.uniform(.05, .15) * np.cos(math.pi * t))
    ys[1::2] += h * natural * rng.uniform(-.04, .04)
    return [stroke(xs, ys)]
