"""自由整页手写作业引擎：Markdown + LaTeX 编译、整题原子分页、居中身份栏与手写标注。

无需空白 PDF 模板，直接从 Markdown + LaTeX 源码生成多页 A4 纯矢量手写 PDF，
支持：
- `# 身份栏`：每页顶部居中手写身份栏，多字段间距自然微偏；
- `## 题号`：按题目整题原子自动分页（放不下自动整体移至下一页，超高题安全拆行）；
- 行内 `$...$`、独立 `$$...$$` 公式与 `\\underline{}` / `\\uunderline{}` / `\\boxed{}` 手写标注；
- `page-flow-v2` 跨块连续相关行倾斜、行弧、词组聚散、墨迹字距与可选自然涂改；
- 密集公式精调（手写斜分数线、手绘矩阵括号、矩阵行节奏、语义间距与原生帽号/根号/绝对值）。
"""

from __future__ import annotations

import copy
import io
import math
import random
import re
from dataclasses import dataclass, replace

import numpy as np
from reportlab.pdfgen import canvas

from . import glyph_patch, hand_chart
from .engine import Box, CLOSING, PHRASES, FontInk, Shape, draw_box, hpack, math_box, stable_seed
from .math_nodes import normalize_math
from .math_strokes import equals_width
from .font_registry import safe_symbol_text
from .strikethrough import build_strikethrough_shapes, resolve_strike_style
from .latex_parser import LatexParseError, _escaped, parse_latex_math as parse_latex
from .rhythm_renderer import RenderError, _bounds, _han, _options
from .schemas import MAX_CONTENT_CHARS
from .table_layout import (
    CompiledTable,
    compile_table_layout,
    compose_table_slice,
    is_markdown_table_start,
    parse_latex_tabular,
    parse_markdown_table,
)

A4_WIDTH_PT = 595.2756
A4_HEIGHT_PT = 841.8898
MAX_PROBLEMS = 120
MAX_PAGES = 200
MAX_LINE_CHARS = 4096

_FREEFORM_WORDS = set(PHRASES) | set(
    "证明 解答 已知 由题 设令 样本 均值 方差 总体 正态 分布 独立 估计 最大 似然 函数 概率 密度 期望 "
    "区间 置信 检验 假设 矩阵 特征 随机 变量 积分 求和 无偏 有效 最小 收敛 条件 结论 因此 所以 故有 从而".split()
)
_TOKEN_RE = re.compile(
    r"[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*|[^\S\n]+|"
    + "|".join(re.escape(w) for w in sorted(_FREEFORM_WORDS, key=lambda w: (-len(w), w)))
    + r"|.",
    re.S,
)
_MARK_CMDS = {"underline": "underline", "uunderline": "double_underline", "boxed": "circle"}


class FreeformCompileError(ValueError):
    """Markdown + LaTeX 自由作业编译期显式错误（附带行号与原因）。"""

    def __init__(self, message: str, *, line: int = 1, column: int = 1):
        self.line = line
        self.column = column
        super().__init__(f"第 {line} 行：{message}")


def _find_delimiter(text: str, delimiter: str, start: int) -> int:
    end = text.find(delimiter, start)
    while end >= 0 and _escaped(text, end):
        end = text.find(delimiter, end + 1)
    return end


def _parse_math(source: str, line: int, column: int):
    if len(source) > MAX_LINE_CHARS:
        raise FreeformCompileError(f"单个公式不得超过 {MAX_LINE_CHARS} 个字符", line=line, column=column)
    try:
        return parse_latex(source, line_offset=line, col_offset=column)
    except LatexParseError as exc:
        raise FreeformCompileError(exc.message, line=exc.line, column=exc.column) from exc


def _extract_braced(text: str, start: int, line_no: int) -> tuple[str, int]:
    """从 `{` 开始读取支持嵌套花括号的参数内容。"""
    if start >= len(text) or text[start] != "{":
        raise FreeformCompileError("手写标注命令缺少 `{...}` 参数", line=line_no, column=start + 1)
    depth = 0
    for idx in range(start, len(text)):
        ch = text[idx]
        if ch in "{}" and _escaped(text, idx):
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : idx], idx + 1
    raise FreeformCompileError("手写标注命令的花括号未闭合", line=line_no, column=start + 1)


def _parse_inline_line(raw: str, line_no: int) -> list[dict]:
    """解析单行正文中的文本、行内 `$...$` 公式和手写标注（underline/uunderline/boxed）。"""
    segments: list[dict] = []
    buf: list[str] = []
    pos = 0
    n = len(raw)

    def flush_buf():
        if buf:
            segments.append({"kind": "text", "text": "".join(buf), "mark": None})
            buf.clear()

    while pos < n:
        ch = raw[pos]
        if raw.startswith(r"\\", pos):
            buf.append(r"\\")
            pos += 2
            continue
        if raw.startswith(r"\$", pos):
            buf.append("$")
            pos += 2
            continue
        if raw.startswith(r"\%", pos):
            buf.append("%")
            pos += 2
            continue
        if ch == "\\":
            matched_cmd = None
            for cmd in ("uunderline", "underline", "boxed"):
                end_cmd = pos + 1 + len(cmd)
                if raw.startswith(cmd, pos + 1) and end_cmd < n and raw[end_cmd] == "{":
                    matched_cmd = cmd
                    break
            if matched_cmd is not None:
                flush_buf()
                inner, next_pos = _extract_braced(raw, pos + 1 + len(matched_cmd), line_no)
                if not inner.strip():
                    raise FreeformCompileError(f"\\{matched_cmd}{{}} 标注内容不能为空", line=line_no, column=pos + 1)
                if _find_delimiter(inner, "$", 0) >= 0:
                    raise FreeformCompileError(
                        f"\\{matched_cmd}{{}} 标注内暂不支持嵌套 `$` 公式，请对纯正文词句使用标注",
                        line=line_no,
                        column=pos + 1,
                    )
                if any(re.search(r"\\" + cmd + r"\{", inner) for cmd in _MARK_CMDS):
                    raise FreeformCompileError("手写标注内不能再嵌套标注命令", line=line_no, column=pos + 1)
                inner = re.sub(r"\\([{}$])", r"\1", inner)
                segments.append({"kind": "text", "text": inner, "mark": _MARK_CMDS[matched_cmd]})
                pos = next_pos
                continue
        if ch == "$":
            if pos + 1 < n and raw[pos + 1] == "$":
                flush_buf()
                end = _find_delimiter(raw, "$$", pos + 2)
                if end < 0:
                    raise FreeformCompileError("行内独立公式 `$$...$$` 未闭合", line=line_no, column=pos + 1)
                expr = raw[pos + 2 : end].strip()
                if not expr:
                    raise FreeformCompileError("独立公式 `$$...$$` 不能为空", line=line_no, column=pos + 1)
                ast = _parse_math(raw[pos + 2 : end], line_no, pos + 3)
                segments.append({"kind": "display_math", "math": ast, "raw": expr})
                pos = end + 2
                continue
            flush_buf()
            end = _find_delimiter(raw, "$", pos + 1)
            if end < 0:
                raise FreeformCompileError("行内公式 `$...$` 未闭合", line=line_no, column=pos + 1)
            expr = raw[pos + 1 : end].strip()
            if not expr:
                raise FreeformCompileError("行内公式 `$...$` 不能为空", line=line_no, column=pos + 1)
            ast = _parse_math(raw[pos + 1 : end], line_no, pos + 2)
            segments.append({"kind": "inline_math", "math": ast, "raw": expr})
            pos = end + 1
            continue
        buf.append(ch)
        pos += 1
    flush_buf()
    return segments


def compile_freeform_markdown(markdown: str) -> dict:
    """将 Markdown + LaTeX 源码编译为带居中身份栏与题目分组的结构化作业文档。"""
    if not isinstance(markdown, str):
        raise FreeformCompileError("作业源码须为文本字符串")
    if len(markdown) > MAX_CONTENT_CHARS:
        raise FreeformCompileError(f"作业源码不得超过 {MAX_CONTENT_CHARS} 个字符")

    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for line_no, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_CHARS:
            raise FreeformCompileError(f"单行源码不得超过 {MAX_LINE_CHARS} 个字符，请分行书写", line=line_no)
    header = ""
    problems: list[dict] = []
    current_problem: dict | None = None

    def ensure_problem(title: str = ""):
        nonlocal current_problem
        if current_problem is None:
            current_problem = {"id": title or f"p{len(problems) + 1}", "title": title, "blocks": []}
            problems.append(current_problem)

    idx = 0
    total = len(lines)
    while idx < total:
        line_no = idx + 1
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped:
            idx += 1
            continue

        # 身份栏 `# ...`
        if stripped.startswith("# ") and not stripped.startswith("##"):
            text = stripped[2:].strip()
            if not header:
                header = text
            else:
                ensure_problem()
                current_problem["blocks"].append({"kind": "rich", "line": line_no, "segments": _parse_inline_line(text, line_no)})
            idx += 1
            continue

        # 分题标题 `## ...`
        if stripped == "##" or stripped.startswith("## "):
            title = stripped[3:].strip()
            if not title:
                raise FreeformCompileError("`## ` 题号标题不能为空", line=line_no)
            if len(problems) >= MAX_PROBLEMS:
                raise FreeformCompileError(f"题目数量不能超过 {MAX_PROBLEMS} 道", line=line_no)
            current_problem = {"id": title, "title": title, "blocks": []}
            problems.append(current_problem)
            # 若题号本身包含公式或标点，先不独立成大标题，合并入首段或作为独立题头块
            current_problem["blocks"].append({"kind": "heading", "line": line_no, "segments": _parse_inline_line(title, line_no)})
            idx += 1
            continue

        # 手绘坐标曲线图 / 手写实验记录表围栏代码块（```handchart / ```handtable）
        if stripped.startswith("```"):
            fence_tag = stripped[3:].strip().lower()
            if fence_tag in ("handchart", "handtable"):
                ensure_problem()
                start_line = line_no
                idx += 1
                fence_lines: list[str] = []
                while idx < total:
                    if lines[idx].strip() == "```":
                        break
                    fence_lines.append(lines[idx])
                    idx += 1
                else:
                    raise FreeformCompileError(f"{fence_tag} 代码块未闭合，缺少结束标记 ```", line=start_line, column=1)
                body_text = "\n".join(fence_lines)
                try:
                    spec = (
                        hand_chart.parse_hand_chart_spec(body_text)
                        if fence_tag == "handchart"
                        else hand_chart.parse_hand_table_spec(body_text)
                    )
                except ValueError as exc:
                    raise FreeformCompileError(str(exc), line=start_line, column=1) from exc
                explicit_color = "ink_color" in body_text
                explicit_seed = "seed" in body_text
                current_problem["blocks"].append(
                    {
                        "kind": fence_tag,
                        "line": start_line,
                        "spec": spec,
                        "raw": body_text,
                        "explicit_color": explicit_color,
                        "explicit_seed": explicit_seed,
                    }
                )
                idx += 1
                continue

        # 轻量 LaTeX tabular 环境
        if stripped.startswith(r"\begin{tabular}"):
            ensure_problem()
            tbl_block, next_idx = parse_latex_tabular(lines, idx, _parse_inline_line, FreeformCompileError)
            current_problem["blocks"].append(tbl_block)
            idx = next_idx
            continue

        # Markdown 三线表
        if is_markdown_table_start(lines, idx):
            ensure_problem()
            tbl_block, next_idx = parse_markdown_table(lines, idx, _parse_inline_line)
            current_problem["blocks"].append(tbl_block)
            idx = next_idx
            continue

        # 独立多行/单行 `$$...$$`
        if stripped.startswith("$$") and _find_delimiter(stripped, "$$", 2) < 0:
            ensure_problem()
            start_line = line_no
            opening = raw.index("$$")
            buf = [raw[opening + 2:]]
            idx += 1
            while idx < total:
                closing = _find_delimiter(lines[idx], "$$", 0)
                if closing >= 0:
                    buf.append(lines[idx][:closing])
                    break
                buf.append(lines[idx])
                idx += 1
            else:
                raise FreeformCompileError("多行独立公式 `$$` 未闭合", line=start_line, column=opening + 1)
            source = "\n".join(buf)
            src_stripped = source.strip()
            if src_stripped.startswith(r"\begin{tabular}") and r"\end{tabular}" in src_stripped:
                tbl_lines = src_stripped.splitlines()
                tbl_block, _ = parse_latex_tabular(tbl_lines, 0, _parse_inline_line, FreeformCompileError)
                tbl_block["line"] = start_line
                current_problem["blocks"].append(tbl_block)
            else:
                ast = _parse_math(source, start_line, opening + 3)
                current_problem["blocks"].append({"kind": "math", "line": start_line, "math": ast, "raw": src_stripped})
            line_no = idx + 1
            raw = lines[idx][closing + 2:]
            if not raw.strip():
                idx += 1
                continue

        # 普通文本 / 混排公式行
        ensure_problem()
        segs = _parse_inline_line(raw, line_no)
        # 若行内夹带 `$$...$$`，按顺序切分为 rich 与 math 块
        pending_rich: list[dict] = []
        for seg in segs:
            if seg["kind"] == "display_math":
                if pending_rich:
                    current_problem["blocks"].append({"kind": "rich", "line": line_no, "segments": pending_rich})
                    pending_rich = []
                current_problem["blocks"].append({"kind": "math", "line": line_no, "math": seg["math"], "raw": seg["raw"]})
            else:
                pending_rich.append(seg)
        if pending_rich:
            current_problem["blocks"].append({"kind": "rich", "line": line_no, "segments": pending_rich})
        idx += 1

    # 清理仅有空题目的情况
    problems = [p for p in problems if p["blocks"]]
    if not problems:
        raise FreeformCompileError("作业内容为空，请先输入正文或公式", line=1)
    return {"header": header, "problems": problems}


