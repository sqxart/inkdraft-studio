"""通用题目原图（JPG/PNG）与空白 PDF 自动探框、手写自适应贴答与拍照仿真融合引擎。"""

from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageOps
from reportlab.pdfgen import canvas

from . import freeform_renderer, paper_realism, rhythm_renderer
from .engine import draw_box
from .schemas import FreeformLayoutOptions, PaperRealismOptions, RenderOptions

MAX_IMAGE_PIXELS = 40_000_000
MAX_IMAGE_EDGE = 20_000


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _check_image_header(source: Path | bytes) -> None:
    """在解码像素前检查图像尺寸上限，防止高压缩大图导致内存耗尽。"""
    stream = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    with Image.open(stream) as img:
        w, h = img.size
        if w < 1 or h < 1 or w > MAX_IMAGE_EDGE or h > MAX_IMAGE_EDGE or w * h > MAX_IMAGE_PIXELS:
            raise ValueError(f"原图尺寸 ({w}x{h}) 超出允许范围（单边 <= {MAX_IMAGE_EDGE} 且总像素 <= {MAX_IMAGE_PIXELS}）")


def _validate_finite_float(val: Any, label: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"{label} 须为有限数值")
    f = float(val)
    if not lo <= f <= hi:
        raise ValueError(f"{label} 须在 {lo} 到 {hi} 之间")
    return f


def _validate_rect_4(raw: Any, label: str, max_w: float, max_h: float, *, as_int: bool = False) -> list:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError(f"{label} 须为四元矩形坐标 [x0, y0, x1, y1]")
    vals = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise ValueError(f"{label} 包含非有限或无效坐标：{raw!r}")
        vals.append(int(round(item)) if as_int else float(item))
    x0, y0, x1, y1 = vals
    if not (0 <= x0 < x1 <= max_w and 0 <= y0 < y1 <= max_h):
        raise ValueError(f"{label} 坐标越界或无效：{vals}（范围 {max_w}x{max_h}）")
    return vals


def load_image_rgb(source: Path | bytes) -> np.ndarray:
    """读取 JPG/PNG 等图片并转为连续 uint8 RGB 数组（自动修正 EXIF 旋转并白底合成透明通道）。"""
    if isinstance(source, (bytes, bytearray)):
        _check_image_header(source)
        buf = io.BytesIO(source)
        with Image.open(buf) as img:
            return _pil_to_rgb(img)
    path = Path(source)
    if _is_link_or_junction(path) or not path.is_file():
        raise ValueError(f"底图文件不存在或为非法链接：{path}")
    _check_image_header(path)
    with Image.open(path) as img:
        return _pil_to_rgb(img)


def _pil_to_rgb(img: Image.Image) -> np.ndarray:
    transposed = ImageOps.exif_transpose(img)
    if transposed.mode in ("RGBA", "LA") or ("transparency" in transposed.info):
        rgba = transposed.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        bg.alpha_composite(rgba)
        rgb = bg.convert("RGB")
    else:
        rgb = transposed.convert("RGB")
    return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))


def encode_image_bytes(rgb: np.ndarray, ext: str = ".png") -> bytes:
    """将 RGB uint8 数组无损编码为 PNG 或高画质 JPG 字节。"""
    fmt = "JPEG" if ext.lower() in (".jpg", ".jpeg") else "PNG"
    out = io.BytesIO()
    img = Image.fromarray(np.asarray(rgb, dtype=np.uint8), mode="RGB")
    if fmt == "JPEG":
        img.save(out, format="JPEG", quality=95, subsampling=0)
    else:
        img.save(out, format="PNG")
    return out.getvalue()


