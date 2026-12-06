"""理工科手写风格三线表解析、自适应列宽分配、单元格折行与跨页续表排版。"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from .engine import Box, Shape, stable_seed
from .rhythm_renderer import _bounds

_PIPE_CELL_RE = re.compile(r"(?<!\\)\|")
_MD_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_TABULAR_BEGIN_RE = re.compile(r"^\\begin\{tabular\}\s*\{([^}]*)\}\s*(.*)$")
_TABULAR_RULE_RE = re.compile(r"\\(?:toprule|midrule|bottomrule|hline)\b")


def _split_md_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith(r"\|"):
        text = text[:-1]
    parts = _PIPE_CELL_RE.split(text)
    return [p.replace(r"\|", "|").strip() for p in parts]


def is_markdown_table_start(lines: list[str], idx: int) -> bool:
    """判断 idx 行与 idx+1 行是否构成 Markdown 表格头 + 分隔线。"""
    if idx + 1 >= len(lines):
        return False
    head = lines[idx].strip()
    sep = lines[idx + 1].strip()
    if "|" not in head or "|" not in sep:
        return False
    head_cells = _split_md_row(head)
    sep_cells = _split_md_row(sep)
    if len(head_cells) < 2 or len(sep_cells) != len(head_cells):
        return False
    return all(bool(_MD_SEP_CELL_RE.fullmatch(c)) for c in sep_cells)


def parse_markdown_table(lines: list[str], idx: int, parse_inline_fn) -> tuple[dict, int]:
    """从 idx 开始解析 Markdown 表格，返回 table block 与下一个行下标。"""
    start_line = idx + 1
    headers_raw = _split_md_row(lines[idx])
    sep_cells = _split_md_row(lines[idx + 1])
    ncols = len(headers_raw)
    alignments = []
    for cell in sep_cells:
        if cell.startswith(":") and cell.endswith(":"):
            alignments.append("center")
        elif cell.endswith(":"):
            alignments.append("right")
        else:
            alignments.append("left")

    headers = [parse_inline_fn(c or " ", start_line) for c in headers_raw]
    rows = []
    cur = idx + 2
    while cur < len(lines):
        raw = lines[cur].strip()
        if not raw or "|" not in raw:
            break
        if raw.startswith("#"):
            break
        cells = _split_md_row(raw)
        if len(cells) < ncols:
            cells.extend([""] * (ncols - len(cells)))
        elif len(cells) > ncols:
            cells = cells[:ncols]
        rows.append([parse_inline_fn(c or " ", cur + 1) for c in cells])
        cur += 1

    return {
        "kind": "table",
        "line": start_line,
        "alignments": alignments,
        "headers": headers,
        "rows": rows,
        "raw_headers": headers_raw,
    }, cur


def _parse_tabular_spec(spec: str) -> list[str]:
    aligns = []
    for ch in spec:
        if ch == "l":
            aligns.append("left")
        elif ch == "c":
            aligns.append("center")
        elif ch == "r":
            aligns.append("right")
    return aligns


def _split_latex_rows(body: str) -> list[tuple[list[str], bool]]:
    """切分 tabular 内部行，并标记每行之前是否出现过 \\midrule / \\hline。"""
    rows: list[tuple[list[str], bool]] = []
    buf = []
    has_rule_before = False
    depth = 0
    i = 0
    n = len(body)
    while i < n:
        if body.startswith(r"\\", i) and depth == 0:
            segment = "".join(buf).strip()
            buf.clear()
            i += 2
            # 跳过可选换行间距 [4pt]
            if i < n and body[i] == "[":
                end_br = body.find("]", i)
                if end_br > i:
                    i = end_br + 1
            if segment:
                rows.append(([c.strip() for c in _split_unbraced_amp(segment)], has_rule_before))
                has_rule_before = False
            continue
        m = _TABULAR_RULE_RE.match(body, i)
        if m and depth == 0:
            rule_name = m[0]
            if rule_name in (r"\midrule", r"\hline") and rows:
                has_rule_before = True
            i = m.end()
            continue
        ch = body[i]
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        rows.append(([c.strip() for c in _split_unbraced_amp(tail)], has_rule_before))
    return rows


def _split_unbraced_amp(line: str) -> list[str]:
    parts = []
    buf = []
    depth = 0
    i = 0
    while i < len(line):
        if line.startswith(r"\&", i):
            buf.append("&")
            i += 2
            continue
        ch = line[i]
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        elif ch == "&" and depth == 0:
            parts.append("".join(buf))
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def parse_latex_tabular(lines: list[str], idx: int, parse_inline_fn, error_cls) -> tuple[dict, int]:
    """从 idx 行解析轻量 \\begin{tabular}{...}...\\end{tabular} 为三线表节点。"""
    start_line = idx + 1
    first = lines[idx].strip()
    m = _TABULAR_BEGIN_RE.match(first)
    if not m:
        raise error_cls("tabular 环境语法无效", line=start_line, column=1)
    alignments = _parse_tabular_spec(m.group(1))
    chunks = [m.group(2)]
    cur = idx
    end_idx = -1
    while cur < len(lines):
        chunk = chunks[-1] if cur == idx else lines[cur]
        pos = chunk.find(r"\end{tabular}")
        if pos >= 0:
            if cur == idx:
                chunks[-1] = chunk[:pos]
            else:
                chunks.append(chunk[:pos])
            end_idx = cur
            break
        if cur > idx:
            chunks.append(lines[cur])
        cur += 1
    if end_idx < 0:
        raise error_cls("tabular 环境未闭合，缺少 \\end{tabular}", line=start_line, column=1)

    body = "\n".join(chunks)
    parsed_rows = _split_latex_rows(body)
    if not parsed_rows:
        raise error_cls("tabular 表格内容不能为空", line=start_line, column=1)

    ncols = max(len(r[0]) for r in parsed_rows)
    if len(alignments) < ncols:
        alignments.extend(["left"] * (ncols - len(alignments)))
    elif len(alignments) > ncols:
        alignments = alignments[:ncols]

    def norm_row(cells: list[str]) -> list[str]:
        out = list(cells)
        if len(out) < ncols:
            out.extend([""] * (ncols - len(out)))
        return out[:ncols]

    header_raw = norm_row(parsed_rows[0][0])
    headers = [parse_inline_fn(c or " ", start_line) for c in header_raw]
    rows = []
    for row_cells, _ in parsed_rows[1:]:
        normed = norm_row(row_cells)
        rows.append([parse_inline_fn(c or " ", start_line) for c in normed])

    return {
        "kind": "table",
        "line": start_line,
        "alignments": alignments,
        "headers": headers,
        "rows": rows,
        "raw_headers": header_raw,
    }, end_idx + 1


@dataclass
class CompiledTableRow:
    row_index: int
    box: Box
    bounds: tuple[float, float, float, float]
    height: float
    label: str


@dataclass
class CompiledTable:
    headers_row: CompiledTableRow
    data_rows: list[CompiledTableRow]
    col_widths: list[float]
    total_width: float
    size: float
    seed: int
    natural: float
    weight: float
    pen_thick: float
    pen_thin: float
    pad_y: float
    row_gap: float


def _segments_to_units(engine, segments: list[dict], size: float):
    units = []
    for seg in segments:
        if seg["kind"] in ("inline_math", "display_math"):
            engine._group += 1
            units.append(engine._formula(seg["math"], min(size, engine.layout["math_size_pt"])))
        else:
            mark_kind = seg.get("mark")
            mark_id = None
            if mark_kind is not None:
                engine._mark_seq += 1
                mark_id = engine._mark_seq
            from .engine import CLOSING
            from .freeform_renderer import _TOKEN_RE, _han
            from dataclasses import replace

            for token in _TOKEN_RE.findall(seg["text"]):
                engine._group += 1
                pieces = token if _han(token[0]) or len(token) * size > engine.usable_width * 0.45 else [token]
                for i, piece in enumerate(pieces):
                    unit = engine._text_unit(piece, size, i, mark_id, mark_kind)
                    if (
                        piece in CLOSING
                        and units
                        and units[-1].mark_id == unit.mark_id
                        and units[-1].box.width + unit.box.width + size * 0.035 <= engine.usable_width
                    ):
                        prev = units[-1]
                        from .engine import hpack

                        combined = hpack([prev.box, unit.box], size * 0.035)
                        units[-1] = replace(prev, box=combined, bounds=_bounds(combined, engine.weight))
                    else:
                        units.append(unit)
    return units


def _wrap_cell_lines(engine, units: list, col_width: float, size: float) -> list[list]:
    if not units:
        return [[]]
    lines = []
    cur = []
    used = 0.0
    for u in units:
        g = engine._gap(cur[-1], u, size) if cur else 0.0
        if cur and used + g + u.box.width > col_width:
            lines.append(cur)
            cur = []
            used = 0.0
            g = 0.0
        cur.append(u)
        used += g + u.box.width
    if cur:
        lines.append(cur)
    return lines


def _render_cell_box(engine, units: list, col_width: float, align: str, size: float, cell_key: str) -> Box:
    wrapped = _wrap_cell_lines(engine, units, col_width, size)
    line_boxes = []
    for idx, line_units in enumerate(wrapped):
        if not line_units:
            line_boxes.append(Box(0.0, size * 0.9, size * 0.72))
            continue
        xs, total_w = engine._positions(line_units, size, final=(idx == len(wrapped) - 1))
        baseline = max(u.box.baseline for u in line_units)
        below = max(u.box.height - u.box.baseline for u in line_units)
        b = Box(total_w, baseline + below, baseline)
        for x, u in zip(xs, line_units):
            placed = u.box.shifted(x, baseline - u.box.baseline)
            b.shapes.extend(placed.shapes)
            b.records.extend(placed.records)
        line_boxes.append(b)

    line_gap = size * 0.28
    y = 0.0
    cell_shapes = []
    cell_records = []
    for lb in line_boxes:
        lb_bounds = _bounds(lb, engine.weight)
        ink_w = max(lb.width, lb_bounds[2] - lb_bounds[0])
        if align == "center":
            dx = max(0.0, (col_width - ink_w) * 0.5)
        elif align == "right":
            dx = max(0.0, col_width - ink_w)
        else:
            dx = 0.0
        dy = max(0.0, -lb_bounds[1])
        placed = lb.shifted(dx, y + dy)
        cell_shapes.extend(placed.shapes)
        cell_records.extend(placed.records)
        y += max(size * 1.12, (lb_bounds[3] - lb_bounds[1]) + line_gap)

    total_h = max(size * 1.05, y - line_gap * 0.6)
    return Box(col_width, total_h, line_boxes[0].baseline if line_boxes else size * 0.75, cell_shapes, cell_records)


def _hand_rule_shape(width: float, y: float, pen: float, seed: int, natural: float) -> Shape:
    rng = np.random.default_rng(seed)
    strength = min(max(float(natural), 0.0), 1.5)
    t = np.linspace(0.0, 1.0, 29)
    tilt = float(rng.uniform(-0.0022, 0.0022)) * width * strength * (t - 0.5)
    bow = float(rng.uniform(-0.35, 0.35)) * strength * 4.0 * t * (1.0 - t)
    pts = np.column_stack([width * t, y + tilt + bow])
    return Shape([pts], pen)


MAX_TABLE_COLS = 16


def compile_table_layout(engine, block: dict, table_key: str) -> CompiledTable:
    """编译三线表：计算列宽、渲染表头/数据行盒结构（支持后续按行切片续页）。"""
    size = max(10.0, engine.layout["text_size_pt"] * 0.88)
    alignments = block["alignments"]
    ncols = len(alignments)
    if ncols < 1 or ncols > MAX_TABLE_COLS:
        raise ValueError(f"三线表列数须在 1 到 {MAX_TABLE_COLS} 列之间（当前 {ncols} 列）")

    all_rows_segs = [block["headers"]] + block["rows"]
    row_units: list[list[list]] = []
    col_natural_w = [size * 2.2] * ncols

    for r_idx, row in enumerate(all_rows_segs):
        cells_u = []
        for c_idx in range(ncols):
            segs = row[c_idx] if c_idx < len(row) else []
            units = _segments_to_units(engine, segs, size)
            cells_u.append(units)
            if units:
                _, w = engine._positions(units, size, final=True)
                col_natural_w[c_idx] = max(col_natural_w[c_idx], w)
        row_units.append(cells_u)

    pad_x = max(4.0, min(size * 0.45, engine.usable_width * 0.03))
    default_gap = max(10.0, size * 0.95)
    col_gap = min(default_gap, max(4.0, (engine.usable_width - 2 * pad_x) * 0.25 / max(1, ncols - 1)))
    max_content_w = max(size * 2.0, engine.usable_width - 2 * pad_x - col_gap * max(0, ncols - 1))

    raw_sum = sum(col_natural_w)
    if raw_sum <= max_content_w:
        # 适度保留列宽并留白，若总宽过窄则让三线表至少占页面可用宽度的 62%
        target_min = max_content_w * 0.62
        if raw_sum < target_min and raw_sum > 0:
            extra = target_min - raw_sum
            col_widths = [w + extra / ncols for w in col_natural_w]
        else:
            col_widths = list(col_natural_w)
    else:
        min_col_w = min(max_content_w / ncols, max(size * 1.4, max_content_w / (ncols * 2.4)))
        weights = [max(min_col_w, w) for w in col_natural_w]
        total_wt = sum(weights)
        col_widths = [max_content_w * (w / total_wt) for w in weights]

    total_width = min(engine.usable_width, 2 * pad_x + sum(col_widths) + col_gap * max(0, ncols - 1))
    col_xs = []
    cx = pad_x
    for w in col_widths:
        col_xs.append(cx)
        cx += w + col_gap

    def build_row(r_idx: int, is_header: bool) -> CompiledTableRow:
        cells = row_units[r_idx]
        cell_boxes = [
            _render_cell_box(engine, cells[c], col_widths[c], alignments[c], size, f"{table_key}-r{r_idx}-c{c}")
            for c in range(ncols)
        ]
        row_shapes = []
        row_records = []
        for c, cb in enumerate(cell_boxes):
            placed = cb.shifted(col_xs[c], 0.0)
            row_shapes.extend(placed.shapes)
            row_records.extend(placed.records)
        raw_box = Box(total_width, max(cb.height for cb in cell_boxes), size * 0.8, row_shapes, row_records)
        bnds = _bounds(raw_box, engine.weight)
        # 将行墨迹上沿对齐到 y = 0，便于三线表精确控制上下净距
        dy_norm = -bnds[1]
        norm_box = raw_box.shifted(0.0, dy_norm)
        norm_bnds = (bnds[0], 0.0, bnds[2], bnds[3] + dy_norm)
        h = max(size * 0.9, norm_bnds[3])
        norm_box.height = h
        label = "表头" if is_header else f"表行 {r_idx}"
        return CompiledTableRow(r_idx, norm_box, norm_bnds, h, label)

    header_row = build_row(0, is_header=True)
    data_rows = [build_row(r, is_header=False) for r in range(1, len(row_units))]

    pen_thick = max(0.85, size * 0.075)
    pen_thin = max(0.48, size * 0.042)
    pad_y = max(3.6, size * 0.30)
    row_gap = max(3.8, size * 0.32)

    return CompiledTable(
        headers_row=header_row,
        data_rows=data_rows,
        col_widths=col_widths,
        total_width=total_width,
        size=size,
        seed=engine.seed,
        natural=engine.natural,
        weight=engine.weight,
        pen_thick=pen_thick,
        pen_thin=pen_thin,
        pad_y=pad_y,
        row_gap=row_gap,
    )


def compose_table_slice(
    table: CompiledTable,
    row_indices: list[int],
    *,
    slice_tag: str = "full",
) -> Box:
    """将三线表指定数据行子集拼装为完整手写三线表矢量盒（含顶线、表头、栏目线与底线）。"""
    width = table.total_width
    shapes: list[Shape] = []
    records: list[dict] = []

    y = table.pen_thick * 0.6 + 0.5
    shapes.append(_hand_rule_shape(width, y, table.pen_thick, stable_seed(table.seed, "tbl-top", slice_tag), table.natural))
    y += table.pen_thick * 0.5 + table.pad_y

    # 表头
    placed_hdr = table.headers_row.box.shifted(0.0, y)
    shapes.extend(placed_hdr.shapes)
    records.extend(placed_hdr.records)
    y += table.headers_row.height + table.pad_y

    # 栏目细线
    shapes.append(_hand_rule_shape(width, y, table.pen_thin, stable_seed(table.seed, "tbl-mid", slice_tag), table.natural))
    y += table.pen_thin * 0.5 + table.pad_y

    # 数据行
    for pos, ridx in enumerate(row_indices):
        drow = table.data_rows[ridx]
        placed = drow.box.shifted(0.0, y)
        shapes.extend(placed.shapes)
        records.extend(placed.records)
        y += drow.height + (table.row_gap if pos < len(row_indices) - 1 else table.pad_y)

    if not row_indices:
        y += table.pad_y * 0.4

    # 粗底线
    shapes.append(_hand_rule_shape(width, y, table.pen_thick, stable_seed(table.seed, "tbl-bot", slice_tag), table.natural))
    total_h = y + table.pen_thick * 0.6 + 0.5
    return Box(width, total_h, table.size * 0.85, shapes, records)