@dataclass
class _FUnit:
    box: Box
    text: str
    group: int
    bounds: tuple[float, float, float, float]
    mark_id: int | None = None
    mark_kind: str | None = None


def _dense_math_ink(base: FontInk) -> FontInk:
    """每次排版独享 profile 与公式轨迹，复用线程内已解析的字形。"""
    ink = copy.copy(base)
    ink.math_ink = copy.copy(base.math_ink)
    for provider, original in ((ink, base), (ink.math_ink, base.math_ink)):
        provider.raw = original.raw
        if "glyph" in vars(original):
            provider.glyph = original.glyph.__func__.__get__(provider)
        for name in vars(original):
            if name.endswith("_trace"):
                setattr(provider, name, [])
    old_profile = base.profile
    old_math_profile = base.math_ink.profile
    tuned = dict(old_profile)
    fraction = {"model": "handwritten-slant-v3", "curve_em": 0.045, "tilt_deg": 2.6}
    if base.math_ink.raw("="):
        try:
            equals_width(ink, 15)
        except ValueError:
            pass  # 自定义字源的等号可能没有可用于测量的横画。
        else:
            fraction["weight_ratio"] = 0.90
    tuned.setdefault("private_fraction_rule", fraction)
    tuned.setdefault("private_matrix_brackets", "bounded-pen-bracket-v2")
    tuned.setdefault(
        "private_matrix_rhythm",
        {"model": "matrix-row-pace-v1", "row_shift_em": 0.04, "row_tilt_deg": 0.30, "column_shift_em": 0.03, "cell_shift_em": 0.01},
    )
    tuned.setdefault(
        "private_math_optics",
        {
            "model": "bounded-optics-v1",
            "fraction_scale_jitter": 0.018,
            "fraction_x_em": 0.03,
            "script_scale_jitter": 0.018,
            "script_xy_em": 0.022,
            "limit_xy_em": 0.018,
        },
    )
    tuned.setdefault(
        "private_math_punctuation",
        {"model": "body-handwritten-v1", "before_em": 0.10, "after_em": 0.16},
    )
    if old_math_profile is not None and old_math_profile.get("source_id") == "chen-legible":
        msha = old_math_profile.get("font_sha256", "")
        if msha:
            tuned.setdefault(
                "private_root_rule",
                {"model": "native-root-v3", "source_id": "chen-legible", "font_sha256": msha},
            )
            tuned.setdefault(
                "private_absolute_rule",
                {"model": "native-handwritten-abs-v1", "source_id": "chen-legible", "font_sha256": msha},
            )
    ink.profile = tuned
    if old_math_profile is not None:
        mt = dict(old_math_profile)
        mt.setdefault(
            "private_semantic_spacing",
            {
                "model": "context-spacing-v1",
                "relation_em": 0.11,
                "binary_em": 0.065,
                "multiply_em": 0.05,
                "arrow_em": 0.09,
                "argument_em": 0.045,
                "list_em": 0.15,
                "han_math_em": 0.10,
                "punctuation_em": 0.015,
                "number_label_em": 0.22,
            },
        )
        # 自由版的分数线与均值线按等号实测笔宽生成，统一在公式出盒时缩放结构笔画。
        scale = getattr(base, "studio_glyph_style", {}).get("math_rule_scale", 1.)
        for key in ("rule_min_pt", "rule_em", "pen_em"):
            mt[key] /= scale
        ink.math_ink.profile = mt
    return ink


def _rotate_box(box: Box, deg: float) -> Box:
    if abs(deg) < 1e-6 or not box.shapes:
        return box
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    rot = np.array([[c, s], [-s, c]])
    cx, cy = box.width * 0.5, box.baseline
    shapes = []
    for shape in box.shapes:
        contours = [(pts - [cx, cy]) @ rot.T + [cx, cy] for pts in shape.contours]
        shapes.append(replace(shape, contours=contours))
    return Box(box.width, box.height, box.baseline, shapes, box.records)


def _scale_box(box: Box, factor: float, anchor_x: float = 0.0, anchor_y: float | None = None) -> Box:
    """以指定锚点等比缩放整盒矢量轮廓，保持笔迹清晰锐利。"""
    if abs(factor - 1.0) < 1e-6 or not box.shapes:
        return box
    ay = box.baseline if anchor_y is None else anchor_y
    anchor = np.array([anchor_x, ay], dtype=float)
    stroke_scale = factor ** 0.72
    shapes = []
    for shape in box.shapes:
        contours = [(pts - anchor) * factor + anchor for pts in shape.contours]
        shapes.append(
            replace(
                shape,
                contours=contours,
                stroke=shape.stroke * stroke_scale if shape.stroke else 0.0,
                outline_width=shape.outline_width * factor if shape.outline_width else 0.0,
            )
        )
    return Box(box.width * factor, box.height * factor, ay + (box.baseline - ay) * factor, shapes, box.records)


def _hand_underline_shapes(x0: float, x1: float, y_base: float, size: float, seed: int, double: bool) -> list[Shape]:
    rng = np.random.default_rng(seed)
    span = max(size * 0.6, x1 - x0)
    pen = max(0.45, size * 0.042)
    shapes = []
    count = 2 if double else 1
    for i in range(count):
        t = np.linspace(0.0, 1.0, 20)
        xs = x0 - size * 0.04 + span * (1.02 if i == 0 else 0.94) * t + (i * size * 0.03)
        bow = np.sin(np.pi * t) * float(rng.uniform(-0.35, 0.45)) * (size * 0.04)
        tilt = float(rng.uniform(-0.012, 0.012)) * span * (t - 0.5)
        ripple = np.sin(t * np.pi * 2.5 + float(rng.uniform(0, 6.28))) * (size * 0.012)
        ys = y_base + size * (0.14 + i * 0.13) + bow + tilt + ripple
        shapes.append(Shape([np.column_stack([xs, ys])], pen))
    return shapes


def _hand_circle_shapes(x0: float, y0: float, x1: float, y1: float, size: float, seed: int) -> list[Shape]:
    rng = np.random.default_rng(seed)
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    rx = max(size * 0.55, (x1 - x0) * 0.5 + size * 0.18)
    ry = max(size * 0.50, (y1 - y0) * 0.5 + size * 0.16)
    theta = np.linspace(-0.22, 2 * math.pi + 0.28, 44)
    phase1 = float(rng.uniform(0, 6.28))
    phase2 = float(rng.uniform(0, 6.28))
    rad_scale = 1.0 + 0.032 * np.sin(2 * theta + phase1) + 0.020 * np.cos(3 * theta + phase2)
    xs = cx + rx * np.cos(theta) * rad_scale
    ys = cy + ry * np.sin(theta) * rad_scale
    pen = max(0.45, size * 0.040)
    return [Shape([np.column_stack([xs, ys])], pen)]


def _normalize_layout(layout: dict | None, *, has_header: bool = True) -> dict:
    """补齐纸幅与各页边距，并检查正文是否有足够的排版空间。"""
    cfg = {
        "page_width_pt": A4_WIDTH_PT,
        "page_height_pt": A4_HEIGHT_PT,
        "margin_x_pt": 28.0,
        "margin_top_pt": 22.0,
        "margin_bottom_pt": 24.0,
        "header_height_pt": 26.0,
        "text_size_pt": 15.0,
        "math_size_pt": 14.8,
        "leading_pt": 24.5,
        "paragraph_gap_pt": 5.5,
        "problem_gap_pt": 11.0,
        "formula_gap_top_pt": 8.5,
        "formula_gap_bottom_pt": 8.5,
        "min_ink_gap_pt": 1.8,
        "enable_marks": False,
        "snap_to_lines": False,
        "baseline_offset_pt": 0.0,
        "header_placement": "above",
    }
    layout = layout or {}
    if "enable_marks" in layout:
        if type(layout["enable_marks"]) is not bool:
            raise ValueError("手写标注开关须为布尔值")
        cfg["enable_marks"] = layout["enable_marks"]
    snap = layout.get("snap_to_lines", False)
    if type(snap) is not bool:
        raise ValueError("横线吸附开关 snap_to_lines 须为布尔值")
    cfg["snap_to_lines"] = snap
    offset = layout.get("baseline_offset_pt", 0.0)
    if type(offset) not in (int, float) or not -12.0 <= offset <= 12.0:
        raise ValueError("基线偏移 baseline_offset_pt 须在 -12.0 到 12.0 之间")
    cfg["baseline_offset_pt"] = float(offset)
    placement = layout.get("header_placement", "above")
    if not isinstance(placement, str) or placement not in ("above", "first_line", "hide"):
        raise ValueError("身份栏位置 header_placement 须为 above、first_line 或 hide")
    cfg["header_placement"] = placement
    patch_id = layout.get("glyph_patch_id")
    if patch_id is not None:
        if isinstance(patch_id, str) and patch_id.strip():
            cfg["glyph_patch_id"] = glyph_patch.validate_patch_id(patch_id.strip())
        elif not isinstance(patch_id, str):
            raise ValueError("个人笔迹补丁 glyph_patch_id 须为字符串或 None")
    bounds = {
        "page_width_pt": (180.0, 1200.0),
        "page_height_pt": (180.0, 1600.0),
        "margin_x_pt": (12.0, 120.0),
        "margin_right_pt": (12.0, 120.0),
        "margin_top_pt": (12.0, 240.0),
        "first_page_margin_top_pt": (12.0, 320.0),
        "margin_bottom_pt": (12.0, 180.0),
        "header_height_pt": (18.0, 48.0),
        "text_size_pt": (10.0, 26.0),
        "math_size_pt": (11.0, 22.0),
        "leading_pt": (14.0, 50.0),
        "paragraph_gap_pt": (0.0, 20.0),
        "problem_gap_pt": (4.0, 32.0),
        "formula_gap_top_pt": (-10.0, 36.0),
        "formula_gap_bottom_pt": (-10.0, 36.0),
    }
    for k, (lo, hi) in bounds.items():
        if k in layout and layout[k] is not None:
            v = float(layout[k])
            if not math.isfinite(v) or not lo <= v <= hi:
                raise ValueError(f"自由版式参数 {k} 须在 {lo} 到 {hi} 之间")
            cfg[k] = v
    if layout.keys() - {"snap_to_lines", "baseline_offset_pt", "header_placement", "glyph_patch_id"} and "math_size_pt" not in layout:
        cfg["math_size_pt"] = round(cfg["text_size_pt"] * 0.98, 2)
    cfg["margin_left_pt"] = cfg["margin_x_pt"]
    cfg.setdefault("margin_right_pt", cfg["margin_x_pt"])
    cfg.setdefault("first_page_margin_top_pt", cfg["margin_top_pt"])
    if cfg["page_width_pt"] - cfg["margin_left_pt"] - cfg["margin_right_pt"] < 60.0:
        raise ValueError("扣除左右边距后，正文可用宽度须至少为 60 pt")
    for page_no, (key, label) in enumerate((("first_page_margin_top_pt", "首页"), ("margin_top_pt", "续页")), 1):
        header_space = _header_space(cfg, has_header, page_no)
        if cfg["page_height_pt"] - cfg[key] - cfg["margin_bottom_pt"] - header_space < 60.0:
            raise ValueError(f"扣除边距和身份栏后，{label}正文可用高度须至少为 60 pt")
    return cfg


