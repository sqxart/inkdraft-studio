"""零重依赖手绘风格实验表格与坐标曲线图引擎。

仅基于仓库既有依赖（Pillow、NumPy、PyMuPDF 内置字形回退），提供：
1. 仿手绘坐标图（`render_hand_chart`）：支持 CSV / JSON / 简写键值输入、多组曲线、
   线性/二次拟合（含 R² 与拟合方程标注）、误差棒、毫米坐标纸/主网格底纹、
   微抖手绘坐标轴/箭头/刻度与手绘感数据点，输出 300 DPI 高清透明 RGBA PNG；
2. 手写风格实验数据记录表（`render_hand_table`）：输入表头与二维数据，生成带自然
   微抖边框、手写字体与轻微笔迹起伏的透明表格图层，适合大物实验与数值计算报告。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from numbers import Real
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

__all__ = [
    "HandChartResult",
    "INK_COLORS_RGB",
    "parse_hand_chart_spec",
    "parse_hand_table_spec",
    "compute_curve_fit",
    "render_hand_chart",
    "render_hand_table",
    "format_hand_chart_markdown",
    "format_hand_table_markdown",
]

INK_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "ink-black": (30, 33, 38),
    "ink-blue-black": (20, 34, 52),
    "ink-navy": (16, 36, 76),
}

_EXTRA_SERIES_COLORS: tuple[tuple[int, int, int], ...] = (
    (158, 38, 44),   # 批注深红
    (24, 96, 72),    # 墨绿钢笔
    (112, 66, 30),   # 深棕墨水
    (74, 52, 128),   # 深蓝紫
    (46, 98, 122),   # 靛青
)

_MARKER_CYCLE: tuple[str, ...] = ("circle", "cross", "triangle", "square", "plus", "dot")
_VALID_MARKERS = frozenset(_MARKER_CYCLE)
_VALID_FITS = frozenset({"none", "linear", "poly2"})
_VALID_GRIDS = frozenset({"millimeter", "major", "none"})
_VALID_TABLE_STYLES = frozenset({"grid", "three_line"})

MAX_SERIES = 12
MAX_POINTS_PER_SERIES = 2000
MAX_TABLE_ROWS = 200
MAX_TABLE_COLS = 24
MAX_CHART_PIXELS = 9_000_000
DEFAULT_CHART_DPI = 300
_SUPERSAMPLE = 2

_META_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$")
_ERR_HEADER_RE = re.compile(r"(?:err|error|sigma|std|±|σ|误差|不确定度|dy)", re.I)


@dataclass(frozen=True)
class HandChartResult:
    """手绘坐标图或实验记录表的渲染结果。"""

    image: Image.Image
    png_bytes: bytes
    width_px: int
    height_px: int
    width_pt: float
    height_pt: float
    dpi: int
    fits: list[dict[str, Any]]
    spec: dict[str, Any]


def _stable_rng(*parts: Any) -> np.random.Generator:
    digest = hashlib.sha256("|".join(map(str, parts)).encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def _require_finite_float(value: Any, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} 须为有限实数")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} 须为有限实数")
    return out


def _coerce_float_list(values: Any, label: str, *, allow_empty: bool = False) -> list[float]:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{label} 须为数值列表")
    if not allow_empty and not values:
        raise ValueError(f"{label} 不能为空")
    if len(values) > MAX_POINTS_PER_SERIES:
        raise ValueError(f"{label} 数据点数量不得超过 {MAX_POINTS_PER_SERIES}")
    return [_require_finite_float(v, label) for v in values]


def _parse_scalar_value(text: str) -> Any:
    raw = text.strip()
    if not raw:
        return ""
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    if (raw.startswith("[") and raw.endswith("]")) or (raw.startswith("{") and raw.endswith("}")):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        return raw[1:-1]
    try:
        if re.fullmatch(r"-?\d+", raw):
            return int(raw)
        val = float(raw)
        if math.isfinite(val):
            return val
    except ValueError:
        pass
    return raw


def _try_float(text: str) -> float | None:
    try:
        val = float(text.strip())
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _split_csv_lines(csv_text: str) -> list[list[str]]:
    lines = [line.strip() for line in csv_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if line.strip()]
    if not lines:
        return []
    # 自动检测制表符、分号或逗号分隔。
    sample = lines[0]
    delimiter = "\t" if "\t" in sample else (";" if ";" in sample and "," not in sample else ",")
    reader = csv.reader(lines, delimiter=delimiter)
    return [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]


def _parse_csv_series(csv_text: str, meta: dict[str, Any]) -> tuple[list[dict[str, Any]], str, str]:
    rows = _split_csv_lines(csv_text)
    if not rows:
        raise ValueError("手绘图表 CSV 数据不能为空")
    first_nums = [_try_float(c) for c in rows[0]]
    has_header = any(v is None for v in first_nums)
    headers: list[str] = []
    data_rows = rows
    if has_header:
        headers = rows[0]
        data_rows = rows[1:]
    if not data_rows:
        raise ValueError("手绘图表缺少有效数值数据行")
    ncols = max(len(r) for r in data_rows)
    if ncols < 2:
        raise ValueError("手绘图表 CSV 至少需要两列（x 与 y）")
    if ncols - 1 > MAX_SERIES:
        raise ValueError(f"手绘图表曲线组数不得超过 {MAX_SERIES}")
    if len(data_rows) > MAX_POINTS_PER_SERIES:
        raise ValueError(f"手绘图表每组数据点不得超过 {MAX_POINTS_PER_SERIES}")

    parsed: list[list[float | None]] = []
    for r_idx, row in enumerate(data_rows, 1):
        vals: list[float | None] = []
        for c_idx in range(ncols):
            cell = row[c_idx] if c_idx < len(row) else ""
            if not cell:
                vals.append(None)
            else:
                num = _try_float(cell)
                if num is None:
                    raise ValueError(f"手绘图表第 {r_idx} 行第 {c_idx + 1} 列「{cell}」不是有效数字")
                vals.append(num)
        if vals[0] is None:
            raise ValueError(f"手绘图表第 {r_idx} 行缺少 X 坐标")
        parsed.append(vals)

    x_label = str(meta.get("x_label") or (headers[0] if headers else "x"))
    y_label = str(meta.get("y_label") or (headers[1] if len(headers) > 1 else "y"))

    # 3 列且第 3 列表头指示误差，或显式未命名且作为单组误差棒处理。
    treat_third_as_err = (
        ncols == 3
        and (
            (len(headers) >= 3 and bool(_ERR_HEADER_RE.search(headers[2])))
            or (not headers and meta.get("third_col_error_bars", True))
        )
    )
    series_list: list[dict[str, Any]] = []
    if treat_third_as_err:
        xs, ys, errs = [], [], []
        for row in parsed:
            if row[1] is None:
                continue
            xs.append(float(row[0]))
            ys.append(float(row[1]))
            errs.append(abs(float(row[2])) if row[2] is not None else 0.0)
        series_list.append({
            "name": headers[1] if len(headers) > 1 else "",
            "x": xs,
            "y": ys,
            "error_bars": errs if any(e > 0 for e in errs) else None,
        })
    else:
        for col in range(1, ncols):
            xs, ys = [], []
            for row in parsed:
                if row[col] is None:
                    continue
                xs.append(float(row[0]))
                ys.append(float(row[col]))
            if xs:
                name = headers[col] if col < len(headers) else f"系列 {col}"
                series_list.append({"name": name, "x": xs, "y": ys, "error_bars": None})
    if not series_list:
        raise ValueError("手绘图表未解析出任何有效数据系列")
    return series_list, x_label, y_label


def _parse_kv_and_body(text: str) -> tuple[dict[str, Any], str]:
    """解析可选的简写键值头（与 `---` 分隔或直接接 CSV 数据行）。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    meta: dict[str, Any] = {}
    body_start = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            body_start = idx + 1
            continue
        if stripped == "---":
            body_start = idx + 1
            break
        match = _META_KEY_RE.match(stripped)
        # 含逗号/制表符且冒号前像普通文本时，直接视为数据正文。
        if match and "," not in match.group(1) and "\t" not in match.group(1):
            key = match.group(1).strip().lower()
            meta[key] = _parse_scalar_value(match.group(2))
            body_start = idx + 1
        else:
            body_start = idx
            break
    body = "\n".join(lines[body_start:]).strip()
    return meta, body