def _detect_side_margins(ink_mask: np.ndarray, w: int, margin_ratio: float) -> tuple[int, int]:
    """检测左右装订线或页边栏并安全收紧水平探测边界，严格保证结果在 [0, w] 内。"""
    if w < 48:
        return 0, w
    base_margin = min(w // 4, max(4, int(round(w * margin_ratio))))
    scan_limit = min(w // 3, max(base_margin + 8, int(round(w * 0.14))))
    col_density = ink_mask.mean(axis=0)

    x0 = base_margin
    left_hits = np.where(col_density[:scan_limit] > 0.22)[0]
    if len(left_hits):
        x0 = max(x0, int(left_hits[-1]) + max(6, int(round(w * 0.01))))

    x1 = w - base_margin
    right_start = max(x0 + 24, w - scan_limit)
    if right_start < w:
        right_hits = np.where(col_density[right_start:] > 0.22)[0]
        if len(right_hits):
            x1 = min(x1, right_start + int(right_hits[0]) - max(6, int(round(w * 0.01))))

    x0 = max(0, min(x0, w))
    x1 = max(0, min(x1, w))
    if x1 - x0 < 32:
        fallback_m = min(w // 6, max(2, int(round(w * margin_ratio))))
        return fallback_m, max(fallback_m, w - fallback_m)
    return x0, x1


def _split_horizontal_columns(band_ink: np.ndarray, x0: int, x1: int, min_w: int) -> list[tuple[int, int]]:
    """在同一空白水平带内，若中间存在垂直分栏竖线，将其拆分为独立子栏框。"""
    w_band = x1 - x0
    if w_band < min_w * 2:
        return [(x0, x1)]
    col_ratio = band_ink.mean(axis=0)
    # 寻找垂直带内贯穿至少 55% 高度的竖线列作为分栏边界
    barriers = np.where(col_ratio >= 0.55)[0]
    if not len(barriers):
        return [(x0, x1)]

    # 合并连续竖线柱状索引
    splits: list[tuple[int, int]] = []
    cur_left = 0
    i = 0
    while i < len(barriers):
        start_b = int(barriers[i])
        end_b = start_b
        while i + 1 < len(barriers) and barriers[i + 1] <= end_b + 4:
            i += 1
            end_b = int(barriers[i])
        if start_b - cur_left >= min_w:
            splits.append((x0 + cur_left, x0 + start_b))
        cur_left = end_b + 1
        i += 1
    if w_band - cur_left >= min_w:
        splits.append((x0 + cur_left, x0 + w_band))

    return splits if len(splits) >= 2 else [(x0, x1)]


def detect_blank_regions(
    source: Path | bytes,
    *,
    page: int = 1,
    is_pdf: bool | None = None,
    min_height_ratio: float = 0.068,
    margin_ratio: float = 0.055,
    white_threshold: int = 232,
    max_ink_row_ratio: float = 0.006,
    dpi_hint: float = 150.0,
) -> dict[str, Any]:
    """自动探测题目原图（JPG/PNG）或 PDF 指定页中的空白作答区。

    算法结合自适应纸底阈值、中值滤波去噪、形态学笔画膨胀、左右边栏过滤及垂直分栏投影分析。
    """
    dpi_hint = _validate_finite_float(dpi_hint, "dpi_hint", 36.0, 600.0)
    source_label = "<bytes>"
    if isinstance(source, (str, Path)):
        path = Path(source)
        if _is_link_or_junction(path) or not path.is_file():
            raise ValueError(f"底图/PDF 不存在或为非法链接：{source}")
        path = path.resolve()
        source_label = path.name
        raw_bytes = path.read_bytes()
        if is_pdf is None:
            is_pdf = path.suffix.lower() == ".pdf"
    else:
        raw_bytes = bytes(source)
        if is_pdf is None:
            is_pdf = raw_bytes.startswith(b"%PDF-")

    pdf_size: list[float] | None = None
    if is_pdf:
        with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            if not 1 <= page <= len(doc):
                raise ValueError(f"PDF 页码越界：{page}（总页数 {len(doc)}）")
            pg = doc[page - 1]
            rhythm_renderer._page_pixels(pg.rect, 150)
            pdf_size = [float(pg.rect.width), float(pg.rect.height)]
            pix = pg.get_pixmap(dpi=150, colorspace=pymupdf.csRGB, alpha=False)
            rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
    else:
        rgb = load_image_rgb(raw_bytes)

    h, w = rgb.shape[:2]
    page_w_pt = pdf_size[0] if pdf_size is not None else round(w * 72.0 / dpi_hint, 2)
    page_h_pt = pdf_size[1] if pdf_size is not None else round(h * 72.0 / dpi_hint, 2)
    if w < 64 or h < 48:
        return {
            "source": source_label,
            "is_pdf": bool(is_pdf),
            "page": page,
            "image_size_px": [int(w), int(h)],
            "page_size_pt": [float(page_w_pt), float(page_h_pt)],
            "detected_regions": [],
        }
    gray = np.asarray(Image.fromarray(rgb, mode="RGB").convert("L"), dtype=np.uint8)

    # 1. 自适应纸底阈值 + 中值滤波去椒盐噪点 + 轻量膨胀连接相邻文字笔画
    paper_bright = float(np.percentile(gray, 85))
    effective_thresh = min(int(white_threshold), max(145, int(paper_bright - 26)))
    try:
        import cv2  # type: ignore[import-not-found]

        denoised = cv2.medianBlur(gray, 3)
        raw_ink = (denoised < effective_thresh).astype(np.uint8) * 255
        kernel_morph = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        dilated_ink = cv2.dilate(raw_ink, kernel_morph, iterations=1) > 0
    except Exception:
        denoised = np.asarray(Image.fromarray(gray, mode="L").filter(ImageFilter.MedianFilter(size=3)), dtype=np.uint8)
        raw_ink = (denoised < effective_thresh).astype(np.uint8) * 255
        dilated_ink = np.asarray(Image.fromarray(raw_ink, mode="L").filter(ImageFilter.MaxFilter(size=3)), dtype=np.uint8) > 0

    # 2. 边栏/装订线探测与安全边界收紧
    x0, x1 = _detect_side_margins(dilated_ink, w, margin_ratio)
    if x1 - x0 < 32:
        return {
            "source": source_label,
            "is_pdf": bool(is_pdf),
            "page": page,
            "image_size_px": [int(w), int(h)],
            "page_size_pt": [float(page_w_pt), float(page_h_pt)],
            "detected_regions": [],
        }
    roi_ink = dilated_ink[:, x0:x1]

    # 3. 水平投影与 3 行滑动平滑（滤除单像素横向毛刺）
    row_ratio = roi_ink.mean(axis=1)
    if h >= 3:
        kernel = np.array([0.25, 0.5, 0.25], dtype=np.float32)
        row_smooth = np.convolve(row_ratio, kernel, mode="same")
    else:
        row_smooth = row_ratio
    is_blank = row_smooth <= max_ink_row_ratio

    # 排除最顶部页眉与最底部页脚窄边缘，避免把留白边缘误判为答题框
    top_guard = int(round(h * 0.04))
    bot_guard = int(round(h * 0.94))
    min_h = max(32, int(round(h * min_height_ratio)))
    min_w = max(48, int(round(w * 0.22)))
    pad_y = max(10, int(round(h * 0.010)))
    pad_x = max(14, int(round(w * 0.014)))

    raw_bands: list[tuple[int, int]] = []
    start: int | None = None
    for y in range(top_guard, bot_guard):
        if is_blank[y]:
            if start is None:
                start = y
        elif start is not None:
            if y - start >= min_h:
                raw_bands.append((start, y))
            start = None
    if start is not None and bot_guard - start >= min_h:
        raw_bands.append((start, bot_guard))

    sx, sy = page_w_pt / max(w, 1), page_h_pt / max(h, 1)

    regions: list[dict[str, Any]] = []
    seq = 1
    for band_y0, band_y1 in raw_bands:
        ry0 = max(0, min(band_y1 - 8, band_y0 + pad_y))
        ry1 = min(h, max(ry0 + 12, band_y1 - pad_y))
        if ry1 - ry0 < max(16, int(min_h * 0.65)):
            continue
        col_spans = _split_horizontal_columns(dilated_ink[ry0:ry1, x0:x1], x0, x1, min_w)
        for cx0, cx1 in col_spans:
            rx0 = max(0, cx0 + pad_x)
            rx1 = min(w, cx1 - pad_x)
            if rx1 - rx0 < 24 or ry1 - ry0 < 12:
                continue
            patch = raw_ink[ry0:ry1, rx0:rx1]
            if patch.size == 0:
                continue
            inner_ink = float(patch.mean() / 255.0)
            conf = round(max(0.5, min(0.99, 1.0 - inner_ink * 12.0)), 3)
            rect_px = [int(rx0), int(ry0), int(rx1), int(ry1)]
            rect_pt = [round(rx0 * sx, 2), round(ry0 * sy, 2), round(rx1 * sx, 2), round(ry1 * sy, 2)]
            regions.append({
                "id": f"region_{seq}",
                "page": page,
                "kind": "text",
                "rect_px": rect_px,
                "rect": rect_pt,
                "width_px": int(rx1 - rx0),
                "height_px": int(ry1 - ry0),
                "size_pt": 14.0,
                "leading_pt": 23.0,
                "confidence": conf,
            })
            seq += 1

    return {
        "source": source_label,
        "is_pdf": bool(is_pdf),
        "page": page,
        "image_size_px": [int(w), int(h)],
        "page_size_pt": [float(page_w_pt), float(page_h_pt)],
        "detected_regions": regions,
    }


def _wrap_answer_markdown(answer_text: str) -> str:
    text = (answer_text or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    lines = text.splitlines()
    # 若本身无题头，补充虚拟 `#` 仅占位不生成标题，避免额外加粗题号
    if not lines[0].lstrip().startswith("## "):
        return text + "\n"
    return text + "\n"


def _layout_answer_in_box(
    answer_markdown: str,
    width_pt: float,
    height_pt: float,
    ink: Any,
    raw_options: dict[str, Any],
    opts: dict[str, Any],
    *,
    base_size_pt: float = 14.0,
    size_scale: float | None = None,
) -> tuple[list[tuple[Any, float, float, tuple[float, float, float]]], float, bool]:
    """将单题手写 Markdown+LaTeX 内容自适应排版入给定矩形框，返回 (绘制单元列表, 实际缩放, 是否溢出)。"""
    md = _wrap_answer_markdown(answer_markdown)
    if not md:
        return [], 1.0, False

    doc = freeform_renderer.compile_freeform_markdown(md)
    scales = [float(size_scale)] if size_scale is not None else [1.0, 0.92, 0.84, 0.76, 0.68, 0.60, 0.52]
    chosen: tuple[list, float, bool] | None = None

    for sc in scales:
        tsize = max(10.0, min(26.0, round(base_size_pt * sc, 2)))
        lead = max(14.0, min(50.0, round(tsize * 1.58, 2)))
        layout = freeform_renderer._normalize_layout({
            "text_size_pt": tsize,
            "leading_pt": lead,
            "margin_x_pt": 12.0,
            "margin_top_pt": 12.0,
            "margin_bottom_pt": 12.0,
            "paragraph_gap_pt": max(0.0, min(20.0, round(4.0 * sc, 2))),
            "problem_gap_pt": max(4.0, min(32.0, round(6.0 * sc, 2))),
            "formula_gap_top_pt": max(0.0, min(36.0, round(6.0 * sc, 2))),
            "formula_gap_bottom_pt": max(0.0, min(36.0, round(6.0 * sc, 2))),
        })
        layout["math_size_pt"] = max(11.0, min(22.0, round(base_size_pt * sc * 0.98, 2)))
        layout["page_width_pt"] = max(width_pt + 24.0, 48.0)
        layout["page_height_pt"] = max(height_pt * 4.0, 400.0)

        engine = freeform_renderer._FreeformEngine(doc, ink, raw_options, layout)
        placed_rows = []
        max_bottom = 0.0
        max_right = 0.0
        for p_idx, prob in enumerate(doc["problems"]):
            for row in engine._layout_problem(prob, p_idx):
                if row["kind"] == "table":
                    tbl = row["compiled_table"]
                    tbox = freeform_renderer.compose_table_slice(tbl, list(range(len(tbl.data_rows))), slice_tag="ov")
                    tb = rhythm_renderer._bounds(tbox, engine.weight)
                    placed_rows.append((tbox, 0.0, row["y"] - tb[1], opts["color"]))
                    max_bottom = max(max_bottom, row["y"] + (tb[3] - tb[1]))
                    max_right = max(max_right, tb[2] - tb[0])
                else:
                    bx0, by0, bx1, by1 = row["bounds"]
                    placed_rows.append((row["box"], 0.0, row["y"], opts["color"]))
                    max_bottom = max(max_bottom, row["ink_bottom"])
                    max_right = max(max_right, bx1)

        if not placed_rows:
            return [], sc, False
        min_top = min(
            y + rhythm_renderer._bounds(box, engine.weight)[1]
            for box, _, y, _ in placed_rows
        )
        used_h = max_bottom - min_top
        pad_in_x = min(6.0, width_pt * 0.025)
        pad_in_y = min(5.0, height_pt * 0.025)
        normalized = [(box, dx + pad_in_x, y - min_top + pad_in_y, col) for box, dx, y, col in placed_rows]
        overflow = (used_h + pad_in_y * 2 > height_pt) or (max_right + pad_in_x * 2 > width_pt + 2.0)
        chosen = (normalized, sc, overflow)
        if not overflow:
            return chosen

    assert chosen is not None
    return chosen


def _render_placed_to_rgba(
    placed_rows: list[tuple[Any, float, float, tuple[float, float, float]]],
    width_pt: float,
    height_pt: float,
    target_w_px: int,
    target_h_px: int,
    pen_weight: float,
) -> np.ndarray:
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=(width_pt, height_pt), invariant=1, pageCompression=1)
    for box, dx, dy, color in placed_rows:
        draw_box(cv, box, dx, dy, height_pt, color, pen_weight)
    cv.showPage()
    cv.save()

    with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as pdf:
        pg = pdf[0]
        mat = pymupdf.Matrix(target_w_px / max(width_pt, 1e-3), target_h_px / max(height_pt, 1e-3))
        pix = pg.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=True)
        rgba = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4).copy()
        if rgba.shape[1] != target_w_px or rgba.shape[0] != target_h_px:
            pil = Image.fromarray(rgba, mode="RGBA").resize((target_w_px, target_h_px), Image.Resampling.LANCZOS)
            rgba = np.asarray(pil, dtype=np.uint8)
    return rgba


def overlay_on_image(
    bg_source: Path | bytes,
    placements: list[dict[str, Any]],
    ink: Any,
    options: dict[str, Any] | None = None,
    *,
    dpi_hint: float = 150.0,
    paper: str = "none",
    imaging: str = "none",
    output_format: str = "png",
) -> dict[str, Any]:
    """将手写 Markdown+LaTeX 作答贴入题目原图指定框内，支持纯图叠加与拍照仿真融合输出。

    - 原图叠加模式下严格执行逐像素校验：非答题区像素最大差必须为 0。
    - 同步生成矢量底图+矢量墨迹 PDF；若启用 paper/imaging 仿真，则统一通过 paper_realism 融合输出。
    """
    dpi_hint = _validate_finite_float(dpi_hint, "dpi_hint", 36.0, 600.0)
    opts_dict = options if options is not None else RenderOptions().model_dump()
    opts = rhythm_renderer._options(opts_dict, ink)
    realism = PaperRealismOptions(paper=paper, imaging=imaging).model_dump()

    orig_rgb = load_image_rgb(bg_source)
    out_rgb = orig_rgb.copy()
    h_img, w_img = orig_rgb.shape[:2]
    allowed_mask = np.zeros((h_img, w_img), dtype=bool)
    px_per_pt = dpi_hint / 72.0
    page_w_pt = w_img / px_per_pt
    page_h_pt = h_img / px_per_pt

    records: list[dict[str, Any]] = []
    overflow_warnings: list[dict[str, Any]] = []
    pdf_draw_items: list[tuple[list[tuple[Any, float, float, tuple[float, float, float]]], float, float, float, float]] = []

    for idx, item in enumerate(placements, 1):
        pid = str(item.get("problem_id") or item.get("id") or f"region_{idx}")
        if "rect_px" in item and item["rect_px"] is not None:
            x0, y0, x1, y1 = _validate_rect_4(item["rect_px"], f"框 {pid} rect_px", w_img, h_img, as_int=True)
        elif "rect" in item and item["rect"] is not None:
            rx0, ry0, rx1, ry1 = _validate_rect_4(item["rect"], f"框 {pid} rect", page_w_pt, page_h_pt)
            x0, y0, x1, y1 = int(round(rx0 * px_per_pt)), int(round(ry0 * px_per_pt)), int(round(rx1 * px_per_pt)), int(round(ry1 * px_per_pt))
            if not (0 <= x0 < x1 <= w_img and 0 <= y0 < y1 <= h_img):
                raise ValueError(f"框 {pid} 映射像素坐标越界：{[x0, y0, x1, y1]}")
        else:
            raise ValueError(f"框 {pid} 缺少 rect_px 或 rect 坐标")

        raw_size_pt = item.get("size_pt", 14.0)
        size_pt = 14.0 if raw_size_pt is None else _validate_finite_float(raw_size_pt, f"框 {pid} size_pt", 6.0, 48.0)
        raw_scale = item.get("size_scale")
        size_scale = None if raw_scale is None else _validate_finite_float(raw_scale, f"框 {pid} size_scale", 0.3, 2.0)

        answer_text = str(item.get("answer_markdown") or item.get("text") or "")
        rw, rh = x1 - x0, y1 - y0
        width_pt, height_pt = rw / px_per_pt, rh / px_per_pt

        placed_rows, used_scale, overflow = _layout_answer_in_box(
            answer_text,
            width_pt,
            height_pt,
            ink,
            opts_dict,
            opts,
            base_size_pt=size_pt,
            size_scale=size_scale,
        )
        allowed_mask[y0:y1, x0:x1] = True

        if placed_rows:
            rgba = _render_placed_to_rgba(placed_rows, width_pt, height_pt, rw, rh, opts["pen_weight"])
            alpha = rgba[:, :, 3:4].astype(np.float32) / 255.0
            ink_rgb = rgba[:, :, :3].astype(np.float32)
            bg_patch = out_rgb[y0:y1, x0:x1].astype(np.float32)
            blended = bg_patch * (1.0 - alpha) + (bg_patch * (ink_rgb / 255.0) * 0.65 + ink_rgb * 0.35) * alpha
            out_rgb[y0:y1, x0:x1] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
            pdf_draw_items.append((placed_rows, x0 / px_per_pt, y0 / px_per_pt, width_pt, height_pt))

        if overflow:
            overflow_warnings.append({
                "id": f"overlay-overflow-{pid}",
                "page": 1,
                "status": "OVERFLOW",
                "problem_id": pid,
                "message": f"框区「{pid}」即使缩放到 {used_scale:.2f} 倍仍超出区域范围，建议拉大答题框或精简答案",
            })

        changed_pixels = int(np.any(out_rgb[y0:y1, x0:x1] != orig_rgb[y0:y1, x0:x1], axis=2).sum())
        records.append({
            "id": pid,
            "rect_px": [x0, y0, x1, y1],
            "rect_pt": [round(x0 / px_per_pt, 2), round(y0 / px_per_pt, 2), round(x1 / px_per_pt, 2), round(y1 / px_per_pt, 2)],
            "rows": len(placed_rows),
            "used_size_scale": used_scale,
            "overflow": overflow,
            "changed_pixels_inside_box": changed_pixels,
        })

    # 像素级防污染校验：仅在非仿真底图合成层检查
    outside = ~allowed_mask
    max_outside_diff = int(np.abs(out_rgb.astype(np.int16) - orig_rgb.astype(np.int16))[outside].max()) if np.any(outside) else 0
    if max_outside_diff != 0:
        raise RuntimeError(f"非答题区发生未授权像素改动：max_diff={max_outside_diff}")

    # 拼装矢量叠加 PDF（背景原图 + 手写矢量轨迹）
    bg_png_bytes = encode_image_bytes(orig_rgb, ".png")
    with pymupdf.open() as pdf_doc:
        page = pdf_doc.new_page(width=page_w_pt, height=page_h_pt)
        page.insert_image(page.rect, stream=bg_png_bytes)
        if pdf_draw_items:
            buf = io.BytesIO()
            cv = canvas.Canvas(buf, pagesize=(page_w_pt, page_h_pt), invariant=1, pageCompression=1)
            for placed_rows, ox, oy, bw, bh in pdf_draw_items:
                cv.saveState()
                clip = cv.beginPath()
                clip.rect(ox, page_h_pt - oy - bh, bw, bh)
                cv.clipPath(clip, stroke=0, fill=0)
                for box, dx, dy, color in placed_rows:
                    draw_box(cv, box, ox + dx, oy + dy, page_h_pt, color, opts["pen_weight"])
                cv.restoreState()
            cv.showPage()
            cv.save()
            with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as ink_doc:
                page.show_pdf_page(page.rect, ink_doc, 0, overlay=True)
        pdf_bytes = pdf_doc.tobytes(deflate=True)

    if realism["paper"] != "none" or realism["imaging"] != "none":
        pdf_bytes = paper_realism.apply_template_realism_pdf(
            pdf_bytes,
            paper=realism["paper"],
            imaging=realism["imaging"],
            dpi=max(120, min(300, int(round(dpi_hint)))),
            seed=opts["seed"],
        )
        # 将仿真后的第 1 页导出为融合预览图像
        image_bytes = rhythm_renderer.render_pdf_page_png(pdf_bytes, 1, dpi=max(120, min(300, int(round(dpi_hint)))))
        if output_format.lower() in ("jpg", ".jpg", "jpeg", ".jpeg"):
            image_bytes = encode_image_bytes(load_image_rgb(image_bytes), ".jpg")
    else:
        ext = ".jpg" if output_format.lower() in ("jpg", ".jpg", "jpeg", ".jpeg") else ".png"
        image_bytes = encode_image_bytes(out_rgb, ext)

    audit = {
        "mode": "template_overlay",
        "image_size_px": [int(w_img), int(h_img)],
        "page_size_pt": [round(page_w_pt, 2), round(page_h_pt, 2)],
        "dpi_hint": float(dpi_hint),
        "outside_answer_boxes_max_pixel_diff": max_outside_diff,
        "only_answer_boxes_modified": True,
        "realism": realism,
        "placements": records,
        "background_sha256": hashlib.sha256(bg_png_bytes).hexdigest(),
    }
    preflight = {
        "ok": len(overflow_warnings) == 0,
        "error_count": 0,
        "warning_count": len(overflow_warnings),
        "missing_unique": [],
        "page_count": 1,
        "issues": overflow_warnings,
        "overflow_warnings": overflow_warnings,
    }
    return {
        "pdf_bytes": pdf_bytes,
        "image_bytes": image_bytes,
        "audit": audit,
        "preflight": preflight,
    }


def overlay_on_pdf(
    bg_pdf_bytes: bytes,
    placements: list[dict[str, Any]],
    ink: Any,
    options: dict[str, Any] | None = None,
    *,
    paper: str = "none",
    imaging: str = "none",
) -> dict[str, Any]:
    """将手写矢量作答直接叠加回空白 PDF 试卷指定页面与矩形框，支持可选拍照仿真输出。"""
    opts_dict = options if options is not None else RenderOptions().model_dump()
    opts = rhythm_renderer._options(opts_dict, ink)
    realism = PaperRealismOptions(paper=paper, imaging=imaging).model_dump()

    records: list[dict[str, Any]] = []
    overflow_warnings: list[dict[str, Any]] = []

    with pymupdf.open(stream=bg_pdf_bytes, filetype="pdf") as src:
        orig_pages = len(src)
        by_page: dict[int, list[dict[str, Any]]] = {}
        for item in placements:
            pg_num = int(item.get("page", 1))
            if not 1 <= pg_num <= orig_pages:
                raise ValueError(f"PDF 贴答页码越界：{pg_num}（总页数 {orig_pages}）")
            by_page.setdefault(pg_num, []).append(item)

        for pg_num, items in by_page.items():
            page = src[pg_num - 1]
            pw, ph = float(page.rect.width), float(page.rect.height)
            buf = io.BytesIO()
            cv = canvas.Canvas(buf, pagesize=(pw, ph), invariant=1, pageCompression=1)
            for idx, item in enumerate(items, 1):
                pid = str(item.get("problem_id") or item.get("id") or f"p{pg_num}_r{idx}")
                rect = item.get("rect_pt") or item.get("rect")
                x0, y0, x1, y1 = _validate_rect_4(rect, f"框 {pid}", pw, ph)
                raw_size_pt = item.get("size_pt", 14.0)
                size_pt = 14.0 if raw_size_pt is None else _validate_finite_float(raw_size_pt, f"框 {pid} size_pt", 6.0, 48.0)
                raw_scale = item.get("size_scale")
                size_scale = None if raw_scale is None else _validate_finite_float(raw_scale, f"框 {pid} size_scale", 0.3, 2.0)
                answer_text = str(item.get("answer_markdown") or item.get("text") or "")
                placed_rows, used_scale, overflow = _layout_answer_in_box(
                    answer_text,
                    x1 - x0,
                    y1 - y0,
                    ink,
                    opts_dict,
                    opts,
                    base_size_pt=size_pt,
                    size_scale=size_scale,
                )
                cv.saveState()
                clip = cv.beginPath()
                clip.rect(x0, ph - y1, x1 - x0, y1 - y0)
                cv.clipPath(clip, stroke=0, fill=0)
                for box, dx, dy, color in placed_rows:
                    draw_box(cv, box, x0 + dx, y0 + dy, ph, color, opts["pen_weight"])
                cv.restoreState()
                if overflow:
                    overflow_warnings.append({
                        "id": f"overlay-overflow-{pid}",
                        "page": pg_num,
                        "status": "OVERFLOW",
                        "problem_id": pid,
                        "message": f"第 {pg_num} 页框区「{pid}」内容溢出，建议拉大区域或精简答案",
                    })
                records.append({
                    "page": pg_num,
                    "id": pid,
                    "rect_pt": [x0, y0, x1, y1],
                    "rows": len(placed_rows),
                    "used_size_scale": used_scale,
                    "overflow": overflow,
                })
            cv.showPage()
            cv.save()
            with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as ink_doc:
                page.show_pdf_page(page.rect, ink_doc, 0, overlay=True)

        pdf_bytes = src.tobytes(garbage=4, deflate=True)

    if realism["paper"] != "none" or realism["imaging"] != "none":
        pdf_bytes = paper_realism.apply_template_realism_pdf(
            pdf_bytes,
            paper=realism["paper"],
            imaging=realism["imaging"],
            seed=opts["seed"],
        )

    return {
        "pdf_bytes": pdf_bytes,
        "audit": {
            "mode": "template_overlay",
            "page_count": orig_pages,
            "realism": realism,
            "placements": records,
        },
        "preflight": {
            "ok": len(overflow_warnings) == 0,
            "error_count": 0,
            "warning_count": len(overflow_warnings),
            "missing_unique": [],
            "page_count": orig_pages,
            "issues": overflow_warnings,
            "overflow_warnings": overflow_warnings,
        },
    }