def _header_space(layout: dict, has_header: bool, page_no: int) -> float:
    """计算当前页身份栏占用的正文高度。"""
    if has_header and layout["header_placement"] == "above":
        return layout["header_height_pt"] + 8.0
    if has_header and layout["header_placement"] == "first_line" and page_no == 1:
        return layout["leading_pt"]
    return 0.0


_TWEAK_BOUNDS = {
    "dx_pt": (0.0, -480.0, 480.0),
    "dy_pt": (0.0, -720.0, 720.0),
    "gap_before_pt": (0.0, -60.0, 160.0),
    "scale": (1.0, 0.5, 2.0),
    "letter_spacing_em": (0.0, -0.16, 0.45),
    "rotate_deg": (0.0, -15.0, 15.0),
}
MAX_TWEAK_ITEMS = 500


def normalize_tweaks(tweaks: dict | None) -> dict[str, dict[str, float]]:
    """校验并精简局部微调表，默认零值项自动剔除以确保缓存键稳定。"""
    if not tweaks:
        return {}
    if not isinstance(tweaks, dict):
        raise ValueError("局部微调须为字典")
    if len(tweaks) > MAX_TWEAK_ITEMS:
        raise ValueError(f"局部微调条目最多支持 {MAX_TWEAK_ITEMS} 项")
    cleaned: dict[str, dict[str, float]] = {}
    for item_id, raw in tweaks.items():
        if not isinstance(item_id, str) or not item_id or len(item_id) > 64:
            raise ValueError("微调元素编号无效")
        if not isinstance(raw, dict):
            raise ValueError(f"元素 {item_id} 的微调参数须为字典")
        entry: dict[str, float] = {}
        active = False
        for key, (default, lo, hi) in _TWEAK_BOUNDS.items():
            val = raw.get(key, default)
            if type(val) not in (int, float) or not math.isfinite(val) or not lo <= val <= hi:
                raise ValueError(f"局部微调参数 {key} 须在 {lo} 到 {hi} 之间")
            fval = float(val)
            entry[key] = fval
            if abs(fval - default) > 1e-6:
                active = True
        if active:
            cleaned[item_id] = entry
    return cleaned


def _short_label(kind: str, units: list[_FUnit], raw: str = "") -> str:
    prefix = {"display": "公式", "heading": "题头", "header": "身份栏", "figure": "图表"}.get(kind, "正文")
    text = raw.strip() if raw else "".join(u.text for u in units).strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) > 22:
        text = text[:22] + "…"
    return f"{prefix}：{text}" if text else prefix


@dataclass(frozen=True)
class _GridCursor:
    """记录当前页下一条网格线、显式流式微调及上一行的墨迹底边。"""

    index: int = 0
    shift: float = 0.0
    ink_bottom: float | None = None