def _normalize_color_rgb(color: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if color is None or color == "":
        return fallback
    if isinstance(color, str):
        key = color.strip().lower()
        if key in INK_COLORS_RGB:
            return INK_COLORS_RGB[key]
        m = re.fullmatch(r"#([0-9a-f]{6})", key)
        if m:
            hx = m.group(1)
            return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        raise ValueError(f"不支持的图表颜色：{color}")
    if isinstance(color, (list, tuple)) and len(color) == 3:
        rgb = tuple(int(round(_require_finite_float(c, "RGB"))) for c in color)
        if all(0 <= c <= 255 for c in rgb):
            return rgb  # type: ignore[return-value]
    raise ValueError(f"无效的图表颜色：{color}")


def parse_hand_chart_spec(raw: str | dict[str, Any]) -> dict[str, Any]:
    """将 JSON / 键值+CSV / 纯 CSV 规范化为标准手绘坐标图配置字典。"""
    data: dict[str, Any]
    csv_body = ""
    if isinstance(raw, dict):
        data = dict(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("手绘图表配置不能为空")
        if text.startswith("{"):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"手绘图表 JSON 格式错误：{exc.msg}") from exc
            if not isinstance(loaded, dict):
                raise ValueError("手绘图表 JSON 根节点须为对象")
            data = loaded
        else:
            meta, body = _parse_kv_and_body(text)
            data = meta
            csv_body = body
    else:
        raise ValueError("手绘图表配置须为字典或文本字符串")

    ink_color_name = str(data.get("ink_color") or "ink-black").strip()
    if ink_color_name not in INK_COLORS_RGB and not re.fullmatch(r"#[0-9a-fA-F]{6}", ink_color_name):
        raise ValueError(f"不支持的墨水颜色：{ink_color_name}")
    default_rgb = _normalize_color_rgb(ink_color_name, INK_COLORS_RGB["ink-black"])

    global_fit = str(data.get("fit") or "none").strip().lower()
    if global_fit not in _VALID_FITS:
        raise ValueError(f"拟合类型 fit 须为 none、linear 或 poly2，收到：{global_fit}")

    grid = str(data.get("grid") or "millimeter").strip().lower()
    if grid not in _VALID_GRIDS:
        raise ValueError(f"网格类型 grid 须为 millimeter、major 或 none，收到：{grid}")

    seed_raw = data.get("seed", 20261202)
    if isinstance(seed_raw, (bool, np.bool_)) or not isinstance(seed_raw, int):
        raise ValueError("seed 须为整数")
    dpi_raw = data.get("dpi", DEFAULT_CHART_DPI)
    if isinstance(dpi_raw, (bool, np.bool_)) or not isinstance(dpi_raw, int) or not 72 <= dpi_raw <= 300:
        raise ValueError("dpi 须为 72 到 300 之间的整数")

    width_pt = _require_finite_float(data.get("width_pt", 420.0), "width_pt")
    if not 160.0 <= width_pt <= 560.0:
        raise ValueError("width_pt 须在 160 到 560 pt 之间")
    aspect = _require_finite_float(data.get("aspect", 0.66), "aspect")
    if not 0.35 <= aspect <= 1.4:
        raise ValueError("aspect 须在 0.35 到 1.4 之间")
    height_pt = _require_finite_float(data.get("height_pt", round(width_pt * aspect, 2)), "height_pt")
    if not 120.0 <= height_pt <= 560.0:
        raise ValueError("height_pt 须在 120 到 560 pt 之间")

    title = str(data.get("title") or "").strip()
    x_label = str(data.get("x_label") or "").strip()
    y_label = str(data.get("y_label") or "").strip()

    raw_series = data.get("series")
    if raw_series is None and ("x" in data and "y" in data):
        raw_series = [{
            "name": str(data.get("name") or ""),
            "x": data["x"],
            "y": data["y"],
            "error_bars": data.get("error_bars"),
            "marker": data.get("marker"),
            "fit": global_fit,
            "connect": data.get("connect"),
            "color": data.get("color"),
        }]
    elif raw_series is None:
        csv_source = str(data.get("csv") or csv_body or "").strip()
        if not csv_source:
            raise ValueError("手绘图表须提供 x/y、series 或 CSV 数据")
        raw_series, inferred_x, inferred_y = _parse_csv_series(csv_source, data)
        if not x_label:
            x_label = inferred_x
        if not y_label:
            y_label = inferred_y

    if not isinstance(raw_series, list) or not raw_series:
        raise ValueError("series 须为非空列表")
    if len(raw_series) > MAX_SERIES:
        raise ValueError(f"手绘图表最多支持 {MAX_SERIES} 组曲线")

    normalized_series: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_series):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx + 1} 组曲线配置须为对象")
        xs = _coerce_float_list(item.get("x"), f"series[{idx}].x")
        ys = _coerce_float_list(item.get("y"), f"series[{idx}].y")
        if len(xs) != len(ys):
            raise ValueError(f"第 {idx + 1} 组曲线的 x 与 y 长度不一致（{len(xs)} != {len(ys)}）")
        eb_raw = item.get("error_bars", data.get("error_bars") if len(raw_series) == 1 else None)
        error_bars: list[float] | None = None
        if eb_raw is not None:
            if isinstance(eb_raw, Real) and not isinstance(eb_raw, (bool, np.bool_)):
                val = abs(_require_finite_float(eb_raw, "error_bars"))
                error_bars = [val] * len(ys) if val > 0 else None
            else:
                eb_list = _coerce_float_list(eb_raw, f"series[{idx}].error_bars")
                if len(eb_list) != len(ys):
                    raise ValueError(f"第 {idx + 1} 组曲线的 error_bars 长度须与 y 一致")
                error_bars = [abs(v) for v in eb_list]
        fit_mode = str(item.get("fit") or global_fit).strip().lower()
        if fit_mode not in _VALID_FITS:
            raise ValueError(f"第 {idx + 1} 组曲线的 fit 无效：{fit_mode}")
        marker = str(item.get("marker") or data.get("marker") or _MARKER_CYCLE[idx % len(_MARKER_CYCLE)]).strip().lower()
        if marker not in _VALID_MARKERS:
            raise ValueError(f"不支持的数据点样式 marker：{marker}")
        connect_val = item.get("connect", data.get("connect"))
        if connect_val is None:
            connect = fit_mode == "none" and len(xs) >= 2
        else:
            connect = bool(connect_val)
        fallback_rgb = default_rgb if idx == 0 else _EXTRA_SERIES_COLORS[(idx - 1) % len(_EXTRA_SERIES_COLORS)]
        color_rgb = _normalize_color_rgb(item.get("color"), fallback_rgb)
        normalized_series.append({
            "name": str(item.get("name") or (f"实验组 {idx + 1}" if len(raw_series) > 1 else "")).strip(),
            "x": xs,
            "y": ys,
            "error_bars": error_bars,
            "marker": marker,
            "fit": fit_mode,
            "connect": connect,
            "color_rgb": color_rgb,
        })

    x_min = _require_finite_float(data["x_min"], "x_min") if data.get("x_min") is not None else None
    x_max = _require_finite_float(data["x_max"], "x_max") if data.get("x_max") is not None else None
    y_min = _require_finite_float(data["y_min"], "y_min") if data.get("y_min") is not None else None
    y_max = _require_finite_float(data["y_max"], "y_max") if data.get("y_max") is not None else None
    if x_min is not None and x_max is not None and x_min >= x_max:
        raise ValueError("x_min 须小于 x_max")
    if y_min is not None and y_max is not None and y_min >= y_max:
        raise ValueError("y_min 须小于 y_max")

    show_legend = data.get("show_legend")
    if show_legend is None:
        show_legend = len(normalized_series) > 1 and any(s["name"] for s in normalized_series)

    return {
        "title": title,
        "x_label": x_label or "x",
        "y_label": y_label or "y",
        "series": normalized_series,
        "fit": global_fit,
        "grid": grid,
        "ink_color": ink_color_name,
        "ink_rgb": default_rgb,
        "seed": seed_raw,
        "dpi": dpi_raw,
        "width_pt": width_pt,
        "height_pt": height_pt,
        "show_equation": bool(data.get("show_equation", True)),
        "show_legend": bool(show_legend),
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
    }