class _FreeformEngine:
    """按指定纸幅和边距将自由作业排布成逐行矢量盒与分页结构。"""

    def __init__(self, doc: dict, ink: FontInk, options: dict, layout: dict, tweaks: dict | None = None, *, data_dir=None):
        """初始化墨迹、版式和逐页预检状态。"""
        self.doc = doc
        self.data_dir = data_dir
        self.ink = _dense_math_ink(ink)
        self.opts = _options(options, ink)
        self.layout = layout
        effective_patch_id = self.opts.get("glyph_patch_id") or layout.get("glyph_patch_id")
        if effective_patch_id and getattr(self.ink, "glyph_patch_id", None) != effective_patch_id:
            self.ink = glyph_patch.attach_glyph_patch(self.ink, effective_patch_id, data_dir=data_dir)
        self.tweaks = tweaks or {}
        self.natural = self.opts["naturalness"]
        self.rhythm = self.opts["rhythm"]
        self.strength = self.natural if self.rhythm["enabled"] else 0.0
        self.weight = self.opts["pen_weight"]
        self.seed = self.opts["seed"] if self.natural else 0
        self.margin_left = layout["margin_left_pt"]
        self.margin_right = layout["margin_right_pt"]
        self.usable_width = layout["page_width_pt"] - (self.margin_left + self.margin_right)
        self.missing: set[str] = set()
        self._runtime_warnings: list[dict] = []
        self._group = 0
        self._mark_seq = 0
        self._lean_state = 0.0
        self._lean_step = 0

    def _next_lean_deg(self) -> float:
        if not self.strength or self.rhythm["lean_deg"] <= 0:
            return 0.0
        corr = float(self.rhythm["lean_corr"])
        shock = float(np.random.default_rng(stable_seed(self.seed, "freeform-lean", self._lean_step)).uniform(-1.0, 1.0))
        self._lean_step += 1
        self._lean_state = corr * self._lean_state + math.sqrt(max(0.0, 1.0 - corr * corr)) * shock
        return float(self._lean_state * self.rhythm["lean_deg"] * self.strength)

    def _unit(self, box: Box, text: str = "", mark_id: int | None = None, mark_kind: str | None = None) -> _FUnit:
        self.missing.update(r["char"] for r in box.records if r.get("source") == "MISSING_PREVIEW")
        return _FUnit(box, text, self._group, _bounds(box, self.weight), mark_id=mark_id, mark_kind=mark_kind)

    def _formula(self, ast, size: float) -> _FUnit:
        seed = stable_seed(self.seed, "ff-math", self._group)
        source = self.ink.math_ink

        def preview_marks(item):
            if isinstance(item, str):
                return safe_symbol_text(item, source)
            if isinstance(item, tuple):
                if item[0] == "sup" and item[2] == "∘" and not source.raw("∘") and source.raw("°"):
                    return [preview_marks(item[1]), "°"]
                if item[0] == "hat" and not source.raw("\u0302") and "\u0302" not in source.symbol_chars:
                    self.missing.add("\u0302")
                    return ("sup", preview_marks(item[1]), "\u0302")
                if item[0] == "bar" and "weight_ratio" not in self.ink.profile["private_fraction_rule"]:
                    self.missing.add("=")
                    return [preview_marks(item[1]), "="]
                return tuple(preview_marks(c) for c in item)
            if isinstance(item, list):
                return [preview_marks(c) for c in item]
            return item

        node = preview_marks(normalize_math(ast))
        box = math_box(node, self.ink, size, seed, self.natural, preview=True)
        scale = getattr(self.ink, "studio_glyph_style", {}).get("math_rule_scale", 1.)
        if scale != 1.:
            for shape in box.shapes:
                shape.stroke *= scale
        return self._unit(box, "")

    def _gap(self, prev: _FUnit | None, cur: _FUnit, size: float, extra_spacing_em: float = 0.0) -> float:
        if prev is None:
            return 0.0
        base = size * 0.075
        if not self.strength:
            return max(-min(prev.box.width, cur.box.width) * 0.28, base + size * extra_spacing_em)
        # 折叠中英文之间的印刷式单空格，保留纯英文词间空格
        if cur.text.isspace() and prev.text and _han(prev.text[-1]):
            return 0.0
        air = prev.box.width - prev.bounds[2] + cur.bounds[0]
        optical = (size * 0.045 - air) * self.rhythm["optical_gap"] if prev.box.shapes and cur.box.shapes else 0.0
        cluster = (-0.048 if prev.group == cur.group else 0.024) * size * self.rhythm["word_cluster"]
        return max(
            -min(prev.box.width, cur.box.width) * 0.28,
            base + self.strength * (optical + cluster + size * self.rhythm["letter_spacing_em"]) + size * extra_spacing_em,
        )

    def _positions(
        self, units: list[_FUnit], size: float, final: bool = False, extra_spacing_em: float = 0.0
    ) -> tuple[list[float], float]:
        cursor = 0.0
        prev = None
        pos = []
        for i, u in enumerate(units):
            # 汉字与公式/字母数字之间的印刷式单空格折叠为紧凑呼吸留白
            nxt = units[i + 1] if i + 1 < len(units) else None
            if u.text.isspace() and prev is not None and nxt is not None:
                prev_han = bool(prev.text) and _han(prev.text[-1])
                nxt_han = bool(nxt.text) and _han(nxt.text[0])
                prev_non_han = (not prev.text) or prev.text[-1].isascii()
                nxt_non_han = (not nxt.text) or nxt.text[0].isascii()
                if (prev_han and nxt_non_han) or (prev_non_han and nxt_han):
                    pos.append(cursor)
                    cursor += size * 0.06
                    prev = u
                    continue
            g = self._gap(prev, u, size, extra_spacing_em=extra_spacing_em)
            if final and i:
                g += size * self.rhythm["tempo_gain"] * self.strength * i / max(1, len(units) - 1)
            cursor += g
            pos.append(cursor)
            cursor += u.box.width
            prev = u
        return pos, cursor

    def _text_unit(self, piece: str, size: float, index: int, mark_id: int | None, mark_kind: str | None) -> _FUnit:
        seed = stable_seed(self.seed, self._group, index)
        if not piece.isascii() or len(piece) == 1 or piece.isspace():
            return self._unit(self.ink.run(piece, size, seed, self.natural, preview=True), piece, mark_id, mark_kind)
        letters = [
            self._unit(self.ink.run(ch, size, stable_seed(seed, i), self.natural, preview=True), ch, mark_id, mark_kind)
            for i, ch in enumerate(piece)
        ]
        xs, width = self._positions(letters, size)
        baseline = max(l.box.baseline for l in letters)
        below = max(l.box.height - l.box.baseline for l in letters)
        box = Box(width, baseline + below, baseline)
        for x, l in zip(xs, letters):
            placed = l.box.shifted(x, baseline - l.box.baseline)
            box.shapes.extend(placed.shapes)
            box.records.extend(placed.records)
        return self._unit(box, piece, mark_id, mark_kind)

    def _line_ink(
        self, kind: str, units: list[_FUnit], size: float, row_key: str, extra_spacing_em: float = 0.0
    ) -> Box:
        if not units:
            return Box(0.0, 0.0, 0.0)
        is_final = kind == "final"
        xs, total_w = self._positions(units, size, final=is_final, extra_spacing_em=extra_spacing_em)
        # 居中独立公式与手绘图表
        x_offset = max(0.0, (self.usable_width - total_w) * 0.5) if kind in ("display", "figure") else 0.0
        # 行首缓漂（仅正文行）
        if kind in ("text", "final", "heading") and self.strength and self.rhythm["left_margin_drift_pt"] > 0:
            rng_m = np.random.default_rng(stable_seed(self.seed, "ff-margin", row_key))
            x_offset += float(rng_m.uniform(-0.35, 0.65) * self.rhythm["left_margin_drift_pt"] * self.strength)
            x_offset = max(0.0, x_offset)

        baseline = max(u.box.baseline for u in units)
        below = max(u.box.height - u.box.baseline for u in units)
        line_box = Box(x_offset + total_w, baseline + below, baseline)

        # 曲线基线弧度
        arc = 0.0
        if kind in ("text", "final") and self.strength and self.rhythm["arc_amp_pt"] > 0 and total_w > size * 3:
            sign = 1.0 if (stable_seed(self.seed, "arc-dir", row_key) % 2 == 0) else -1.0
            arc = sign * self.rhythm["arc_amp_pt"] * self.strength * 0.55
            if self.layout["snap_to_lines"]:
                # 限制手写行弧的振幅，避免偏离纸上横线过远。
                arc = math.copysign(min(abs(arc), self.layout["leading_pt"] * 0.08), arc)

        # 收集手写标注范围
        mark_spans: dict[int, list] = {}
        for x, u in zip(xs, units):
            t = (x + u.box.width * 0.5) / max(1.0, total_w)
            dy_arc = arc * 4.0 * t * (1.0 - t)
            px = x_offset + x
            py = baseline - u.box.baseline + dy_arc
            placed = u.box.shifted(px, py)
            line_box.shapes.extend(placed.shapes)
            line_box.records.extend(placed.records)
            if u.mark_id is not None and u.mark_kind is not None:
                b = u.bounds
                ux0, uy0, ux1, uy1 = px + b[0], py + b[1], px + b[2], py + b[3]
                if u.mark_id not in mark_spans:
                    mark_spans[u.mark_id] = [u.mark_kind, ux0, uy0, ux1, uy1, baseline + dy_arc]
                else:
                    span = mark_spans[u.mark_id]
                    span[1] = min(span[1], ux0)
                    span[2] = min(span[2], uy0)
                    span[3] = max(span[3], ux1)
                    span[4] = max(span[4], uy1)
                    span[5] = max(span[5], baseline + dy_arc)

        for mid, (mkind, mx0, my0, mx1, my1, mbase) in mark_spans.items():
            mseed = stable_seed(self.seed, "ff-mark", row_key, mid)
            if mkind == "underline":
                line_box.shapes.extend(_hand_underline_shapes(mx0, mx1, mbase, size, mseed, double=False))
            elif mkind == "double_underline":
                line_box.shapes.extend(_hand_underline_shapes(mx0, mx1, mbase, size, mseed, double=True))
            elif mkind == "circle":
                line_box.shapes.extend(_hand_circle_shapes(mx0, my0, mx1, my1, size, mseed))

        return line_box

    def _apply_row_transform(self, box: Box, kind: str, angle: float, tweak: dict | None) -> Box:
        """依次施加旋转与矢量等比缩放（独立公式按中心缩放，正文行按左沿缩放）。"""
        extra_rot = tweak["rotate_deg"] if tweak else 0.0
        scale = tweak["scale"] if tweak else 1.0
        rotated = _rotate_box(box, angle + extra_rot)
        if abs(scale - 1.0) < 1e-6 or not rotated.shapes:
            return rotated
        bx0, by0, bx1, by1 = _bounds(rotated, self.weight)
        anchor_x = (bx0 + bx1) * 0.5 if kind in ("display", "figure") else bx0
        anchor_y = (by0 + by1) * 0.5 if kind in ("display", "figure") else rotated.baseline
        return _scale_box(rotated, scale, anchor_x=anchor_x, anchor_y=anchor_y)

    def _compose_line_box(self, kind, units, size, row_key, tweak: dict | None = None):
        if kind == "figure":
            angle = 0.0
        else:
            angle = self._next_lean_deg() * (1. if kind in ("text", "final", "heading") else .35)
        if self.layout["snap_to_lines"] and kind not in ("display", "figure"):
            angle = max(-1.2, min(1.2, angle))
        extra_spacing = tweak["letter_spacing_em"] if tweak else 0.0
        strike = self.opts["strikethrough"]
        if (kind in ("text", "final") and self.natural and strike["enabled"] and strike["rate"]
                and self._strike_count < strike["max_per_region"]):
            rng = random.Random(stable_seed(self.seed, "ff-strike", row_key))
            trial = units.copy()
            previous = self._previous_strike
            count = 0
            visible = False
            for idx, correct in enumerate(units):
                eligible = visible and _han(correct.text) and not correct.text.isnumeric() and correct.mark_id is None
                visible |= bool(correct.box.shapes)
                if not eligible or rng.random() >= strike["rate"] or not self.ink.raw(correct.text):
                    continue
                choices = [c for c in self._wrong_letters if c != correct.text]
                if not choices:
                    continue
                wrong = self.ink.run(rng.choice(choices), size, rng.randrange(2**32), self.natural)
                tone = rng.uniform(.07, .11)
                for shape in wrong.shapes:
                    shape.ink_delta = tone
                style = resolve_strike_style(strike["style"], rng, previous)
                bounds = _bounds(wrong, self.weight)
                wrong.shapes.extend(build_strikethrough_shapes(*bounds, size, rng, style, self.natural))
                combined = hpack([wrong, correct.box], size * .10)
                trial[idx] = replace(correct, box=combined, bounds=_bounds(combined, self.weight))
                if self._positions(trial, size, kind == "final", extra_spacing_em=extra_spacing)[1] > self.usable_width:
                    trial[idx] = correct
                    continue
                previous = style
                count += 1
                if self._strike_count + count >= strike["max_per_region"]:
                    break
            if count:
                box = self._apply_row_transform(self._line_ink(kind, trial, size, row_key, extra_spacing), kind, angle, tweak)
                left, _, right, _ = _bounds(box, self.weight)
                # 行首缓漂、旋转和笔宽都可能超出字盒，仅接受真实墨迹放得下的划改。
                if left >= -2.5 and right <= self.usable_width:
                    self._strike_count += count
                    self._previous_strike = previous
                    return box, angle
        return self._apply_row_transform(self._line_ink(kind, units, size, row_key, extra_spacing), kind, angle, tweak), angle

    def _single_line_ratio(self, top: float, bottom: float) -> float:
        """计算相对基线的墨迹高度在单行安全区中可容纳的比例。"""
        leading = self.layout["leading_pt"]
        return leading / max(leading, -top / 0.86, bottom / 0.48, (bottom - top) / 1.15)

    def _fit_inline_formula(self, unit: _FUnit) -> _FUnit:
        """轻缩过高的行内公式，保留同一行中文字和标点的原字号。"""
        baseline = unit.box.baseline
        ratio = self._single_line_ratio(unit.bounds[1] - baseline, unit.bounds[3] - baseline)
        if ratio < 1.0:
            box = _scale_box(unit.box, max(0.78, ratio))
            return replace(unit, box=box, bounds=_bounds(box, self.weight))
        return unit

    def _figure_unit(self, bkind: str, blk: dict, block_key: str) -> _FUnit:
        """将 handchart / handtable 代码块渲染为高清透明手绘插图并封装为可分页矢量盒。"""
        spec = dict(blk["spec"])
        target_w = min(self.usable_width, float(spec.get("width_pt", self.usable_width * 0.92)))
        spec["width_pt"] = target_w
        if bkind == "handchart" and float(spec.get("width_pt", 0)) > 0:
            ratio = float(blk["spec"].get("height_pt", target_w * 0.66)) / max(1.0, float(blk["spec"].get("width_pt", target_w)))
            spec["height_pt"] = max(120.0, min(560.0, round(target_w * ratio, 2)))
        eff_ink_color = None if blk.get("explicit_color") else self.opts.get("ink_color", "ink-black")
        eff_seed = None if blk.get("explicit_seed") else int(stable_seed(self.seed, "ff-figure", block_key) % (2**31 - 1))
        body_font_path = getattr(self.ink, "path", None)
        math_font_path = getattr(getattr(self.ink, "math_ink", None), "path", None)
        if bkind == "handchart":
            rendered = hand_chart.render_hand_chart(
                spec, ink_color=eff_ink_color, seed=eff_seed, font_path=body_font_path, math_font_path=math_font_path,
            )
        else:
            rendered = hand_chart.render_hand_table(
                spec, ink_color=eff_ink_color, seed=eff_seed, font_path=body_font_path, math_font_path=math_font_path,
            )
        disp_w = min(self.usable_width, float(rendered.width_pt))
        disp_h = disp_w * (rendered.height_px / max(1, rendered.width_px))
        quad = np.array([[0.0, 0.0], [disp_w, 0.0], [disp_w, disp_h], [0.0, disp_h]], dtype=float)
        box = Box(
            disp_w,
            disp_h,
            disp_h,
            [Shape([quad], image=rendered.image, preserve_color=True)],
            [{"source": f"hand-{bkind}", "width_px": rendered.width_px, "height_px": rendered.height_px}],
        )
        return self._unit(box, "")

    def _raw_lines(self, prob: dict, p_idx: int):
        text_sz = self.layout["text_size_pt"]
        math_sz = self.layout["math_size_pt"] * self.opts["glyph_style"]["math_size_ratio"]
        for b_idx, blk in enumerate(prob["blocks"]):
            bkind = blk["kind"]
            if bkind in ("handchart", "handtable"):
                self._group += 1
                u = self._figure_unit(bkind, blk, f"p{p_idx}-b{b_idx}")
                row_id = f"p{p_idx}-b{b_idx}-r0"
                prefix = "手绘图表" if bkind == "handchart" else "手绘实验表"
                spec = blk["spec"]
                title_txt = (
                    spec.get("title")
                    or (f"{spec.get('y_label', '')}-{spec.get('x_label', '')}" if bkind == "handchart" else " · ".join(spec.get("headers", [])[:3]))
                )
                label = f"{prefix}：{title_txt[:18]}" if title_txt else prefix
                yield row_id, b_idx, 0, "figure", [u], text_sz, b_idx > 0, label
                continue
            if bkind == "table":
                self._group += 1
                compiled_tbl = compile_table_layout(self, blk, f"p{p_idx}-b{b_idx}")
                row_id = f"p{p_idx}-b{b_idx}-r0"
                hdr_txt = " | ".join(blk.get("raw_headers", [])[:3])
                yield row_id, b_idx, 0, "table", compiled_tbl, self.layout["text_size_pt"], b_idx > 0, f"三线表：{hdr_txt[:18]}"
                continue
            if bkind == "math":
                self._group += 1
                u = self._formula(blk["math"], math_sz)
                row_id = f"p{p_idx}-b{b_idx}-r0"
                yield row_id, b_idx, 0, "display", [u], math_sz, b_idx > 0, _short_label("display", [u], blk.get("raw", ""))
                continue

            units: list[_FUnit] = []
            sz = text_sz * 1.04 if bkind == "heading" else text_sz
            segments = blk["segments"]
            if not self.layout["enable_marks"]:
                # 合并相邻正文，让关闭标注后的字距、分词和随机种子与纯正文一致。
                segments = []
                pieces = []
                for seg in blk["segments"]:
                    if seg["kind"] == "text":
                        pieces.append(seg["text"])
                    else:
                        if pieces:
                            segments.append({"kind": "text", "text": "".join(pieces)})
                            pieces.clear()
                        segments.append(seg)
                if pieces:
                    segments.append({"kind": "text", "text": "".join(pieces)})
            for seg in segments:
                if seg["kind"] in ("inline_math", "display_math"):
                    self._group += 1
                    unit = self._formula(seg["math"], math_sz)
                    if self.layout["snap_to_lines"]:
                        unit = self._fit_inline_formula(unit)
                    units.append(unit)
                else:
                    mark_kind = seg.get("mark")
                    mark_id = None
                    if mark_kind is not None:
                        self._mark_seq += 1
                        mark_id = self._mark_seq
                    for token in _TOKEN_RE.findall(seg["text"]):
                        self._group += 1
                        pieces = token if _han(token[0]) or len(token) * sz > self.usable_width else [token]
                        for i, piece in enumerate(pieces):
                            unit = self._text_unit(piece, sz, i, mark_id, mark_kind)
                            if (piece in CLOSING and units and units[-1].mark_id == unit.mark_id
                                    and units[-1].box.width + unit.box.width + sz * 0.035 <= self.usable_width):
                                prev = units[-1]
                                combined = hpack([prev.box, unit.box], sz * 0.035)
                                units[-1] = replace(prev, box=combined, bounds=_bounds(combined, self.weight))
                            else:
                                units.append(unit)

            # 自动折行
            line: list[_FUnit] = []
            used = 0.0
            first_of_block = b_idx > 0
            line_in_block = 0
            for u in units:
                g = self._gap(line[-1], u, sz) if line else 0.0
                if line and used + g + u.box.width > self.usable_width:
                    kind = "heading" if bkind == "heading" else "text"
                    row_id = f"p{p_idx}-b{b_idx}-r{line_in_block}"
                    yield row_id, b_idx, line_in_block, kind, line, sz, first_of_block, _short_label(kind, line)
                    line_in_block += 1
                    first_of_block = False
                    line, used, g = [], 0.0, 0.0
                line.append(u)
                used += g + u.box.width
            if line:
                if bkind != "heading" and len(line) > 1 and self._positions(line, sz, final=True)[1] > self.usable_width:
                    row_id = f"p{p_idx}-b{b_idx}-r{line_in_block}"
                    yield row_id, b_idx, line_in_block, "text", line[:-1], sz, first_of_block, _short_label("text", line[:-1])
                    line_in_block += 1
                    first_of_block = False
                    line = line[-1:]
                kind = "heading" if bkind == "heading" else "final"
                row_id = f"p{p_idx}-b{b_idx}-r{line_in_block}"
                yield row_id, b_idx, line_in_block, kind, line, sz, first_of_block, _short_label(kind, line)

    def _layout_problem(self, prob: dict, p_idx: int):
        """逐行产出墨迹，支持公式对称间距与每行局部流式/自由微调。"""
        leading = self.layout["leading_pt"]
        para_gap = self.layout["paragraph_gap_pt"]
        min_gap = self.layout["min_ink_gap_pt"]
        formula_top = self.layout["formula_gap_top_pt"]
        formula_bottom = self.layout["formula_gap_bottom_pt"]
        self._strike_count = 0
        self._previous_strike = None
        if self.opts["strikethrough"]["enabled"]:
            letters = dict.fromkeys(ch for block in prob["blocks"] for seg in block.get("segments", [])
                                    for ch in seg.get("text", "") if _han(ch) and not ch.isnumeric())
            self._wrong_letters = [ch for ch in letters if self.ink.raw(ch)]
            if len(self._wrong_letters) < 2:
                self._wrong_letters.extend(ch for ch in "大小多少左右日月" if self.ink.raw(ch))
        cursor_y = 0.0
        prev_bottom = -1e9
        prev_kind: str | None = None
        for r_idx, (row_id, b_idx, row_in_blk, rkind, units, sz, has_para_gap, label) in enumerate(self._raw_lines(prob, p_idx)):
            if self.layout["snap_to_lines"]:
                yield self._build_grid_row(prob["id"], p_idx, row_id, b_idx, row_in_blk, r_idx,
                                           rkind, units, sz, has_para_gap, label)
                continue
            if rkind == "table":
                compiled_tbl: CompiledTable = units
                tweak = self.tweaks.get(row_id)
                gap_before = tweak["gap_before_pt"] if tweak else 0.0
                dx_pt = tweak["dx_pt"] if tweak else 0.0
                dy_pt = tweak["dy_pt"] if tweak else 0.0
                top_gap = self.layout["formula_gap_top_pt"]
                flow_y = (0.0 if r_idx == 0 else prev_bottom + top_gap) + gap_before
                # 表元本身先按整表试算占用区间；若在 _pages 拆分会基于实际切片重新封框
                yield {
                    "id": row_id,
                    "problem_id": prob["id"],
                    "problem_index": p_idx,
                    "block_index": b_idx,
                    "row_index": row_in_blk,
                    "display_row_no": r_idx + 1,
                    "kind": "table",
                    "label": label,
                    "compiled_table": compiled_tbl,
                    "y": flow_y,
                    "dx": dx_pt,
                    "dy": dy_pt,
                    "tweak": tweak,
                    "tweaked": tweak is not None,
                    "prev_bottom": prev_bottom,
                    "top_gap": top_gap,
                }
                # 占位估算底边，供后续正文段间距参考（单表后续块间距）
                full_box = compose_table_slice(compiled_tbl, list(range(len(compiled_tbl.data_rows))), slice_tag=f"{row_id}-est")
                _, by0, _, by1 = _bounds(full_box, self.weight)
                cursor_y = flow_y - by0
                prev_bottom = flow_y + (by1 - by0)
                prev_kind = "display"
                continue
            row_key = f"p{p_idx}-r{r_idx}"
            tweak = self.tweaks.get(row_id)
            gap_before = tweak["gap_before_pt"] if tweak else 0.0
            dx_pt = tweak["dx_pt"] if tweak else 0.0
            dy_pt = tweak["dy_pt"] if tweak else 0.0
            box, angle = self._compose_line_box(rkind, units, sz, row_key, tweak)
            bx0, by0, bx1, by1 = _bounds(box, self.weight)
            if r_idx == 0:
                flow_y = max(0.0, -by0) + gap_before
            elif rkind in ("display", "figure"):
                # 独立公式与手绘插图以上一行真实墨迹底边为基准留出对称净距，避免上方出现整行空洞。
                flow_y = prev_bottom + formula_top - by0 + gap_before
            elif prev_kind in ("display", "figure"):
                flow_y = prev_bottom + formula_bottom - by0 + gap_before
            else:
                extra = para_gap if has_para_gap else 0.0
                step_y = cursor_y + leading + extra
                # 防碰行：默认排版确保新行真实墨迹顶部在上一行底部下方至少 min_gap；用户显式负调 gap_before 时允许收紧。
                safe_y = prev_bottom + min_gap - by0
                flow_y = max(step_y, safe_y) + gap_before
            cursor_y = flow_y
            prev_bottom = flow_y + by1
            prev_kind = rkind
            yield {
                "id": row_id,
                "problem_id": prob["id"],
                "problem_index": p_idx,
                "block_index": b_idx,
                "row_index": row_in_blk,
                "display_row_no": r_idx + 1,
                "kind": rkind,
                "label": label,
                "box": box,
                "bounds": (bx0, by0, bx1, by1),
                "y": flow_y,
                "dx": dx_pt,
                "dy": dy_pt,
                "tweaked": tweak is not None,
                "ink_top": flow_y + by0,
                "ink_bottom": flow_y + by1,
            }

    def _build_grid_row(self, problem_id, p_idx, row_id, b_idx, row_in_blk, r_idx,
                        kind, units, size, paragraph_start, label) -> dict:
        """构造供网格分页的字盒及行标识，推迟到目标页确定后再定位。"""
        tweak = self.tweaks.get(row_id)
        row = {
            "id": row_id,
            "problem_id": problem_id,
            "problem_index": p_idx,
            "block_index": b_idx,
            "row_index": row_in_blk,
            "display_row_no": r_idx + 1,
            "kind": kind,
            "label": label,
            "dx": tweak["dx_pt"] if tweak else 0.0,
            "dy": tweak["dy_pt"] if tweak else 0.0,
            "gap_before": tweak["gap_before_pt"] if tweak else 0.0,
            "paragraph_start": paragraph_start,
            "tweaked": tweak is not None,
        }
        if kind == "table":
            return dict(row, compiled_table=units, tweak=tweak)
        box, _ = self._compose_line_box(kind, units, size, f"p{p_idx}-r{r_idx}", tweak)
        return dict(row, box=box, bounds=_bounds(box, self.weight))

    def _build_header_box(self, page_no: int) -> tuple[Box | None, float]:
        """组合身份栏各字段，并在当前纸幅的可写区域内居中。"""
        placement = self.layout["header_placement"]
        if placement == "hide" or (placement == "first_line" and page_no != 1):
            return None, 0.0
        text = self.doc.get("header", "").strip()
        if not text:
            return None, 0.0
        size = min(15.5, self.layout["text_size_pt"] * 0.96)
        fields = [f.strip() for f in re.split(r"\s{2,}|\|", text) if f.strip()]
        if not fields:
            return None, 0.0
        field_boxes = []
        for idx, field in enumerate(fields):
            box = self.ink.run(field, size, stable_seed(self.seed, "header", page_no, idx), self.natural, preview=True)
            self.missing.update(r["char"] for r in box.records if r.get("source") == "MISSING_PREVIEW")
            field_boxes.append(box)
        rng = np.random.default_rng(stable_seed(self.seed, "header-gap", page_no))
        baseline = max(b.baseline for b in field_boxes)
        below = max(b.height - b.baseline for b in field_boxes)
        x = 0.0
        combined = Box(0.0, baseline + below, baseline)
        for idx, fb in enumerate(field_boxes):
            placed = fb.shifted(x, baseline - fb.baseline)
            combined.shapes.extend(placed.shapes)
            combined.records.extend(placed.records)
            x += fb.width
            if idx < len(field_boxes) - 1:
                x += 22.0 + float(rng.uniform(-5.0, 5.0)) * self.strength
        combined.width = x
        bx0, _, bx1, _ = _bounds(combined, self.weight)
        ink_w = max(0.0, bx1 - bx0)
        if ink_w > self.usable_width:
            raise ValueError("身份栏超过页面宽度，请缩短字段")
        drift = float(rng.uniform(-8.0, 8.0)) * self.strength
        pw = self.layout["page_width_pt"]
        if abs(self.margin_left - self.margin_right) < 1e-6:
            origin_x = (pw - ink_w) * 0.5 - bx0 + drift
            left_limit = self.margin_left
        else:
            origin_x = self.margin_left + (self.usable_width - ink_w) * 0.5 - bx0 + drift
            left_limit = self.margin_left - bx0
        origin_x = max(left_limit, min(origin_x, pw - self.margin_right - ink_w - bx0))
        return combined, origin_x

    def _scale_oversized_row(self, row: dict, available: float, page_no: int) -> None:
        """按实际承载该行的页面高度缩放超高墨迹。"""
        row_h = row["ink_bottom"] - row["ink_top"]
        if row_h <= available or row_h <= 1e-6:
            return
        factor = (available * 0.94) / row_h
        bx0, by0, bx1, by1 = row["bounds"]
        scaled = _scale_box(row["box"], factor, anchor_x=(bx0 + bx1) * 0.5, anchor_y=by0)
        sb = _bounds(scaled, self.weight)
        row["box"] = scaled
        row["bounds"] = sb
        row["ink_top"] = row["y"] + sb[1]
        row["ink_bottom"] = row["y"] + sb[3]
        self._runtime_warnings.append({
            "id": f"freeform-autoscale-{row['id']}",
            "page": page_no,
            "status": "AUTO_SCALED",
            "problem_id": row["problem_id"],
            "message": f"题目「{row['problem_id']}」第 {row['display_row_no']} 行高度超过单页可用空间，已自动等比缩放至 {factor:.2f} 倍以完整排版",
        })

    def _build_table_row_entry(self, row: dict, row_indices: list[int], tag: str, y_base: float) -> dict:
        tbl: CompiledTable = row["compiled_table"]
        tbox = compose_table_slice(tbl, row_indices, slice_tag=tag)
        slice_id = f"{row['id']}-{tag}" if tag != "full" else row["id"]
        slice_tweak = self.tweaks.get(slice_id) if tag != "full" else None
        tweak = slice_tweak if slice_tweak is not None else row.get("tweak")
        if tweak:
            tbox = self._apply_row_transform(tbox, "display", 0.0, tweak)
        tb = _bounds(tbox, self.weight)
        center_dx = max(0.0, (self.usable_width - (tb[2] - tb[0])) * 0.5 - tb[0])
        dx_pt = slice_tweak["dx_pt"] if slice_tweak is not None else row["dx"]
        dy_pt = slice_tweak["dy_pt"] if slice_tweak is not None else row["dy"]
        dx = center_dx + dx_pt
        return {
            "id": slice_id,
            "problem_id": row["problem_id"],
            "problem_index": row["problem_index"],
            "block_index": row["block_index"],
            "row_index": row["row_index"],
            "display_row_no": row["display_row_no"],
            "kind": "table",
            "label": row["label"],
            "box": tbox,
            "bounds": tb,
            "y": y_base,
            "dx": dx,
            "dy": dy_pt,
            "tweaked": (slice_tweak is not None) or row["tweaked"],
            "ink_top": y_base + tb[1],
            "ink_bottom": y_base + tb[3],
        }

    def _page_top(self, page_no: int) -> float:
        """返回指定页正文的起始位置，避开身份栏。"""
        top = self.layout["first_page_margin_top_pt" if page_no == 1 else "margin_top_pt"]
        return top + _header_space(self.layout, bool(self.doc["header"]), page_no)

    def _page_available(self, page_no: int) -> float:
        """返回指定页扣除抬头、身份栏及底边距后的高度。"""
        return self.layout["page_height_pt"] - self.layout["margin_bottom_pt"] - self._page_top(page_no)

    def _grid_baseline(self, page_no: int, index: int) -> float:
        """以本页起点直接计算目标基线，避免行间和页间累计误差。"""
        return (self._page_top(page_no) + self.layout["text_size_pt"] * 0.85
                + index * self.layout["leading_pt"] - self.layout["baseline_offset_pt"])

    def _grid_block_padding(self) -> float:
        """把公式上下间距折算为独立块的最小留白。"""
        gaps = max(0.0, self.layout["formula_gap_top_pt"]) + max(0.0, self.layout["formula_gap_bottom_pt"])
        return max(2.0, min(self.layout["leading_pt"] * 0.45, gaps * 0.35))

    def _grid_block_y(self, box: Box, slot_top: float, slot_bottom: float,
                      by0: float, by1: float, first_rule: float) -> float:
        """在候选落位中优先选取纸线与长水平笔画重合最少的位置。"""
        leading = self.layout["leading_pt"]
        rest = max(0.0, slot_bottom - slot_top - (by1 - by0))
        center = slot_top - by0 + rest * 0.5
        search = min(rest * 0.5, leading * 0.28)
        if search < 1e-6 or not box.shapes:
            return center
        offsets = np.linspace(-search, search, 25)
        # 用轮廓外包络近似墨迹密度，长而薄的分数线、等号和表线权重更高。
        bands = []
        for shape in box.shapes:
            radius = max(shape.stroke, shape.outline_width) * self.weight * 0.5
            for contour in shape.contours:
                x0, y0 = contour.min(axis=0) - radius
                x1, y1 = contour.max(axis=0) + radius
                width, height = x1 - x0, y1 - y0
                bands.append((y0, y1, width * (1.0 + min(12.0, width / max(height, 0.4)))))
        lows, highs, weights = np.asarray(bands).T
        # 逐条纸线累计重合量，同时为纸线自身的宽度留出余量。
        costs = np.zeros_like(offsets)
        for index in range(math.ceil((slot_top - first_rule - 0.45) / leading),
                           math.floor((slot_bottom - first_rule + 0.45) / leading) + 1):
            relative = first_rule + index * leading - center - offsets[:, None]
            overlap = np.minimum(highs, relative + 0.45) - np.maximum(lows, relative - 0.45)
            costs += np.maximum(0.0, overlap) @ weights
        best = min(range(len(offsets)), key=lambda i: (costs[i], abs(offsets[i])))
        return center + float(offsets[best])

    def _grid_place(self, row: dict, page_no: int, cursor: _GridCursor) -> tuple[dict, _GridCursor, bool]:
        """按整数网格试排单个正文行或墨迹块，并标记当前页能否容纳。"""
        leading = self.layout["leading_pt"]
        text_size = self.layout["text_size_pt"]
        bottom = self.layout["page_height_pt"] - self.layout["margin_bottom_pt"]
        box = row["box"]
        _, by0, _, by1 = row["bounds"]
        index = cursor.index
        if index and row["paragraph_start"]:
            index += round(self.layout["paragraph_gap_pt"] / leading)
        shift = cursor.shift + row["gap_before"]
        baseline = self._grid_baseline(page_no, index) + shift
        safe_top = 0.0
        if cursor.ink_bottom is not None:
            # 负的段前微调允许主动收紧原有墨迹间距。
            safe_top = cursor.ink_bottom + self.layout["min_ink_gap_pt"] + min(0.0, row["gap_before"])

        if row["kind"] in ("display", "table", "figure"):
            ink_h = by1 - by0
            span = max(1, math.ceil((ink_h + self._grid_block_padding()) / leading))
            y = baseline - box.baseline
            if span >= 2:
                first_rule = self._grid_baseline(page_no, index) + self.layout["baseline_offset_pt"]
                top_edge = first_rule - leading + 0.6 if index else self._page_top(page_no)
                slot_top = max(safe_top, top_edge + shift)
                # 下一个正文位置必须留得下字面上方的笔画，必要时多留一整格。
                span = max(span, math.ceil((slot_top + ink_h - baseline + text_size * 0.88) / leading))
                slot_bottom = baseline + span * leading - text_size * 0.88
                if max(slot_top + ink_h, baseline + (span - 1) * leading) <= bottom:
                    slot_bottom = min(slot_bottom, bottom)
                    y = self._grid_block_y(box, slot_top, slot_bottom, by0, by1, first_rule)
                else:
                    y = slot_top - by0
        else:
            ratio = self._single_line_ratio(by0 - box.baseline, by1 - box.baseline)
            span = 1 if ratio >= 1.0 else 2
            y = baseline - box.baseline
            if span == 2:
                # 双行公式优先使用本格基线，过高的上半部使用占用区内第二条基线。
                previous_rule = baseline - shift + self.layout["baseline_offset_pt"] - leading
                has_prev_header = bool(self.doc["header"]) and (
                    self.layout["header_placement"] == "above"
                    or (self.layout["header_placement"] == "first_line" and page_no == 1)
                )
                top_edge = previous_rule + 0.6 if index or has_prev_header else self._page_top(page_no)
                if y + by0 < max(safe_top, top_edge + min(0.0, shift)):
                    y += leading

        if y + by0 < safe_top - 1e-6 and (cursor.ink_bottom is not None or not row["gap_before"]):
            # 密集字号或连续高公式仍需避让，额外距离也以整格计入。
            extra = math.ceil((safe_top - y - by0) / leading)
            index += extra
            baseline += extra * leading
            y += extra * leading
        ink_top, ink_bottom = y + by0, y + by1
        next_cursor = _GridCursor(index + span, shift, ink_bottom)
        fits = max(ink_bottom, baseline + (span - 1) * leading) <= bottom + 1e-6
        return dict(row, y=y, ink_top=ink_top, ink_bottom=ink_bottom), next_cursor, fits

    def _grid_table_slice(self, row: dict, start: int, end: int, tag: str) -> dict:
        """用原有三线表组装器生成带重复表头的网格分页字盒。"""
        entry = self._build_table_row_entry(row, list(range(start, end)), tag, 0.0)
        slice_tweak = self.tweaks.get(entry["id"]) if tag != "full" else None
        gap_before = slice_tweak["gap_before_pt"] if slice_tweak is not None else (row["gap_before"] if start == 0 else 0.0)
        return dict(entry, paragraph_start=row["paragraph_start"] and start == 0, gap_before=gap_before)

    def _grid_scale_to_page(self, row: dict, page_no: int) -> dict:
        """将空白页仍容不下的公式或表格切片缩到当前纸幅。"""
        # 页级缩放沿用原有告警，保留最小的网格上下留白。
        leading = self.layout["leading_pt"]
        text_size = self.layout["text_size_pt"]
        baseline = self._grid_baseline(page_no, 0)
        bottom = self.layout["page_height_pt"] - self.layout["margin_bottom_pt"]
        _, by0, _, by1 = row["bounds"]
        ink_h = by1 - by0
        if row["kind"] in ("display", "table", "figure"):
            rows = math.floor((bottom - baseline) / leading) + 1
            limit = min(bottom - self._page_top(page_no), rows * leading - self._grid_block_padding(),
                        baseline + rows * leading - text_size * 0.88 - self._page_top(page_no))
        else:
            # 极高的行内公式仍以字盒基线缩放后的相对位置为准。
            ratio = self._single_line_ratio(by0 - row["box"].baseline, by1 - row["box"].baseline)
            limit = ink_h * ratio
        scaled = dict(row, y=0.0, ink_top=by0, ink_bottom=by1)
        self._scale_oversized_row(scaled, max(1.0, min(limit, ink_h * 0.99)), page_no)
        return scaled

    def _grid_table_part(self, row: dict, start: int, end: int, tag: str, page_no: int,
                         cursor: _GridCursor) -> tuple[dict, _GridCursor, int] | None:
        """按网格剩余空间寻找能容纳的最大表格切片。"""
        low, high = min(start + 1, end), end
        middle = low
        growing = True
        best = None
        while low <= high:
            entry = self._grid_table_slice(row, start, middle, tag)
            placed, after, fits = self._grid_place(entry, page_no, cursor)
            if fits:
                best = placed, after, middle
                low = middle + 1
            else:
                high = middle - 1
                growing = False
            # 先逐倍扩大探测范围，续页无需反复封装剩余的整张长表。
            middle = min(high, start + 2 * (middle - start)) if growing else (low + high) // 2
        return best

    def _grid_pages(self):
        """整题试排后再按页交付，超长题和三线表按当前页的网格续排。"""
        leading = self.layout["leading_pt"]
        problem_gap = round(self.layout["problem_gap_pt"] / leading)
        page_no = 1
        entries = []
        cursor = _GridCursor()

        def flush_page():
            """交付现有页并重锚下一页，清空前页的段距和流式微调。"""
            nonlocal entries, cursor, page_no
            out = entries
            entries = []
            cursor = _GridCursor()
            page_no += 1
            return out

        def try_problem(rows, target_page, start):
            """在指定页试排整题，试排失败时保留原先的分页位置。"""
            placed_rows = []
            for row in rows:
                placed, start, fits = self._grid_place(row, target_page, start)
                if not fits:
                    return None
                placed_rows.append(placed)
            return placed_rows, start

        for p_idx, problem in enumerate(self.doc["problems"]):
            rows = list(self._layout_problem(problem, p_idx))
            full_rows = [self._grid_table_slice(row, 0, len(row["compiled_table"].data_rows), "full")
                         if row["kind"] == "table" else row for row in rows]
            trial = try_problem(full_rows, page_no, cursor)
            if trial is None and entries:
                on_next = try_problem(full_rows, page_no + 1, _GridCursor())
                # 优先保留整题；普通超长题也先从一张新页开始写。
                if on_next is not None or all(row["kind"] != "table" for row in rows):
                    yield flush_page()
                    trial = on_next
            if trial is not None:
                chunk, cursor = trial
                entries.append((problem["id"], chunk, 0.0))
                cursor = replace(cursor, index=cursor.index + problem_gap)
                continue

            chunk = []
            for row, full in zip(rows, full_rows):
                is_table = row["kind"] == "table"
                total = len(row["compiled_table"].data_rows) if is_table else 0
                start, part_no = 0, 1
                while True:
                    tag = f"p{part_no}"
                    entry = full
                    fits = False
                    if not start:
                        placed, after, fits = self._grid_place(entry, page_no, cursor)
                    end = total
                    carried = None
                    move_table = False
                    lead_to_carry = None
                    if (is_table and not fits and chunk and (entries or len(chunk) > 1)
                            and (chunk[-1]["kind"] == "heading" or chunk[-1]["label"].endswith((":", "：")))):
                        lead, lead_cursor, lead_fits = self._grid_place(chunk[-1], page_no + 1, _GridCursor())
                        if lead_fits:
                            lead_to_carry = lead, lead_cursor
                    if is_table and not fits and not start and cursor.index:
                        # 表题和整表能在空白续页容纳时保留完整表格。
                        if entries or len(chunk) > int(lead_to_carry is not None):
                            next_cursor = lead_to_carry[1] if lead_to_carry else _GridCursor()
                            move_table = self._grid_place(full, page_no + 1, next_cursor)[2]
                            if move_table:
                                carried = lead_to_carry
                    if is_table and not fits and not move_table:
                        part = self._grid_table_part(row, start, total, tag, page_no, cursor)
                        if part is not None:
                            placed, after, end = part
                            fits = True
                        else:
                            end = min(start + 1, total)
                            entry = self._grid_table_slice(row, start, end, tag)

                    if not fits and cursor.index:
                        # 题头或以冒号收尾的表题能和表头、首个数据行一起移页时保持它们相邻。
                        if lead_to_carry and not move_table and self._grid_place(entry, page_no + 1, lead_to_carry[1])[2]:
                            carried = lead_to_carry
                        if carried is not None:
                            chunk.pop()
                        continued = bool(chunk or start)
                        if chunk:
                            entries.append((problem["id"], chunk, 0.0))
                        yield flush_page()
                        chunk = []
                        if carried is not None:
                            lead, cursor = carried
                            chunk.append(lead)
                        if continued:
                            self._warn_grid_continuation(row, page_no, start)
                        continue

                    if not fits:
                        scaled = self._grid_scale_to_page(entry, page_no)
                        placed, after, fits = self._grid_place(scaled, page_no, cursor)
                        if not fits:
                            # 若负基线偏移或段前调整使首次缩放后仍压线，按实际超限幅度二次收紧以免静默越界。
                            sb0, sb1, sb2, sb3 = scaled["bounds"]
                            tight = _scale_box(scaled["box"], 0.86, anchor_x=(sb0 + sb2) * 0.5, anchor_y=sb1)
                            scaled["box"] = tight
                            scaled["bounds"] = _bounds(tight, self.weight)
                            placed, after, _ = self._grid_place(scaled, page_no, cursor)
                    chunk.append(placed)
                    cursor = after
                    if end == total:
                        break

                    # 本页已排到最后可容纳的数据行，续页从首格重复表头。
                    entries.append((problem["id"], chunk, 0.0))
                    yield flush_page()
                    chunk = []
                    start, part_no = end, part_no + 1
                    self._warn_grid_continuation(row, page_no, start)

            if chunk:
                entries.append((problem["id"], chunk, 0.0))
                cursor = replace(cursor, index=cursor.index + problem_gap)
        if entries:
            yield entries

    def _warn_grid_continuation(self, row: dict, page_no: int, table_start: int) -> None:
        """记录超长题续写或三线表重复表头的分页提示。"""
        if table_start:
            total = len(row["compiled_table"].data_rows)
            warning_id = f"freeform-tbl-cont-{row['id']}-p{page_no}"
            message = f"题目「{row['problem_id']}」三线表跨页续排，已在第 {page_no} 页自动重复表头（续第 {table_start + 1}~{total} 行）"
        else:
            warning_id = f"freeform-cont-{row['problem_id']}-p{page_no}"
            message = f"题目「{row['problem_id']}」内容超出单页高度，已在第 {page_no} 页自动智能续页"
        self._runtime_warnings.append({"id": warning_id, "page": page_no, "status": "PAGE_CONTINUATION",
                                       "problem_id": row["problem_id"], "message": message})

    def _pages(self):
        """整题优先分页，超长题目逐行续写，跨页表格重复表头。"""
        page_no = 1
        top = self._page_top(page_no)
        bottom = self.layout["page_height_pt"] - self.layout["margin_bottom_pt"]
        available = self._page_available(page_no)
        entries = []
        cursor = top

        def flush_page():
            """交付已排满的页，并立即切换到下一页的几何参数。"""
            nonlocal entries, cursor, page_no, top, available
            out = entries
            entries = []
            page_no += 1
            top = self._page_top(page_no)
            available = self._page_available(page_no)
            cursor = top
            return out

        for index, problem in enumerate(self.doc["problems"]):
            rows = list(self._layout_problem(problem, index))
            has_table = any(r["kind"] == "table" for r in rows)
            chunk = []

            def place_chunk():
                """把当前题的待排段落提交到本页，并移至下一题的起点。"""
                nonlocal chunk, cursor
                entries.append((problem["id"], chunk, cursor - chunk[0]["ink_top"]))
                cursor += chunk[-1]["ink_bottom"] - chunk[0]["ink_top"] + self.layout["problem_gap_pt"]
                chunk = []

            if not has_table:
                # 整题优先移到新页，在目标页确定之后再缩放单行。
                if entries and rows and cursor + rows[-1]["ink_bottom"] - rows[0]["ink_top"] > bottom:
                    yield flush_page()
                for row in rows:
                    if chunk and row["ink_bottom"] - chunk[0]["ink_top"] > bottom - cursor:
                        place_chunk()
                        yield flush_page()
                        self._runtime_warnings.append({
                            "id": f"freeform-cont-{problem['id']}-p{page_no}",
                            "page": page_no,
                            "status": "PAGE_CONTINUATION",
                            "problem_id": problem["id"],
                            "message": f"题目「{problem['id']}」内容超出单页高度，已在第 {page_no} 页自动智能续页",
                        })
                    self._scale_oversized_row(row, available, page_no)
                    chunk.append(row)
                if chunk:
                    place_chunk()
                continue

            # 含三线表题目：支持整表顺延分页、题头孤寡行保护与超大表按行自动续表
            prev_bottom_local = 0.0
            for row in rows:
                if row["kind"] != "table":
                    # 重新基于当前 chunk 末尾接续 y 坐标，避免跨表后间距脱节
                    if not chunk:
                        dy_delta = -row["bounds"][1] - row["y"]
                    else:
                        gap = self.layout["formula_gap_bottom_pt"] if chunk[-1]["kind"] == "table" else (
                            self.layout["formula_gap_top_pt"] if row["kind"] in ("display", "figure") else self.layout["leading_pt"]
                        )
                        target_y = max(chunk[-1]["y"] + gap, prev_bottom_local + self.layout["min_ink_gap_pt"] - row["bounds"][1])
                        dy_delta = target_y - row["y"]
                    if abs(dy_delta) > 1e-6:
                        row = dict(row)
                        row["y"] += dy_delta
                        row["ink_top"] += dy_delta
                        row["ink_bottom"] += dy_delta
                    used_h = (row["ink_bottom"] - chunk[0]["ink_top"]) if chunk else (row["ink_bottom"] - row["ink_top"])
                    if cursor + used_h > bottom:
                        # 能带走题头时整体移页，否则先提交已排好的段落。
                        if chunk and not (entries and len(chunk) == 1 and used_h <= self._page_available(page_no + 1)):
                            place_chunk()
                        if entries:
                            yield flush_page()
                    self._scale_oversized_row(row, available, page_no)
                    chunk.append(row)
                    prev_bottom_local = row["ink_bottom"]
                    continue

                # 处理三线表块
                tbl: CompiledTable = row["compiled_table"]
                all_indices = list(range(len(tbl.data_rows)))
                full_entry = self._build_table_row_entry(row, all_indices, "full", 0.0)
                full_h = full_entry["ink_bottom"] - full_entry["ink_top"]
                gap_tbl = row["top_gap"] if chunk else 0.0
                chunk_h = (chunk[-1]["ink_bottom"] - chunk[0]["ink_top"]) if chunk else 0.0
                needed_with_chunk = chunk_h + (gap_tbl if chunk else 0.0) + full_h

                if cursor + needed_with_chunk <= bottom:
                    y_base = (prev_bottom_local + gap_tbl - full_entry["bounds"][1]) if chunk else (-full_entry["bounds"][1])
                    placed_entry = self._build_table_row_entry(row, all_indices, "full", y_base)
                    chunk.append(placed_entry)
                    prev_bottom_local = placed_entry["ink_bottom"]
                    continue

                is_caption = len(chunk) >= 1 and chunk[-1]["label"].rstrip().endswith((":", "："))
                keep_lead = is_caption or (len(chunk) == 1 and chunk[0]["kind"] == "heading")
                lead_h = chunk[-1]["ink_bottom"] - chunk[-1]["ink_top"] if keep_lead else 0.0
                next_avail = self._page_available(page_no + 1)
                fits_alone_with_lead = full_h + (lead_h + gap_tbl if keep_lead else 0.0) <= next_avail
                # 有内容留在当前页时，让能完整容纳的表格连同表题一起移页。
                if fits_alone_with_lead and (entries or len(chunk) > int(keep_lead)):
                    lead = chunk.pop() if keep_lead else None
                    if chunk:
                        place_chunk()
                    yield flush_page()
                    if lead is not None:
                        chunk = [lead]
                        y_base = lead["ink_bottom"] + gap_tbl - full_entry["bounds"][1]
                    else:
                        y_base = -full_entry["bounds"][1]
                    placed_entry = self._build_table_row_entry(row, all_indices, "full", y_base)
                    chunk.append(placed_entry)
                    prev_bottom_local = placed_entry["ink_bottom"]
                    continue

                # 超大表（整表 > available）：按数据行边界切片续表
                total_rows = len(tbl.data_rows)
                start_idx = 0
                part_no = 0
                while start_idx < total_rows or (total_rows == 0 and part_no == 0):
                    part_no += 1
                    cur_used = (chunk[-1]["ink_bottom"] - chunk[0]["ink_top"]) if chunk else 0.0
                    cur_gap = row["top_gap"] if chunk else 0.0
                    rem_space = bottom - cursor - cur_used - cur_gap

                    # 若当前页剩余空间连表头 + 首行都放不下，或仅剩孤立题头且页已有前置内容，则先换页
                    probe_end = min(total_rows, start_idx + 1)
                    probe_entry = self._build_table_row_entry(row, list(range(start_idx, probe_end)), f"p{part_no}", 0.0)
                    probe_h = probe_entry["ink_bottom"] - probe_entry["ink_top"]
                    if probe_h > rem_space:
                        carry_heading = (entries and len(chunk) == 1 and chunk[0]["kind"] == "heading"
                                         and cur_used + cur_gap + probe_h <= self._page_available(page_no + 1))
                        if chunk and not carry_heading:
                            place_chunk()
                        if entries:
                            yield flush_page()
                        cur_used = (chunk[-1]["ink_bottom"] - chunk[0]["ink_top"]) if chunk else 0.0
                        cur_gap = row["top_gap"] if chunk else 0.0
                        rem_space = bottom - cursor - cur_used - cur_gap

                    # 找出当前可用空间内最多可容纳的数据行
                    best_end = min(total_rows, start_idx + 1)
                    for end_idx in range(start_idx + 1, total_rows + 1):
                        cand = self._build_table_row_entry(row, list(range(start_idx, end_idx)), f"p{part_no}", 0.0)
                        if cand["ink_bottom"] - cand["ink_top"] <= rem_space:
                            best_end = end_idx
                        else:
                            break

                    slice_indices = list(range(start_idx, best_end))
                    y_base = (prev_bottom_local + cur_gap - probe_entry["bounds"][1]) if chunk else (-probe_entry["bounds"][1])
                    slice_entry = self._build_table_row_entry(row, slice_indices, f"p{part_no}", y_base)
                    self._scale_oversized_row(slice_entry, rem_space, page_no)
                    chunk.append(slice_entry)
                    prev_bottom_local = slice_entry["ink_bottom"]

                    if best_end < total_rows:
                        place_chunk()
                        yield flush_page()
                        self._runtime_warnings.append({
                            "id": f"freeform-tbl-cont-{row['id']}-p{page_no}",
                            "page": page_no,
                            "status": "PAGE_CONTINUATION",
                            "problem_id": problem["id"],
                            "message": f"题目「{problem['id']}」三线表跨页续排，已在第 {page_no} 页自动重复表头（续第 {best_end + 1}~{total_rows} 行）",
                        })
                    start_idx = best_end
                    if total_rows == 0:
                        break

            if chunk:
                place_chunk()
        if entries:
            yield entries

    def paginate_and_render(self, *, preflight_only=False) -> tuple[bytes, dict]:
        """整题优先分页；输出每页矢量墨迹、真实越界预检与可交互元素包围盒清单。"""
        max_rows_per_page = math.ceil(self.layout["page_height_pt"] / self.layout["leading_pt"]) + 1
        if sum(len(p["blocks"]) for p in self.doc["problems"]) > MAX_PAGES * max_rows_per_page:
            raise ValueError(f"作业页数不得超过 {MAX_PAGES} 页，请拆分文档")
        stream = io.BytesIO()
        pw, ph = self.layout["page_width_pt"], self.layout["page_height_pt"]
        cv = None if preflight_only else canvas.Canvas(stream, pagesize=(pw, ph), invariant=1, pageCompression=1)
        color = self.opts["color"]
        page_summaries = []
        issues = []
        items = []
        pages = self._grid_pages() if self.layout["snap_to_lines"] else self._pages()
        for page_no, entries in enumerate(pages, 1):
            if page_no > MAX_PAGES:
                raise ValueError(f"作业页数不得超过 {MAX_PAGES} 页，请拆分文档")
            header_box, hx = self._build_header_box(page_no)
            if header_box is not None:
                hid = f"header-p{page_no}"
                htweak = self.tweaks.get(hid)
                hy = self.layout["first_page_margin_top_pt" if page_no == 1 else "margin_top_pt"] + 4.0
                if htweak:
                    header_box = self._apply_row_transform(header_box, "display", 0.0, htweak)
                    hx += htweak["dx_pt"]
                if self.layout["header_placement"] == "first_line":
                    # 第一条纸线由身份栏独占，正文网格从下一格开始。
                    hy = self._grid_baseline(page_no, -1) - header_box.baseline
                if htweak:
                    hy += htweak["dy_pt"] + htweak["gap_before_pt"]
                hbx0, hby0, hbx1, hby1 = _bounds(header_box, self.weight)
                abs_h = [hx + hbx0, hy + hby0, hx + hbx1, hy + hby1]
                if abs_h[0] < 0.0 or abs_h[2] > pw or abs_h[1] < 0.0 or abs_h[3] > ph:
                    issues.append(
                        {
                            "id": f"freeform-clip-{hid}",
                            "page": page_no,
                            "status": "CLIPPED",
                            "message": f"第 {page_no} 页身份栏超出纸面边界，请移回纸内或缩小比例",
                        }
                    )
                items.append(
                    {
                        "id": hid,
                        "page": page_no,
                        "kind": "header",
                        "problem_index": -1,
                        "block_index": -1,
                        "row_index": 0,
                        "label": _short_label("header", [], self.doc.get("header", "")),
                        "rect": [round(v, 2) for v in abs_h],
                        "tweaked": htweak is not None,
                    }
                )
                if cv is not None:
                    draw_box(cv, header_box, hx, hy, ph, color, self.weight)

            prob_ids = []
            line_count = 0
            for pid, lines, offset in entries:
                if pid not in prob_ids:
                    prob_ids.append(pid)
                for row in lines:
                    bx0, by0, bx1, by1 = row["bounds"]
                    draw_x = self.margin_left + row["dx"]
                    draw_y = offset + row["y"] + row["dy"]
                    abs_x0, abs_y0, abs_x1, abs_y1 = draw_x + bx0, draw_y + by0, draw_x + bx1, draw_y + by1
                    clipped = abs_x0 < 0.0 or abs_x1 > pw or abs_y0 < 0.0 or abs_y1 > ph
                    overhang = max(self.margin_left - abs_x0, abs_x1 - (pw - self.margin_right))
                    if clipped:
                        issues.append(
                            {
                                "id": f"freeform-clip-{row['id']}",
                                "page": page_no,
                                "status": "CLIPPED",
                                "message": f"题目「{row['problem_id']}」第 {row['display_row_no']} 行超出纸面边界，请调整位置或缩小比例",
                            }
                        )
                    elif (not row["tweaked"] and overhang > 2.5) or (
                        row["tweaked"] and (abs_x0 < self.margin_left * 0.4 or abs_x1 > pw - self.margin_right * 0.4)
                    ):
                        issues.append(
                            {
                                "id": f"freeform-width-{row['problem_index'] + 1}-{row['display_row_no']}",
                                "page": page_no,
                                "status": "OVERFLOW",
                                "message": f"题目「{row['problem_id']}」第 {row['display_row_no']} 行超出页边距 {max(0.0, overhang):.1f} pt，请拆分公式或减小字号",
                            }
                        )
                    items.append(
                        {
                            "id": row["id"],
                            "page": page_no,
                            "kind": row["kind"],
                            "problem_index": row["problem_index"],
                            "block_index": row["block_index"],
                            "row_index": row["row_index"],
                            "label": row["label"],
                            "rect": [round(abs_x0, 2), round(abs_y0, 2), round(abs_x1, 2), round(abs_y1, 2)],
                            "tweaked": row["tweaked"],
                        }
                    )
                    if cv is not None:
                        rng = np.random.default_rng(stable_seed(self.seed, "ink-tone", page_no, line_count))
                        tone = float(rng.uniform(-0.015, 0.020)) * self.strength
                        row_color = tuple(float(np.clip(c + tone, 0.0, 0.35)) for c in color)
                        draw_box(cv, row["box"], draw_x, draw_y, ph, row_color, self.weight)
                    line_count += 1
            page_summaries.append({"page": page_no, "problems": prob_ids, "line_count": line_count})
            if cv is not None:
                cv.showPage()
        if cv is not None:
            cv.save()

        missing_sorted = sorted(self.missing)
        if missing_sorted:
            issues.append(
                {
                    "id": "freeform-missing",
                    "page": 1,
                    "status": "MISSING_GLYPHS",
                    "message": "存在缺字：" + "".join(missing_sorted),
                    "missing_chars": missing_sorted,
                }
            )
        issues.extend(self._runtime_warnings)
        clipped_count = sum(issue["status"] == "CLIPPED" for issue in issues)
        overflow_warnings = [
            issue
            for issue in issues
            if issue["status"] in ("OVERFLOW", "CLIPPED", "AUTO_SCALED", "PAGE_CONTINUATION")
        ]
        preflight = {
            "ok": not missing_sorted and not clipped_count,
            "error_count": len(missing_sorted) + clipped_count,
            "warning_count": sum(issue["status"] in ("OVERFLOW", "AUTO_SCALED") for issue in issues),
            "missing_unique": missing_sorted,
            "page_count": len(page_summaries),
            "pages": page_summaries,
            "issues": issues,
            "overflow_warnings": overflow_warnings,
        }
        audit = {
            "mode": "freeform",
            "page_count": len(page_summaries),
            "pages": page_summaries,
            "items": items,
            "layout": self.layout,
            "header": self.doc.get("header", ""),
            "problem_count": len(self.doc["problems"]),
        }
        return stream.getvalue(), {"preflight": preflight, "audit": audit}


def preflight_freeform(
    markdown: str, ink: FontInk, options: dict, layout: dict | None = None, *, tweaks: dict | None = None, data_dir=None
) -> dict:
    """编译 Markdown+LaTeX 并试排全篇，返回缺字、页数与每页题号分布。"""
    doc = compile_freeform_markdown(markdown)
    cfg = _normalize_layout(layout, has_header=bool(doc["header"]))
    norm_tweaks = normalize_tweaks(tweaks)
    _, result = _FreeformEngine(doc, ink, options, cfg, tweaks=norm_tweaks, data_dir=data_dir).paginate_and_render(preflight_only=True)
    return result["preflight"]


class FreeformRenderError(RenderError):
    def __init__(self, preflight):
        self.preflight = preflight
        missing = "".join(preflight["missing_unique"])
        detail = f"缺少字符：{missing}" if missing else "存在超出纸面的墨迹"
        ValueError.__init__(self, f"自由作业预检未通过，{detail}")


def render_freeform_pdf(
    markdown: str,
    ink: FontInk,
    options: dict,
    layout: dict | None = None,
    *,
    tweaks: dict | None = None,
    allow_preview_fallback: bool = True,
    data_dir=None,
) -> tuple[bytes, dict]:
    """渲染自由整页作业纯矢量 PDF 及完整预检/审计信息。"""
    doc = compile_freeform_markdown(markdown)
    cfg = _normalize_layout(layout, has_header=bool(doc["header"]))
    norm_tweaks = normalize_tweaks(tweaks)
    pdf_bytes, result = _FreeformEngine(doc, ink, options, cfg, tweaks=norm_tweaks, data_dir=data_dir).paginate_and_render()
    if not result["preflight"]["ok"] and not allow_preview_fallback:
        raise FreeformRenderError(result["preflight"])
    return pdf_bytes, result