def _split_pipe_table_lines(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|"):
            line = line[:-1]
        cells = [c.strip() for c in line.split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def parse_hand_table_spec(raw: str | dict[str, Any]) -> dict[str, Any]:
    """将 JSON / 键值+CSV / 管道表规范化为标准手写实验记录表配置。"""
    data: dict[str, Any]
    body_text = ""
    if isinstance(raw, dict):
        data = dict(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("手绘实验表配置不能为空")
        if text.startswith("{"):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"手绘实验表 JSON 格式错误：{exc.msg}") from exc
            if not isinstance(loaded, dict):
                raise ValueError("手绘实验表 JSON 根节点须为对象")
            data = loaded
        else:
            meta, body = _parse_kv_and_body(text)
            data = meta
            body_text = body
    else:
        raise ValueError("手绘实验表配置须为字典或文本字符串")

    ink_color_name = str(data.get("ink_color") or "ink-black").strip()
    if ink_color_name not in INK_COLORS_RGB and not re.fullmatch(r"#[0-9a-fA-F]{6}", ink_color_name):
        raise ValueError(f"不支持的墨水颜色：{ink_color_name}")
    ink_rgb = _normalize_color_rgb(ink_color_name, INK_COLORS_RGB["ink-black"])

    style = str(data.get("style") or "grid").strip().lower()
    if style not in _VALID_TABLE_STYLES:
        raise ValueError(f"表格样式 style 须为 grid 或 three_line，收到：{style}")

    seed_raw = data.get("seed", 20261202)
    if isinstance(seed_raw, (bool, np.bool_)) or not isinstance(seed_raw, int):
        raise ValueError("seed 须为整数")
    dpi_raw = data.get("dpi", DEFAULT_CHART_DPI)
    if isinstance(dpi_raw, (bool, np.bool_)) or not isinstance(dpi_raw, int) or not 72 <= dpi_raw <= 300:
        raise ValueError("dpi 须为 72 到 300 之间的整数")

    width_pt = _require_finite_float(data.get("width_pt", 450.0), "width_pt")
    if not 160.0 <= width_pt <= 560.0:
        raise ValueError("width_pt 须在 160 到 560 pt 之间")
    font_size_pt = _require_finite_float(data.get("font_size_pt", 11.5), "font_size_pt")
    if not 7.5 <= font_size_pt <= 22.0:
        raise ValueError("font_size_pt 须在 7.5 到 22 pt 之间")

    headers = data.get("headers")
    rows = data.get("rows")
    if headers is None and rows is None:
        source = str(data.get("csv") or body_text or "").strip()
        if not source:
            raise ValueError("手绘实验表缺少 headers/rows 或表格数据")
        parsed_rows = _split_pipe_table_lines(source) if "|" in source.splitlines()[0] else _split_csv_lines(source)
        if not parsed_rows:
            raise ValueError("手绘实验表数据为空")
        headers = parsed_rows[0]
        rows = parsed_rows[1:]

    if headers is None:
        headers = []
    if rows is None:
        rows = []
    if not isinstance(headers, list) or not isinstance(rows, list):
        raise ValueError("headers 和 rows 须为列表")
    if not headers and not rows:
        raise ValueError("手绘实验表不能为空")

    str_headers = [str(c).strip() for c in headers]
    str_rows = [[str(c).strip() for c in (r if isinstance(r, (list, tuple)) else [r])] for r in rows]
    ncols = max([len(str_headers), *(len(r) for r in str_rows), 0])
    if ncols < 1 or ncols > MAX_TABLE_COLS:
        raise ValueError(f"手绘实验表列数须在 1 到 {MAX_TABLE_COLS} 之间")
    if len(str_rows) > MAX_TABLE_ROWS:
        raise ValueError(f"手绘实验表数据行不得超过 {MAX_TABLE_ROWS} 行")

    if str_headers:
        str_headers = str_headers + [""] * (ncols - len(str_headers))
    str_rows = [r + [""] * (ncols - len(r)) for r in str_rows]

    raw_aligns = data.get("alignments") or []
    alignments: list[str] = []
    for col in range(ncols):
        val = str(raw_aligns[col]).strip().lower() if col < len(raw_aligns) else "center"
        alignments.append(val if val in ("left", "center", "right") else "center")

    return {
        "title": str(data.get("title") or "").strip(),
        "headers": str_headers,
        "rows": str_rows,
        "alignments": alignments,
        "style": style,
        "ink_color": ink_color_name,
        "ink_rgb": ink_rgb,
        "seed": seed_raw,
        "dpi": dpi_raw,
        "width_pt": width_pt,
        "font_size_pt": font_size_pt,
    }


def compute_curve_fit(x: np.ndarray, y: np.ndarray, mode: str) -> dict[str, Any] | None:
    """执行最小二乘线性或二次多项式拟合，返回系数、R² 与可读方程。"""
    if mode == "none":
        return None
    degree = 1 if mode == "linear" else 2
    if len(x) < degree + 1 or len(np.unique(x)) < degree + 1:
        return None
    coeffs = np.polyfit(x, y, degree)
    y_pred = np.polyval(coeffs, x)
    ss_res = float(np.sum((y - y_pred) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-15 else 1.0
    r2 = float(max(0.0, min(1.0, r2)))

    def fmt_coef(val: float) -> str:
        if abs(val) >= 1000 or (0 < abs(val) < 1e-3):
            return f"{val:.3e}"
        return f"{val:.4g}"

    if degree == 1:
        k, b = float(coeffs[0]), float(coeffs[1])
        sign_b = "+" if b >= 0 else "-"
        eq = f"y = {fmt_coef(k)}x {sign_b} {fmt_coef(abs(b))}  (R² = {r2:.4f})"
    else:
        a, b, c = float(coeffs[0]), float(coeffs[1]), float(coeffs[2])
        sb = "+" if b >= 0 else "-"
        sc = "+" if c >= 0 else "-"
        eq = f"y = {fmt_coef(a)}x² {sb} {fmt_coef(abs(b))}x {sc} {fmt_coef(abs(c))}  (R² = {r2:.4f})"

    return {
        "mode": mode,
        "coeffs": [float(v) for v in coeffs],
        "r2": r2,
        "equation": eq,
    }


@lru_cache(maxsize=4)
def _cjk_font_bytes() -> bytes:
    return bytes(pymupdf.Font("cjk").buffer)


@lru_cache(maxsize=16)
def _sanitized_font_bytes(path_str: str) -> bytes:
    """当开源手写 TTF 含不规范 TrueType hinting 字节码时，在内存中剥离 hinting 表保留完整字形轮廓。"""
    from fontTools.ttLib import TTFont

    with TTFont(path_str) as tt:
        for table in ("fpgm", "prep", "cvt "):
            if table in tt:
                del tt[table]
        buf = io.BytesIO()
        tt.save(buf)
        return buf.getvalue()


@lru_cache(maxsize=64)
def _load_truetype_from_path(path_str: str, size_px: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path_str, size_px)
    try:
        font.getlength("0")
        return font
    except OSError:
        cleaned = _sanitized_font_bytes(path_str)
        repaired = ImageFont.truetype(io.BytesIO(cleaned), size_px)
        repaired.getlength("0")
        return repaired


@lru_cache(maxsize=32)
def _load_cjk_fallback_font(size_px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(io.BytesIO(_cjk_font_bytes()), size_px)


@lru_cache(maxsize=32)
def _font_cmap_codepoints(path_str: str) -> frozenset[int]:
    from fontTools.ttLib import TTFont

    with TTFont(path_str, lazy=True) as tt:
        cmap = tt.getBestCmap() or {}
        return frozenset(cmap.keys())


class _HybridHandFont:
    """优先使用当前作业手写字体，缺失字符或渲染异常时自动无缝回退到内置 CJK 字体。"""

    def __init__(self, size_px: int, primary_path: Path | str | None = None, secondary_path: Path | str | None = None):
        self.size_px = max(8, int(round(size_px)))
        self.layers: list[tuple[ImageFont.FreeTypeFont, frozenset[int] | None]] = []
        for candidate in (primary_path, secondary_path):
            if candidate is None:
                continue
            path = Path(candidate)
            if path.is_file():
                try:
                    resolved = str(path.resolve())
                    font = _load_truetype_from_path(resolved, self.size_px)
                    cmap = _font_cmap_codepoints(resolved)
                    self.layers.append((font, cmap))
                except Exception:
                    continue
        self.fallback = _load_cjk_fallback_font(self.size_px)

    def _font_for(self, ch: str) -> ImageFont.FreeTypeFont:
        cp = ord(ch)
        for font, cmap in self.layers:
            if cmap is None or cp in cmap:
                return font
        return self.fallback

    def measure(self, text: str) -> tuple[int, int]:
        if not text:
            return 0, self.size_px
        width = 0.0
        max_h = self.size_px
        for ch in text:
            font = self._font_for(ch)
            try:
                adv = font.getlength(ch)
                bbox = font.getbbox(ch)
            except OSError:
                font = self.fallback
                adv = font.getlength(ch)
                bbox = font.getbbox(ch)
            width += adv
            if bbox:
                max_h = max(max_h, bbox[3] - min(0, bbox[1]))
        return max(1, int(math.ceil(width + 4))), max(self.size_px, int(math.ceil(max_h + 4)))

    def render_image(
        self,
        text: str,
        color_rgba: tuple[int, int, int, int],
        rng: np.random.Generator,
        *,
        jitter_px: float = 0.7,
        rotate_deg: float = 0.0,
    ) -> Image.Image:
        w, h = self.measure(text)
        pad = max(6, int(math.ceil(self.size_px * 0.25)))
        canvas_img = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas_img)
        cursor_x = float(pad)
        base_y = float(pad)
        for ch in text:
            font = self._font_for(ch)
            dy = float(rng.uniform(-jitter_px, jitter_px)) if jitter_px > 0 and not ch.isspace() else 0.0
            try:
                draw.text((cursor_x, base_y + dy), ch, font=font, fill=color_rgba)
                cursor_x += font.getlength(ch)
            except OSError:
                draw.text((cursor_x, base_y + dy), ch, font=self.fallback, fill=color_rgba)
                cursor_x += self.fallback.getlength(ch)
        if abs(rotate_deg) > 0.05:
            canvas_img = canvas_img.rotate(rotate_deg, resample=Image.Resampling.BICUBIC, expand=True)
        bbox = canvas_img.getbbox()
        if bbox is None:
            return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        return canvas_img.crop(bbox)


def _paste_rgba_centered(
    target: Image.Image,
    stamp: Image.Image,
    cx: float,
    cy: float,
    *,
    align_x: str = "center",
    align_y: str = "center",
) -> None:
    if align_x == "left":
        x = int(round(cx))
    elif align_x == "right":
        x = int(round(cx - stamp.width))
    else:
        x = int(round(cx - stamp.width * 0.5))

    if align_y == "top":
        y = int(round(cy))
    elif align_y == "bottom":
        y = int(round(cy - stamp.height))
    else:
        y = int(round(cy - stamp.height * 0.5))

    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(target.width, x + stamp.width)
    y1 = min(target.height, y + stamp.height)
    if x0 >= x1 or y0 >= y1:
        return
    crop = stamp.crop((x0 - x, y0 - y, x1 - x, y1 - y))
    target.alpha_composite(crop, dest=(x0, y0))


def _sketch_segment_points(
    p0: tuple[float, float],
    p1: tuple[float, float],
    rng: np.random.Generator,
    *,
    step_px: float = 18.0,
    jitter_px: float = 1.1,
    bow_px: float = 1.2,
    overshoot_px: float = 0.0,
) -> list[tuple[float, float]]:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-3:
        return [p0, p1]
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    start_x, start_y = p0[0] - ux * overshoot_px, p0[1] - uy * overshoot_px
    end_x, end_y = p1[0] + ux * overshoot_px, p1[1] + uy * overshoot_px
    total_len = length + 2.0 * overshoot_px
    n_steps = max(2, int(math.ceil(total_len / max(6.0, step_px))))
    t = np.linspace(0.0, 1.0, n_steps + 1)
    # 低频自然弧度 + 经过三点平滑的手腕微抖。
    bow = float(rng.uniform(-1.0, 1.0)) * bow_px * min(1.0, total_len / 120.0)
    raw_noise = rng.normal(0.0, jitter_px, size=len(t))
    raw_noise[0] = 0.0
    raw_noise[-1] = 0.0
    if len(raw_noise) >= 3:
        smooth = np.convolve(np.pad(raw_noise, 1, mode="edge"), np.array([0.25, 0.5, 0.25]), mode="valid")
    else:
        smooth = raw_noise
    offset = bow * np.sin(np.pi * t) + smooth * np.sin(np.pi * t) ** 0.5
    xs = start_x + (end_x - start_x) * t + nx * offset
    ys = start_y + (end_y - start_y) * t + ny * offset
    return [(float(x), float(y)) for x, y in zip(xs, ys)]


def _draw_sketch_line(
    draw: ImageDraw.ImageDraw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    color_rgba: tuple[int, int, int, int],
    width_px: int,
    rng: np.random.Generator,
    *,
    jitter_px: float = 1.1,
    bow_px: float = 1.2,
    overshoot_px: float = 0.0,
    dashed: bool = False,
    dash_px: float = 18.0,
) -> None:
    pts = _sketch_segment_points(p0, p1, rng, jitter_px=jitter_px, bow_px=bow_px, overshoot_px=overshoot_px)
    if not dashed:
        draw.line(pts, fill=color_rgba, width=max(1, width_px), joint="curve")
        return
    # 沿微抖点列按弧长切分虚线段。
    accum = 0.0
    on = True
    seg: list[tuple[float, float]] = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        dist = math.hypot(b[0] - a[0], b[1] - a[1])
        accum += dist
        if on:
            seg.append(b)
        if accum >= (dash_px if on else dash_px * 0.65):
            if on and len(seg) >= 2:
                draw.line(seg, fill=color_rgba, width=max(1, width_px), joint="curve")
            accum = 0.0
            on = not on
            seg = [b] if on else []
    if on and len(seg) >= 2:
        draw.line(seg, fill=color_rgba, width=max(1, width_px), joint="curve")


def _draw_hand_arrow(
    draw: ImageDraw.ImageDraw,
    tip: tuple[float, float],
    direction: tuple[float, float],
    length_px: float,
    color_rgba: tuple[int, int, int, int],
    width_px: int,
    rng: np.random.Generator,
) -> None:
    ux, uy = direction
    norm = math.hypot(ux, uy)
    if norm < 1e-6:
        return
    ux, uy = ux / norm, uy / norm
    base_angle = math.atan2(-uy, -ux)
    for sign in (-1.0, 1.0):
        spread = math.radians(24.0 + float(rng.uniform(-3.0, 3.0)))
        wing_len = length_px * float(rng.uniform(0.92, 1.08))
        ang = base_angle + sign * spread
        wing = (tip[0] + math.cos(ang) * wing_len, tip[1] + math.sin(ang) * wing_len)
        _draw_sketch_line(draw, tip, wing, color_rgba, width_px, rng, jitter_px=0.5, bow_px=0.6)


def _draw_hand_marker(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    kind: str,
    radius_px: float,
    color_rgba: tuple[int, int, int, int],
    width_px: int,
    rng: np.random.Generator,
) -> None:
    r = max(4.0, radius_px)
    if kind == "dot":
        rx = r * 0.55 * float(rng.uniform(0.92, 1.08))
        ry = r * 0.55 * float(rng.uniform(0.92, 1.08))
        draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=color_rgba)
        return
    if kind == "circle":
        # 略带偏心与微过冲起收笔的手绘圆圈。
        start = float(rng.uniform(0.0, 2.0 * math.pi))
        theta = np.linspace(start, start + 2.0 * math.pi + float(rng.uniform(0.15, 0.45)), 24)
        rx = r * float(rng.uniform(0.92, 1.08))
        ry = r * float(rng.uniform(0.90, 1.10))
        p1, p2 = float(rng.uniform(0, 6.28)), float(rng.uniform(0, 6.28))
        rad = 1.0 + 0.06 * np.sin(2 * theta + p1) + 0.04 * np.cos(3 * theta + p2)
        pts = [(float(cx + rx * math.cos(t) * s), float(cy + ry * math.sin(t) * s)) for t, s in zip(theta, rad)]
        draw.line(pts, fill=color_rgba, width=max(1, width_px), joint="curve")
        return
    if kind == "cross":
        d = r * 0.85
        _draw_sketch_line(draw, (cx - d, cy - d), (cx + d, cy + d), color_rgba, width_px, rng, jitter_px=0.5, bow_px=0.6)
        _draw_sketch_line(draw, (cx - d, cy + d), (cx + d, cy - d), color_rgba, width_px, rng, jitter_px=0.5, bow_px=0.6)
        return
    if kind == "plus":
        d = r * 0.95
        _draw_sketch_line(draw, (cx - d, cy), (cx + d, cy), color_rgba, width_px, rng, jitter_px=0.5, bow_px=0.5)
        _draw_sketch_line(draw, (cx, cy - d), (cx, cy + d), color_rgba, width_px, rng, jitter_px=0.5, bow_px=0.5)
        return
    if kind == "triangle":
        pts = [
            (cx, cy - r * 1.08),
            (cx + r * 0.96, cy + r * 0.78),
            (cx - r * 0.96, cy + r * 0.78),
        ]
        for a, b in zip(pts, (*pts[1:], pts[0])):
            _draw_sketch_line(draw, a, b, color_rgba, width_px, rng, jitter_px=0.45, bow_px=0.5)
        return
    # square
    d = r * 0.82
    corners = [(cx - d, cy - d), (cx + d, cy - d), (cx + d, cy + d), (cx - d, cy + d)]
    for a, b in zip(corners, (*corners[1:], corners[0])):
        _draw_sketch_line(draw, a, b, color_rgba, width_px, rng, jitter_px=0.45, bow_px=0.5)


def _nice_axis_ticks(vmin: float, vmax: float, target_ticks: int = 6) -> tuple[float, float, list[float]]:
    if not math.isfinite(vmin) or not math.isfinite(vmax):
        return 0.0, 1.0, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    if abs(vmax - vmin) < 1e-12:
        delta = max(1.0, abs(vmin) * 0.2)
        vmin, vmax = vmin - delta, vmax + delta
    span = vmax - vmin
    raw_step = span / max(2, target_ticks - 1)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.2:
        step = 1.0 * mag
    elif norm <= 2.2:
        step = 2.0 * mag
    elif norm <= 3.0:
        step = 2.5 * mag
    elif norm <= 6.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    lo = math.floor(vmin / step) * step
    hi = math.ceil(vmax / step) * step
    count = int(round((hi - lo) / step))
    ticks = [round(lo + i * step, 10) for i in range(count + 1)]
    return lo, hi, ticks


def _format_tick(val: float) -> str:
    if abs(val) < 1e-10:
        return "0"
    if abs(val) >= 1e5 or (0 < abs(val) < 1e-3):
        return f"{val:.2e}"
    return f"{val:.6g}"


def _encode_png(img: Image.Image, dpi: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(dpi, dpi), optimize=False)
    return buf.getvalue()


def render_hand_chart(
    raw_spec: str | dict[str, Any],
    *,
    dpi: int | None = None,
    ink_color: str | None = None,
    seed: int | None = None,
    font_path: Path | str | None = None,
    math_font_path: Path | str | None = None,
) -> HandChartResult:
    """渲染仿手绘实验坐标曲线图为高清透明 RGBA PNG。"""
    spec = parse_hand_chart_spec(raw_spec)
    if dpi is not None:
        if isinstance(dpi, (bool, np.bool_)) or not isinstance(dpi, int) or not 72 <= dpi <= 300:
            raise ValueError("dpi 须为 72 到 300 之间的整数")
        spec["dpi"] = dpi
    if ink_color is not None:
        spec["ink_color"] = ink_color
        spec["ink_rgb"] = _normalize_color_rgb(ink_color, INK_COLORS_RGB["ink-black"])
        if spec["series"]:
            spec["series"][0]["color_rgb"] = spec["ink_rgb"]
    if seed is not None:
        spec["seed"] = int(seed)

    eff_dpi = spec["dpi"]
    width_pt = spec["width_pt"]
    height_pt = spec["height_pt"]
    out_w = max(240, int(round(width_pt * eff_dpi / 72.0)))
    out_h = max(180, int(round(height_pt * eff_dpi / 72.0)))
    if out_w * out_h > MAX_CHART_PIXELS:
        scale = math.sqrt(MAX_CHART_PIXELS / (out_w * out_h))
        out_w = max(120, int(out_w * scale))
        out_h = max(90, int(out_h * scale))

    ss = _SUPERSAMPLE
    w, h = out_w * ss, out_h * ss
    unit = min(w, h) / 1000.0
    rng = _stable_rng("hand-chart", spec["seed"], spec["title"], spec["x_label"], spec["y_label"])

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 计算数据范围（含误差棒）。
    all_x = [v for s in spec["series"] for v in s["x"]]
    all_y_lo = []
    all_y_hi = []
    for s in spec["series"]:
        ebs = s["error_bars"] or [0.0] * len(s["y"])
        for yv, eb in zip(s["y"], ebs):
            all_y_lo.append(yv - eb)
            all_y_hi.append(yv + eb)

    raw_x0 = spec["x_min"] if spec["x_min"] is not None else min(all_x)
    raw_x1 = spec["x_max"] if spec["x_max"] is not None else max(all_x)
    raw_y0 = spec["y_min"] if spec["y_min"] is not None else min(all_y_lo)
    raw_y1 = spec["y_max"] if spec["y_max"] is not None else max(all_y_hi)
    span_x = max(1e-9, raw_x1 - raw_x0)
    span_y = max(1e-9, raw_y1 - raw_y0)
    pad_x = 0.06 * span_x if spec["x_min"] is None and spec["x_max"] is None else 0.0
    pad_y = 0.10 * span_y if spec["y_min"] is None and spec["y_max"] is None else 0.0

    x0, x1, x_ticks = _nice_axis_ticks(raw_x0 - pad_x, raw_x1 + pad_x, target_ticks=6)
    y0, y1, y_ticks = _nice_axis_ticks(raw_y0 - pad_y, raw_y1 + pad_y, target_ticks=6)

    # 坐标区留白，给标题、Y 轴刻度与标签、X 轴刻度与标签留足清爽空间。
    left_m = int(round(135 * unit))
    right_m = int(round(56 * unit))
    top_m = int(round((105 if spec["title"] else 54) * unit))
    bottom_m = int(round(118 * unit))
    plot_l, plot_r = left_m, w - right_m
    plot_t, plot_b = top_m, h - bottom_m
    plot_w = max(40, plot_r - plot_l)
    plot_h = max(40, plot_b - plot_t)

    def to_px(xv: float, yv: float) -> tuple[float, float]:
        px = plot_l + (xv - x0) / max(1e-12, x1 - x0) * plot_w
        py = plot_b - (yv - y0) / max(1e-12, y1 - y0) * plot_h
        return px, py

    ink_rgb = spec["ink_rgb"]
    ink_full = (*ink_rgb, 240)

    # 1. 格纸底纹（毫米坐标纸 / 主网格）
    grid_mode = spec["grid"]
    if grid_mode != "none":
        major_col = (110, 152, 138, 105) if grid_mode == "millimeter" else (140, 158, 175, 92)
        minor_col = (132, 176, 160, 56)
        major_w = max(1, int(round(1.6 * unit)))
        minor_w = max(1, int(round(1.0 * unit)))
        if grid_mode == "millimeter":
            # 在相邻主刻度之间细分为 5 等分工程毫米格线。
            for a, b in zip(x_ticks, x_ticks[1:]):
                for sub in range(1, 5):
                    xv = a + (b - a) * (sub / 5.0)
                    px, _ = to_px(xv, y0)
                    draw.line([(px, plot_t), (px, plot_b)], fill=minor_col, width=minor_w)
            for a, b in zip(y_ticks, y_ticks[1:]):
                for sub in range(1, 5):
                    yv = a + (b - a) * (sub / 5.0)
                    _, py = to_px(x0, yv)
                    draw.line([(plot_l, py), (plot_r, py)], fill=minor_col, width=minor_w)
        for xv in x_ticks:
            px, _ = to_px(xv, y0)
            _draw_sketch_line(draw, (px, plot_t), (px, plot_b), major_col, major_w, rng,
                              jitter_px=0.35 * unit, bow_px=0.45 * unit, dashed=(grid_mode == "major"))
        for yv in y_ticks:
            _, py = to_px(x0, yv)
            _draw_sketch_line(draw, (plot_l, py), (plot_r, py), major_col, major_w, rng,
                              jitter_px=0.35 * unit, bow_px=0.45 * unit, dashed=(grid_mode == "major"))

    # 2. 手绘坐标轴、末端双翼箭头与外伸刻度线
    axis_w = max(2, int(round(3.4 * unit)))
    tick_w = max(2, int(round(2.4 * unit)))
    axis_ext = 20.0 * unit
    _draw_sketch_line(
        draw, (plot_l - 4 * unit, plot_b), (plot_r + axis_ext, plot_b),
        ink_full, axis_w, rng, jitter_px=1.0 * unit, bow_px=1.4 * unit,
    )
    _draw_sketch_line(
        draw, (plot_l, plot_b + 4 * unit), (plot_l, plot_t - axis_ext),
        ink_full, axis_w, rng, jitter_px=1.0 * unit, bow_px=1.4 * unit,
    )
    _draw_hand_arrow(draw, (plot_r + axis_ext, plot_b), (1.0, 0.0), 18.0 * unit, ink_full, axis_w, rng)
    _draw_hand_arrow(draw, (plot_l, plot_t - axis_ext), (0.0, -1.0), 18.0 * unit, ink_full, axis_w, rng)

    font_title = _HybridHandFont(int(round(46 * unit)), font_path, math_font_path)
    font_label = _HybridHandFont(int(round(38 * unit)), font_path, math_font_path)
    font_tick = _HybridHandFont(int(round(33 * unit)), math_font_path or font_path, font_path)
    font_anno = _HybridHandFont(int(round(32 * unit)), math_font_path or font_path, font_path)

    tick_len = 10.0 * unit
    for xv in x_ticks:
        px, _ = to_px(xv, y0)
        _draw_sketch_line(draw, (px, plot_b), (px, plot_b - tick_len), ink_full, tick_w, rng, jitter_px=0.4 * unit, bow_px=0.3 * unit)
        stamp = font_tick.render_image(_format_tick(xv), ink_full, rng, jitter_px=0.5 * unit)
        _paste_rgba_centered(img, stamp, px, plot_b + 12 * unit, align_x="center", align_y="top")

    for yv in y_ticks:
        _, py = to_px(x0, yv)
        _draw_sketch_line(draw, (plot_l, py), (plot_l + tick_len, py), ink_full, tick_w, rng, jitter_px=0.4 * unit, bow_px=0.3 * unit)
        stamp = font_tick.render_image(_format_tick(yv), ink_full, rng, jitter_px=0.5 * unit)
        _paste_rgba_centered(img, stamp, plot_l - 12 * unit, py, align_x="right", align_y="center")

    # 3. 绘制每组数据曲线、误差棒、数据点与拟合曲线
    fits_summary: list[dict[str, Any]] = []
    curve_w = max(2, int(round(3.1 * unit)))
    marker_w = max(2, int(round(2.7 * unit)))
    marker_r = 9.2 * unit
    eb_cap = 7.0 * unit

    for s_idx, series in enumerate(spec["series"]):
        s_rgb = series["color_rgb"]
        s_rgba = (*s_rgb, 240)
        xs = np.asarray(series["x"], dtype=np.float64)
        ys = np.asarray(series["y"], dtype=np.float64)
        order = np.argsort(xs)
        pts_px = [to_px(float(xv), float(yv)) for xv, yv in zip(xs, ys)]

        # 误差棒
        if series["error_bars"] is not None:
            eb_w = max(1, int(round(2.0 * unit)))
            for xv, yv, eb in zip(xs, ys, series["error_bars"]):
                if eb <= 0:
                    continue
                p_top = to_px(float(xv), float(yv + eb))
                p_bot = to_px(float(xv), float(yv - eb))
                _draw_sketch_line(draw, p_top, p_bot, (*s_rgb, 210), eb_w, rng, jitter_px=0.45 * unit, bow_px=0.4 * unit)
                _draw_sketch_line(draw, (p_top[0] - eb_cap, p_top[1]), (p_top[0] + eb_cap, p_top[1]), (*s_rgb, 210), eb_w, rng, jitter_px=0.3 * unit, bow_px=0.2 * unit)
                _draw_sketch_line(draw, (p_bot[0] - eb_cap, p_bot[1]), (p_bot[0] + eb_cap, p_bot[1]), (*s_rgb, 210), eb_w, rng, jitter_px=0.3 * unit, bow_px=0.2 * unit)

        # 微抖手绘折线连接
        if series["connect"] and len(order) >= 2:
            ordered_pts = [pts_px[int(i)] for i in order]
            for a, b in zip(ordered_pts, ordered_pts[1:]):
                _draw_sketch_line(draw, a, b, s_rgba, curve_w, rng, jitter_px=0.95 * unit, bow_px=1.1 * unit)

        # 最小二乘光滑手绘拟合曲线
        fit_info = compute_curve_fit(xs, ys, series["fit"])
        if fit_info is not None:
            fits_summary.append({"series": series["name"] or f"系列 {s_idx + 1}", **fit_info})
            fx_min = float(xs.min())
            fx_max = float(xs.max())
            margin_f = (fx_max - fx_min) * 0.04
            sample_x = np.linspace(max(x0, fx_min - margin_f), min(x1, fx_max + margin_f), 48)
            sample_y = np.polyval(np.asarray(fit_info["coeffs"], dtype=np.float64), sample_x)
            curve_pts: list[tuple[float, float]] = []
            for idx_pt, (sx, sy) in enumerate(zip(sample_x, sample_y)):
                if y0 - 0.15 * (y1 - y0) <= sy <= y1 + 0.15 * (y1 - y0):
                    px, py = to_px(float(sx), float(sy))
                    wobble = math.sin(idx_pt * 0.45 + s_idx) * 0.85 * unit + float(rng.normal(0.0, 0.35 * unit))
                    curve_pts.append((px, py + wobble))
            if len(curve_pts) >= 2:
                fit_rgba = (*s_rgb, 225)
                if series["connect"]:
                    for a, b in zip(curve_pts[::2], curve_pts[1::2]):
                        draw.line([a, b], fill=fit_rgba, width=max(2, int(round(2.8 * unit))), joint="curve")
                else:
                    draw.line(curve_pts, fill=fit_rgba, width=max(2, int(round(3.1 * unit))), joint="curve")

        # 手绘感数据点标记
        for px, py in pts_px:
            _draw_hand_marker(draw, px, py, series["marker"], marker_r, s_rgba, marker_w, rng)

    # 4. 标题、轴标签
    if spec["title"]:
        title_stamp = font_title.render_image(spec["title"], ink_full, rng, jitter_px=0.8 * unit, rotate_deg=float(rng.uniform(-0.6, 0.6)))
        _paste_rgba_centered(img, title_stamp, (plot_l + plot_r) * 0.5, top_m * 0.42, align_x="center", align_y="center")

    x_stamp = font_label.render_image(spec["x_label"], ink_full, rng, jitter_px=0.6 * unit)
    _paste_rgba_centered(img, x_stamp, (plot_l + plot_r) * 0.5, h - 22 * unit, align_x="center", align_y="bottom")

    y_stamp = font_label.render_image(spec["y_label"], ink_full, rng, jitter_px=0.6 * unit, rotate_deg=90.0)
    _paste_rgba_centered(img, y_stamp, 30 * unit, (plot_t + plot_b) * 0.5, align_x="center", align_y="center")

    # 5. 图例与拟合方程标注（避开密集区：根据首尾趋势自动选左上或右下角）
    first_series = spec["series"][0]
    rising = float(first_series["y"][-1]) >= float(first_series["y"][0])
    anno_x = plot_l + 26 * unit
    anno_y = plot_t + 18 * unit if rising else plot_b - 22 * unit
    anno_dir = 1 if rising else -1

    if spec["show_legend"]:
        for s_idx, series in enumerate(spec["series"]):
            if not series["name"]:
                continue
            row_y = anno_y + anno_dir * (s_idx * 38 * unit)
            s_rgba = (*series["color_rgb"], 235)
            _draw_sketch_line(draw, (anno_x, row_y + 12 * unit), (anno_x + 36 * unit, row_y + 12 * unit), s_rgba, curve_w, rng, jitter_px=0.4 * unit, bow_px=0.4 * unit)
            _draw_hand_marker(draw, anno_x + 18 * unit, row_y + 12 * unit, series["marker"], marker_r * 0.78, s_rgba, marker_w, rng)
            lbl_stamp = font_anno.render_image(series["name"], s_rgba, rng, jitter_px=0.45 * unit)
            _paste_rgba_centered(img, lbl_stamp, anno_x + 48 * unit, row_y + 12 * unit, align_x="left", align_y="center")
        anno_y += anno_dir * (len(spec["series"]) * 38 * unit + 8 * unit)

    if spec["show_equation"] and fits_summary:
        for f_idx, finfo in enumerate(fits_summary):
            prefix = f"{finfo['series']}: " if len(fits_summary) > 1 else ""
            eq_text = prefix + finfo["equation"]
            eq_rgb = spec["series"][min(f_idx, len(spec["series"]) - 1)]["color_rgb"]
            eq_stamp = font_anno.render_image(eq_text, (*eq_rgb, 232), rng, jitter_px=0.45 * unit, rotate_deg=float(rng.uniform(-0.7, 0.7)))
            ey = anno_y + anno_dir * (f_idx * 34 * unit)
            _paste_rgba_centered(img, eq_stamp, anno_x, ey, align_x="left", align_y="top" if anno_dir > 0 else "bottom")

    final_img = img.resize((out_w, out_h), resample=Image.Resampling.LANCZOS)
    return HandChartResult(
        image=final_img,
        png_bytes=_encode_png(final_img, eff_dpi),
        width_px=out_w,
        height_px=out_h,
        width_pt=width_pt,
        height_pt=height_pt,
        dpi=eff_dpi,
        fits=fits_summary,
        spec=spec,
    )


def render_hand_table(
    raw_spec: str | dict[str, Any],
    *,
    dpi: int | None = None,
    ink_color: str | None = None,
    seed: int | None = None,
    font_path: Path | str | None = None,
    math_font_path: Path | str | None = None,
) -> HandChartResult:
    """渲染手写风格实验数据记录表为高清透明 RGBA PNG。"""
    spec = parse_hand_table_spec(raw_spec)
    if dpi is not None:
        if isinstance(dpi, (bool, np.bool_)) or not isinstance(dpi, int) or not 72 <= dpi <= 300:
            raise ValueError("dpi 须为 72 到 300 之间的整数")
        spec["dpi"] = dpi
    if ink_color is not None:
        spec["ink_color"] = ink_color
        spec["ink_rgb"] = _normalize_color_rgb(ink_color, INK_COLORS_RGB["ink-black"])
    if seed is not None:
        spec["seed"] = int(seed)

    eff_dpi = spec["dpi"]
    width_pt = spec["width_pt"]
    pt_to_px = eff_dpi / 72.0
    ss = _SUPERSAMPLE
    scale_px = pt_to_px * ss

    headers = spec["headers"]
    rows = spec["rows"]
    all_rows = ([headers] if headers else []) + rows
    ncols = len(all_rows[0])
    nrows = len(all_rows)
    rng = _stable_rng("hand-table", spec["seed"], spec["title"], nrows, ncols)

    cell_font_px = max(16, int(round(spec["font_size_pt"] * scale_px)))
    title_font_px = max(18, int(round(spec["font_size_pt"] * 1.18 * scale_px)))
    font_body = _HybridHandFont(cell_font_px, font_path, math_font_path)
    font_num = _HybridHandFont(cell_font_px, math_font_path or font_path, font_path)
    font_title = _HybridHandFont(title_font_px, font_path, math_font_path)

    # 基于单元格实际文本宽度自适应分配列宽。
    col_natural = [0.0] * ncols
    for r_cells in all_rows:
        for c_idx, cell in enumerate(r_cells):
            fnt = font_num if re.fullmatch(r"[0-9.+\-eE×±%()\[\]/\s]+", cell or "") else font_body
            mw, _ = fnt.measure(cell or " ")
            col_natural[c_idx] = max(col_natural[c_idx], float(mw))

    pad_x = max(10.0, cell_font_px * 0.55)
    pad_y = max(8.0, cell_font_px * 0.42)
    outer_pad = max(12.0, cell_font_px * 0.5)
    target_w_ss = max(int(round(width_pt * scale_px)), int(round(sum(col_natural) + ncols * pad_x * 2 + outer_pad * 2)))
    inner_w = target_w_ss - 2.0 * outer_pad
    weights = [max(cell_font_px * 1.8, w + pad_x * 2) for w in col_natural]
    w_sum = sum(weights)
    col_widths = [inner_w * (cw / w_sum) for cw in weights]

    row_h = max(cell_font_px * 1.85, cell_font_px + pad_y * 2)
    header_h = row_h * 1.12 if headers else 0.0
    title_block_h = (title_font_px * 1.75) if spec["title"] else 0.0
    total_h_ss = int(round(outer_pad * 2 + title_block_h + header_h + len(rows) * row_h))
    total_w_ss = int(round(target_w_ss))

    out_w = max(120, int(round(total_w_ss / ss)))
    out_h = max(60, int(round(total_h_ss / ss)))
    if out_w * out_h > MAX_CHART_PIXELS:
        shrink = math.sqrt(MAX_CHART_PIXELS / (out_w * out_h))
        out_w = max(80, int(out_w * shrink))
        out_h = max(40, int(out_h * shrink))
    height_pt = round(out_h * 72.0 / eff_dpi, 2)

    img = Image.new("RGBA", (total_w_ss, total_h_ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ink_rgb = spec["ink_rgb"]
    ink_full = (*ink_rgb, 240)
    grid_rgba = (*ink_rgb, 205)

    unit = scale_px / 2.8
    thick_w = max(2, int(round(2.4 * unit)))
    thin_w = max(1, int(round(1.5 * unit)))

    table_top = outer_pad + title_block_h
    table_left = outer_pad
    table_right = outer_pad + inner_w
    row_ys = [table_top]
    if headers:
        row_ys.append(table_top + header_h)
    for _ in rows:
        row_ys.append(row_ys[-1] + row_h)
    table_bottom = row_ys[-1]

    col_xs = [table_left]
    for cw in col_widths:
        col_xs.append(col_xs[-1] + cw)

    # 1. 表题
    if spec["title"]:
        t_stamp = font_title.render_image(spec["title"], ink_full, rng, jitter_px=0.6 * unit, rotate_deg=float(rng.uniform(-0.5, 0.5)))
        _paste_rgba_centered(img, t_stamp, (table_left + table_right) * 0.5, outer_pad + title_block_h * 0.45)

    # 2. 微抖手绘表格边框与分割线
    overshoot = 1.6 * unit
    if spec["style"] == "three_line":
        _draw_sketch_line(draw, (table_left, row_ys[0]), (table_right, row_ys[0]), ink_full, thick_w, rng, jitter_px=0.8 * unit, bow_px=1.1 * unit, overshoot_px=overshoot)
        if headers and len(row_ys) > 1:
            _draw_sketch_line(draw, (table_left, row_ys[1]), (table_right, row_ys[1]), grid_rgba, thin_w, rng, jitter_px=0.7 * unit, bow_px=0.9 * unit, overshoot_px=overshoot * 0.5)
        _draw_sketch_line(draw, (table_left, table_bottom), (table_right, table_bottom), ink_full, thick_w, rng, jitter_px=0.8 * unit, bow_px=1.1 * unit, overshoot_px=overshoot)
    else:
        # 完整方格记录表：外框略粗、内部横竖分割线略细。
        for r_idx, ry in enumerate(row_ys):
            is_outer = r_idx == 0 or r_idx == len(row_ys) - 1
            is_hdr_sep = bool(headers) and r_idx == 1
            lw = thick_w if (is_outer or is_hdr_sep) else thin_w
            col = ink_full if (is_outer or is_hdr_sep) else grid_rgba
            _draw_sketch_line(draw, (table_left, ry), (table_right, ry), col, lw, rng, jitter_px=0.75 * unit, bow_px=1.0 * unit, overshoot_px=overshoot if is_outer else 0.4 * unit)
        for c_idx, cx in enumerate(col_xs):
            is_outer = c_idx == 0 or c_idx == len(col_xs) - 1
            lw = thick_w if is_outer else thin_w
            col = ink_full if is_outer else grid_rgba
            _draw_sketch_line(draw, (cx, table_top), (cx, table_bottom), col, lw, rng, jitter_px=0.75 * unit, bow_px=0.9 * unit, overshoot_px=overshoot if is_outer else 0.4 * unit)

    # 3. 手写填值（带自然笔迹微偏移与微倾角）
    for r_idx, r_cells in enumerate(all_rows):
        y_top, y_bot = row_ys[r_idx], row_ys[r_idx + 1]
        cy = (y_top + y_bot) * 0.5
        for c_idx, cell in enumerate(r_cells):
            if not cell:
                continue
            x_l, x_r = col_xs[c_idx], col_xs[c_idx + 1]
            align = "center" if (headers and r_idx == 0) else spec["alignments"][c_idx]
            fnt = font_num if re.fullmatch(r"[0-9.+\-eE×±%()\[\]/\s]+", cell) else font_body
            angle = float(rng.uniform(-1.1, 1.1))
            stamp = fnt.render_image(cell, ink_full, rng, jitter_px=0.55 * unit, rotate_deg=angle)
            # 若单元格文本过长则等比缩放以防撞线。
            max_cell_w = max(8, int(round((x_r - x_l) - pad_x * 1.1)))
            max_cell_h = max(8, int(round((y_bot - y_top) * 0.82)))
            if stamp.width > max_cell_w or stamp.height > max_cell_h:
                ratio = min(max_cell_w / max(1, stamp.width), max_cell_h / max(1, stamp.height))
                stamp = stamp.resize((max(1, int(round(stamp.width * ratio))), max(1, int(round(stamp.height * ratio)))), Image.Resampling.LANCZOS)
            dx_j = float(rng.uniform(-1.8, 1.8) * unit)
            dy_j = float(rng.uniform(-1.5, 1.5) * unit)
            if align == "left":
                _paste_rgba_centered(img, stamp, x_l + pad_x * 0.7 + dx_j, cy + dy_j, align_x="left", align_y="center")
            elif align == "right":
                _paste_rgba_centered(img, stamp, x_r - pad_x * 0.7 + dx_j, cy + dy_j, align_x="right", align_y="center")
            else:
                _paste_rgba_centered(img, stamp, (x_l + x_r) * 0.5 + dx_j, cy + dy_j, align_x="center", align_y="center")

    final_img = img.resize((out_w, out_h), resample=Image.Resampling.LANCZOS)
    return HandChartResult(
        image=final_img,
        png_bytes=_encode_png(final_img, eff_dpi),
        width_px=out_w,
        height_px=out_h,
        width_pt=width_pt,
        height_pt=height_pt,
        dpi=eff_dpi,
        fits=[],
        spec=spec,
    )


def format_hand_chart_markdown(spec: dict[str, Any]) -> str:
    """将手绘坐标图配置序列化为可直接插入自由作业的 ````handchart```` 代码块。"""
    clean = parse_hand_chart_spec(spec)
    payload: dict[str, Any] = {
        "title": clean["title"],
        "x_label": clean["x_label"],
        "y_label": clean["y_label"],
        "fit": clean["fit"],
        "grid": clean["grid"],
        "ink_color": clean["ink_color"],
        "seed": clean["seed"],
        "show_equation": clean["show_equation"],
        "series": [
            {
                k: v for k, v in {
                    "name": s["name"],
                    "x": s["x"],
                    "y": s["y"],
                    "error_bars": s["error_bars"],
                    "marker": s["marker"],
                    "fit": s["fit"],
                    "connect": s["connect"],
                }.items()
                if v is not None and v != ""
            }
            for s in clean["series"]
        ],
    }
    if not payload["title"]:
        payload.pop("title", None)
    return "```handchart\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```"


def format_hand_table_markdown(spec: dict[str, Any]) -> str:
    """将手绘实验数据表配置序列化为可直接插入自由作业的 ````handtable```` 代码块。"""
    clean = parse_hand_table_spec(spec)
    payload: dict[str, Any] = {
        "title": clean["title"],
        "style": clean["style"],
        "ink_color": clean["ink_color"],
        "seed": clean["seed"],
        "headers": clean["headers"],
        "rows": clean["rows"],
    }
    if not payload["title"]:
        payload.pop("title", None)
    return "```handtable\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```"
