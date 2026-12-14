"""轻量“个人笔迹补丁”采集模板生成、实拍透视切字、持久化管理与渲染融合引擎。

基于仓库既有依赖（PyMuPDF、Pillow、NumPy）并复用 `paper_geometry` 透视几何与
`paper_scan` 电子扫描去底漂白能力，提供端到端闭环：
1. 生成可打印 A4 网格采集纸 PDF（四角同心黑-白-黑定位靶标 + 编号方格 + 淡色基线），
   覆盖核心数字 `0-9`（每字 3 变体）、28 个高频数理运算符号（每符 2 变体）及
   “姓名 / 学号 / 自定义签名”长格；
2. 接收采集纸实拍图或扫描图，自动定位四角锚点完成精确透视拉直与去底漂白，逐格
   切分非空手写笔迹、去噪裁剪留白并估算基线偏移，以内容寻址形式落盘至
   `<user_data_dir>/glyph_patches/<patch_id>/`；
3. 通过 `attach_glyph_patch` 在渲染管线中按确定性伪随机挑选本人真实笔迹变体，
   匹配字号、基线、墨色及自然微幅缩放旋转融入页面；默认未启用时零影响。
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import re
import shutil
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from types import MethodType
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import paper_geometry, paper_scan
from .engine import Box, FontInk, Shape, stable_seed
from .project_store import (
    _RESERVED_WIN_NAMES,
    _atomic_write_bytes,
    _is_link_or_junction,
    _now_iso,
    get_user_data_dir,
)
from .rhythm_renderer import _PDF_LOCK

__all__ = [
    "PATCH_SCHEMA",
    "PATCH_SCHEMA_VERSION",
    "DIGIT_CHARS",
    "SYMBOL_CHARS",
    "EXTRA_SYMBOL_CHARS",
    "SIGNATURE_SLOTS",
    "TemplateSlot",
    "GlyphSample",
    "GlyphPatchPack",
    "validate_patch_id",
    "get_glyph_patches_dir",
    "build_template_layout",
    "get_template_spec_summary",
    "generate_collection_template_pdf",
    "import_glyph_patch_from_bytes",
    "list_glyph_patches",
    "get_glyph_patch",
    "load_glyph_patch_pack",
    "delete_glyph_patch",
    "render_patch_preview_png",
    "attach_glyph_patch",
]

PATCH_SCHEMA = "inkdraft/glyph-patch"
PATCH_SCHEMA_VERSION = "1.0"

A4_WIDTH_PT = 595.2756
A4_HEIGHT_PT = 841.8898
ANCHOR_INSET_PT = 26.0
ANCHOR_OUTER_PT = 20.0
ANCHOR_MID_PT = 12.0
ANCHOR_INNER_PT = 6.0

# 核心高频数字（每字 3 变体）与数理运算符号（每符 2 变体）
DIGIT_CHARS: tuple[str, ...] = tuple("0123456789")
SYMBOL_CHARS: tuple[str, ...] = (
    "+", "-", "×", "÷", "=", "(", ")", "[", "]", ".", ",", ":", "%",
    "≈", "≠", "≤", "≥", "√", "∫", "Σ", "Δ", "π", "α", "β", "γ", "λ", "μ", "σ",
)
EXTRA_SYMBOL_CHARS: tuple[str, ...] = ("±", "∞", "·", "°")
SIGNATURE_SLOTS: tuple[tuple[str, str], ...] = (
    ("__name__", "姓名（可选长格）"),
    ("__student_id__", "学号（可选长格）"),
    ("__signature__", "自定义签名（可选长格）"),
)

# 数学模式 Unicode 等价符号映射，提升公式渲染命中率。
_CHAR_EQUIV: dict[str, str] = {
    "−": "-",
    "∑": "Σ",
}

_SMALL_PUNCT = frozenset({".", ",", ":", "·", "°"})
_TALL_CHARS = frozenset({"(", ")", "[", "]", "√", "∫", "%"})
_MEDIUM_SYMBOLS = frozenset({"+", "-", "×", "÷", "=", "≈", "≠", "≤", "≥", "π", "α", "γ", "μ", "σ", "±", "∞"})

_PATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_GLYPH_FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\.png$")
_MAX_IMPORT_BYTES = 32 * 1024 * 1024
_MAX_IMPORT_PIXELS = 48_000_000
_MAX_PATCH_COUNT = 64
_WORK_DPI = 200
_WORK_WIDTH_PX = int(round(A4_WIDTH_PT * _WORK_DPI / 72.0))   # 1654
_WORK_HEIGHT_PX = int(round(A4_HEIGHT_PT * _WORK_DPI / 72.0))  # 2339


@dataclass(frozen=True)
class TemplateSlot:
    """采集纸上单个手写方格或签名长格的几何与语义定义（左上原点，单位 pt）。"""

    slot_id: str
    index: int
    char: str
    label: str
    variant: int
    kind: str  # "digit" | "symbol" | "signature"
    cell_rect: tuple[float, float, float, float]
    writing_rect: tuple[float, float, float, float]
    guide_baseline_y: float


@dataclass(frozen=True)
class GlyphSample:
    """已入库的单个手写字形透明掩膜元信息。"""

    slot_id: str
    char: str
    variant: int
    kind: str
    file: str
    sha256: str
    width_px: int
    height_px: int
    baseline_ratio: float
    height_em: float


class GlyphPatchPack:
    """内存中的个人笔迹补丁包，负责按字符确定性挑选变体与缓存透明掩膜。"""

    def __init__(self, manifest: dict[str, Any], patch_dir: Path):
        self.manifest = manifest
        self.patch_id: str = manifest["patch_id"]
        self.name: str = manifest["name"]
        self.content_sha256: str = manifest["content_sha256"]
        self.patch_dir = patch_dir
        self._chars: dict[str, list[GlyphSample]] = {}
        for ch, rows in (manifest.get("chars") or {}).items():
            samples = [
                GlyphSample(
                    slot_id=row["slot_id"],
                    char=ch,
                    variant=int(row["variant"]),
                    kind=str(row.get("kind", "symbol")),
                    file=str(row["file"]),
                    sha256=str(row["sha256"]),
                    width_px=int(row["width_px"]),
                    height_px=int(row["height_px"]),
                    baseline_ratio=float(row["baseline_ratio"]),
                    height_em=float(row["height_em"]),
                )
                for row in rows
            ]
            if samples:
                self._chars[ch] = samples
        self._images: dict[str, Image.Image] = {}

    def lookup_char(self, ch: str) -> str | None:
        if ch in self._chars:
            return ch
        mapped = _CHAR_EQUIV.get(ch)
        if mapped and mapped in self._chars:
            return mapped
        return None

    def pick_variant(self, ch: str, seed: int) -> tuple[GlyphSample, Image.Image] | None:
        key = self.lookup_char(ch)
        if key is None:
            return None
        variants = self._chars[key]
        rng = np.random.default_rng(stable_seed(seed, "glyph-patch-pick", self.patch_id, key))
        sample = variants[int(rng.integers(0, len(variants)))]
        img = self._load_image(sample)
        return sample, img

    def _load_image(self, sample: GlyphSample) -> Image.Image:
        cached = self._images.get(sample.file)
        if cached is not None:
            return cached
        if not _SAFE_GLYPH_FILE_RE.fullmatch(sample.file):
            raise ValueError(f"字形文件名非法：{sample.file}")
        glyph_path = self.patch_dir / "glyphs" / sample.file
        if _is_link_or_junction(glyph_path) or glyph_path.resolve().parent != (self.patch_dir / "glyphs").resolve():
            raise ValueError("字形文件路径越界")
        raw = glyph_path.read_bytes()
        with Image.open(io.BytesIO(raw)) as loaded:
            rgba = loaded.convert("RGBA")
        self._images[sample.file] = rgba
        return rgba


def validate_patch_id(patch_id: str) -> str:
    """校验个人笔迹补丁编号，阻断路径穿越及 Windows 保留设备名。"""
    if (
        not isinstance(patch_id, str)
        or not _PATCH_ID_RE.fullmatch(patch_id)
        or ".." in patch_id
        or _RESERVED_WIN_NAMES.match(patch_id)
    ):
        raise ValueError("glyph_patch_id 仅允许 1~64 位字母、数字、点、下划线与短横线，且不能使用保留名称")
    return patch_id


def get_glyph_patches_dir(data_dir: Path | str | None = None) -> Path:
    """返回 `%LOCALAPPDATA%\\InkDraft\\glyph_patches`（或覆盖数据目录）并防链接逃逸。"""
    root = get_user_data_dir(data_dir)
    target = root / "glyph_patches"
    if _is_link_or_junction(target):
        raise ValueError("个人笔迹补丁目录不能是符号链接或目录联接")
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def _patch_dir(patch_id: str, data_dir: Path | str | None = None) -> Path:
    validate_patch_id(patch_id)
    base = get_glyph_patches_dir(data_dir)
    target = base / patch_id
    if _is_link_or_junction(target) or target.resolve().parent != base:
        raise ValueError("笔迹补丁目录路径非法")
    return target


def _canonical_anchors_pt() -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]:
    return (
        (ANCHOR_INSET_PT, ANCHOR_INSET_PT),
        (A4_WIDTH_PT - ANCHOR_INSET_PT, ANCHOR_INSET_PT),
        (A4_WIDTH_PT - ANCHOR_INSET_PT, A4_HEIGHT_PT - ANCHOR_INSET_PT),
        (ANCHOR_INSET_PT, A4_HEIGHT_PT - ANCHOR_INSET_PT),
    )


def build_template_layout() -> list[TemplateSlot]:
    """构建 A4 采集纸的唯一坐标真源（生成 PDF 与拍照切字共用）。"""
    slots: list[TemplateSlot] = []
    cols = 10
    cell_w = 51.6
    col_gap = 2.2
    grid_w = cols * cell_w + (cols - 1) * col_gap
    x_start = (A4_WIDTH_PT - grid_w) * 0.5
    label_h = 13.0
    write_h = 39.0
    cell_h = label_h + write_h
    row_gap = 4.0

    seq = 0

    def add_grid_slot(row_y: float, col: int, ch: str, variant: int, kind: str) -> None:
        nonlocal seq
        seq += 1
        x0 = x_start + col * (cell_w + col_gap)
        y0 = row_y
        wx0, wy0 = x0, y0 + label_h
        wx1, wy1 = x0 + cell_w, y0 + cell_h
        guide_y = wy0 + write_h * 0.78
        slots.append(
            TemplateSlot(
                slot_id=f"s{seq:03d}",
                index=seq,
                char=ch,
                label=f"#{seq:02d}  {ch}",
                variant=variant,
                kind=kind,
                cell_rect=(x0, y0, x0 + cell_w, y0 + cell_h),
                writing_rect=(wx0, wy0, wx1, wy1),
                guide_baseline_y=guide_y,
            )
        )

    # 区块 1：核心数字 0-9 × 3 变体（3 行 × 10 列，y = 84 .. 248 pt）
    digit_top = 84.0
    for variant in range(1, 4):
        row_y = digit_top + (variant - 1) * (cell_h + row_gap)
        for col, ch in enumerate(DIGIT_CHARS):
            add_grid_slot(row_y, col, ch, variant, "digit")

    # 区块 2：28 个高频运算与数理符号 × 2 变体 + 4 个实用补充符（6 行 × 10 列，y = 276 .. 608 pt）
    sym_top = 276.0
    sym_entries: list[tuple[str, int]] = []
    for ch in SYMBOL_CHARS:
        sym_entries.append((ch, 1))
        sym_entries.append((ch, 2))
    for ch in EXTRA_SYMBOL_CHARS:
        sym_entries.append((ch, 1))
    for idx, (ch, variant) in enumerate(sym_entries):
        row = idx // cols
        col = idx % cols
        row_y = sym_top + row * (cell_h + row_gap)
        add_grid_slot(row_y, col, ch, variant, "symbol")

    # 区块 3：个人身份与签名长格（两行：第一行 姓名 + 学号，第二行 自定义签名，y = 638 .. 784 pt）
    sig_top = 638.0
    half_gap = 12.0
    half_w = (grid_w - half_gap) * 0.5
    sig_label_h = 14.0
    sig_write_h = 52.0
    sig_cell_h = sig_label_h + sig_write_h

    for idx, (slot_key, title) in enumerate(SIGNATURE_SLOTS):
        seq += 1
        if idx < 2:
            x0 = x_start + idx * (half_w + half_gap)
            y0 = sig_top
            w = half_w
        else:
            x0 = x_start
            y0 = sig_top + sig_cell_h + 10.0
            w = grid_w
        wx0, wy0 = x0, y0 + sig_label_h
        wx1, wy1 = x0 + w, y0 + sig_cell_h
        slots.append(
            TemplateSlot(
                slot_id=f"sig{idx + 1:02d}",
                index=seq,
                char=slot_key,
                label=title,
                variant=1,
                kind="signature",
                cell_rect=(x0, y0, x0 + w, y0 + sig_cell_h),
                writing_rect=(wx0, wy0, wx1, wy1),
                guide_baseline_y=wy0 + sig_write_h * 0.78,
            )
        )

    return slots


def get_template_spec_summary() -> dict[str, Any]:
    """返回采集纸模板的结构摘要，供工作室 UI 展示说明。"""
    slots = build_template_layout()
    return {
        "schema": PATCH_SCHEMA,
        "schema_version": PATCH_SCHEMA_VERSION,
        "page_size": "A4",
        "width_pt": A4_WIDTH_PT,
        "height_pt": A4_HEIGHT_PT,
        "digit_chars": list(DIGIT_CHARS),
        "digit_variants": 3,
        "symbol_chars": list(SYMBOL_CHARS),
        "symbol_variants": 2,
        "extra_symbol_chars": list(EXTRA_SYMBOL_CHARS),
        "signature_slots": [{"key": k, "label": lbl} for k, lbl in SIGNATURE_SLOTS],
        "total_slots": len(slots),
    }


def _draw_anchor(page: pymupdf.Page, cx: float, cy: float) -> None:
    """绘制高对比度同心黑-白-黑定位靶标（Finder Pattern）。"""
    for size, color in (
        (ANCHOR_OUTER_PT, (0.0, 0.0, 0.0)),
        (ANCHOR_MID_PT, (1.0, 1.0, 1.0)),
        (ANCHOR_INNER_PT, (0.0, 0.0, 0.0)),
    ):
        half = size * 0.5
        rect = pymupdf.Rect(cx - half, cy - half, cx + half, cy + half)
        page.draw_rect(rect, color=None, fill=color)


def generate_collection_template_pdf() -> bytes:
    """生成带四角高对比度定位靶标、清晰编号方格与淡基线的可打印 A4 采集纸 PDF。"""
    slots = build_template_layout()
    cjk_font = pymupdf.Font("cjk")
    with _PDF_LOCK, pymupdf.open() as doc:
        page = doc.new_page(width=A4_WIDTH_PT, height=A4_HEIGHT_PT)
        page.insert_font(fontname="F0", fontbuffer=cjk_font.buffer)

        # 四角定位锚点
        for ax, ay in _canonical_anchors_pt():
            _draw_anchor(page, ax, ay)

        # 页眉标题与简明指引
        title_tw = pymupdf.TextWriter(page.rect)
        title_text = "InkDraft Studio · 个人笔迹补丁采集纸 (v1.0)"
        title_len = cjk_font.text_length(title_text, fontsize=15.0)
        title_tw.append(((A4_WIDTH_PT - title_len) * 0.5, 32.0), title_text, font=cjk_font, fontsize=15.0)
        title_tw.write_text(page, color=(0.08, 0.12, 0.18))

        hint_tw = pymupdf.TextWriter(page.rect)
        hint_text = "请用深色签字笔在下方浅色方格内自然书写（贴近淡蓝虚线基线，勿压边框）；拍全四角黑框即可自动切字入库。"
        hint_len = cjk_font.text_length(hint_text, fontsize=8.8)
        hint_tw.append(((A4_WIDTH_PT - hint_len) * 0.5, 49.0), hint_text, font=cjk_font, fontsize=8.8)
        hint_tw.write_text(page, color=(0.30, 0.36, 0.44))

        # 分区小标题
        sec_tw = pymupdf.TextWriter(page.rect)
        for sec_y, sec_title in (
            (76.0, "一、常用数字 0–9（每字书写 3 遍自然变体）"),
            (268.0, "二、高频运算与数理符号（每符号书写 2 遍，含扩展符号）"),
            (630.0, "三、个人身份与自定义签名（可选填写）"),
        ):
            sec_tw.append((30.0, sec_y), sec_title, font=cjk_font, fontsize=9.5)
        sec_tw.write_text(page, color=(0.14, 0.24, 0.38))

        # 浅青灰色边框与淡蓝虚线参考基线，便于切字时安全过滤。
        border_col = (0.68, 0.78, 0.86)
        label_bg = (0.94, 0.96, 0.99)
        label_fg = (0.28, 0.38, 0.50)
        guide_col = (0.82, 0.89, 0.95)

        lbl_tw = pymupdf.TextWriter(page.rect)
        for slot in slots:
            cx0, cy0, cx1, cy1 = slot.cell_rect
            wx0, wy0, wx1, wy1 = slot.writing_rect
            # 顶部标签栏底色
            page.draw_rect(pymupdf.Rect(cx0, cy0, cx1, wy0), color=border_col, fill=label_bg, width=0.5)
            # 书写区浅色外框
            page.draw_rect(pymupdf.Rect(wx0, wy0, wx1, wy1), color=border_col, fill=None, width=0.6)
            # 书写区内部淡蓝虚线参考基线
            page.draw_line(
                pymupdf.Point(wx0 + 2.5, slot.guide_baseline_y),
                pymupdf.Point(wx1 - 2.5, slot.guide_baseline_y),
                color=guide_col,
                width=0.45,
                dashes="[2 2] 0",
            )
            # 标签文字
            font_sz = 8.4 if slot.kind == "signature" else 8.8
            tw_len = cjk_font.text_length(slot.label, fontsize=font_sz)
            lx = cx0 + (cx1 - cx0 - tw_len) * 0.5
            ly = wy0 - 3.0
            lbl_tw.append((lx, ly), slot.label, font=cjk_font, fontsize=font_sz)
        lbl_tw.write_text(page, color=label_fg)

        # 页脚版本标记（避开底部左右锚点）
        foot_tw = pymupdf.TextWriter(page.rect)
        foot_text = "InkDraft Glyph Patch Sheet v1.0 · A4 · 请勿裁剪四角定位黑框"
        foot_len = cjk_font.text_length(foot_text, fontsize=8.0)
        foot_tw.append(((A4_WIDTH_PT - foot_len) * 0.5, A4_HEIGHT_PT - 22.0), foot_text, font=cjk_font, fontsize=8.0)
        foot_tw.write_text(page, color=(0.45, 0.50, 0.58))

        return doc.tobytes(no_new_id=True, deflate=True)


def _decode_input_image(raw_bytes: bytes, filename: str = "") -> Image.Image:
    """安全解码实拍图片或单页 PDF 为 RGB Pillow 图像，阻断解压炸弹。"""
    if not raw_bytes or len(raw_bytes) > _MAX_IMPORT_BYTES:
        raise ValueError(f"采集纸图像大小须在 1 字节到 {_MAX_IMPORT_BYTES // (1024 * 1024)} MB 之间")
    is_pdf = raw_bytes.startswith(b"%PDF-") or filename.lower().endswith(".pdf")
    if is_pdf:
        with _PDF_LOCK, pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            if len(doc) < 1:
                raise ValueError("上传的 PDF 没有任何页面")
            page = doc[0]
            pix = page.get_pixmap(dpi=_WORK_DPI, colorspace=pymupdf.csRGB, alpha=False)
            if pix.width * pix.height > _MAX_IMPORT_PIXELS:
                raise ValueError("PDF 页面像素超出处理预算")
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_IMPORT_PIXELS
    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            if src.width * src.height > _MAX_IMPORT_PIXELS:
                raise ValueError("上传图像像素超出处理预算")
            if getattr(src, "n_frames", 1) > 1:
                src.seek(0)
            img = ImageOps.exif_transpose(src)
            if "A" in img.getbands() or "transparency" in img.info:
                matte = Image.new("RGBA", img.size, (255, 255, 255, 255))
                img = Image.alpha_composite(matte, img.convert("RGBA"))
            rgb = img.convert("RGB")
            if max(rgb.size) > 3600:
                rgb.thumbnail((3600, 3600), Image.Resampling.LANCZOS)
            return rgb
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"无法解析采集纸图像：{exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def _find_anchor_in_roi(gray: np.ndarray, roi_x0: int, roi_y0: int, roi_x1: int, roi_y1: int, expected_size: float) -> tuple[float, float] | None:
    """在角落 ROI 内定位同心黑-白-黑靶标并输出亚像素质心坐标。"""
    patch = gray[roi_y0:roi_y1, roi_x0:roi_x1]
    ph, pw = patch.shape
    if ph < 12 or pw < 12:
        return None
    p10, p90 = np.percentile(patch, (5, 92))
    if p90 - p10 < 40.0:
        return None
    thresh = float(p10 + (p90 - p10) * 0.45)
    dark = patch < thresh
    visited = np.zeros_like(dark, dtype=bool)

    min_side = max(7.0, expected_size * 0.42)
    max_side = min(min(pw, ph) * 0.92, expected_size * 2.45)
    best_score = -1.0
    best_center: tuple[float, float] | None = None

    ys, xs = np.nonzero(dark)
    if xs.size == 0:
        return None

    # 仅按步长采样种子像素启动连通域搜索，大幅提升大 ROI 检索速度。
    for sy, sx in zip(ys[::4], xs[::4]):
        if visited[sy, sx]:
            continue
        q = deque([(int(sy), int(sx))])
        visited[sy, sx] = True
        min_x = max_x = int(sx)
        min_y = max_y = int(sy)
        count = 0
        while q:
            y, x = q.popleft()
            count += 1
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < ph and 0 <= nx < pw and dark[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))

        bw = max_x - min_x + 1
        bh = max_y - min_y + 1
        if not (min_side <= bw <= max_side and min_side <= bh <= max_side):
            continue
        aspect = bw / max(1, bh)
        if not 0.62 <= aspect <= 1.60:
            continue
        box_area = bw * bh
        fill_ratio = count / max(1, box_area)
        # 同心黑-白-黑靶标的外黑框面积占比理论约为 (20^2 - 12^2)/20^2 = 0.64。
        if not 0.35 <= fill_ratio <= 0.85:
            continue

        # 验证内部同心结构：中心 28% 处须暗，中环 38%~58% 处须亮。
        sub = patch[min_y:max_y + 1, min_x:max_x + 1]
        sh, sw = sub.shape
        yy, xx = np.mgrid[0:sh, 0:sw]
        nx_c = np.abs((xx + 0.5) / sw - 0.5) * 2.0
        ny_c = np.abs((yy + 0.5) / sh - 0.5) * 2.0
        cheb = np.maximum(nx_c, ny_c)
        center_zone = cheb <= 0.28
        ring_zone = (cheb >= 0.36) & (cheb <= 0.58)
        outer_zone = cheb >= 0.68
        if not (center_zone.any() and ring_zone.any() and outer_zone.any()):
            continue
        c_mean = float(sub[center_zone].mean())
        r_mean = float(sub[ring_zone].mean())
        o_mean = float(sub[outer_zone].mean())
        contrast = min(r_mean - c_mean, r_mean - o_mean)
        if contrast < 35.0:
            continue
        size_err = abs(math.sqrt(bw * bh) - expected_size) / max(1.0, expected_size)
        score = contrast - 30.0 * abs(1.0 - aspect) - 20.0 * size_err
        if score > best_score:
            best_score = score
            # 使用反转灰度加权质心达到亚像素级中心定位。
            weights = np.clip(p90 - sub, 0.0, 255.0)
            outer_weights = np.where(cheb >= 0.55, weights, 0.0)
            w_sum = float(outer_weights.sum())
            if w_sum > 1e-6:
                cx_local = float((outer_weights * (xx + 0.5)).sum() / w_sum)
                cy_local = float((outer_weights * (yy + 0.5)).sum() / w_sum)
            else:
                cx_local, cy_local = sw * 0.5, sh * 0.5
            best_center = (float(roi_x0 + min_x + cx_local), float(roi_y0 + min_y + cy_local))
    return best_center


def _detect_four_anchors(image: Image.Image) -> tuple[tuple[float, float], ...] | None:
    """在图像四个角落象限内检索四个同心定位靶标的精确像素中心。"""
    w, h = image.size
    scale = min(1.0, 1240.0 / max(w, h))
    sw, sh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    small = image.resize((sw, sh), Image.Resampling.BILINEAR) if scale < 1.0 else image
    gray = np.asarray(small.convert("L"), dtype=np.float32)

    expected_size = ANCHOR_OUTER_PT / A4_WIDTH_PT * sw
    rx = max(32, int(round(sw * 0.26)))
    ry = max(32, int(round(sh * 0.24)))
    rois = (
        (0, 0, rx, ry),
        (sw - rx, 0, sw, ry),
        (sw - rx, sh - ry, sw, sh),
        (0, sh - ry, rx, sh),
    )
    found: list[tuple[float, float]] = []
    for x0, y0, x1, y1 in rois:
        pt = _find_anchor_in_roi(gray, x0, y0, x1, y1, expected_size)
        if pt is None:
            return None
        found.append((pt[0] / scale, pt[1] / scale))
    try:
        paper_geometry.validate_quad(found, normalized=False)
    except ValueError:
        return None
    return tuple(found)


def _rectify_collection_sheet(image: Image.Image) -> tuple[Image.Image, str]:
    """将采集纸实拍或扫描图对齐到标准 200 DPI A4 坐标系，返回校正图与定位方式。"""
    work_size = (_WORK_WIDTH_PX, _WORK_HEIGHT_PX)
    canonical_px = tuple(
        (ax * _WORK_DPI / 72.0, ay * _WORK_DPI / 72.0)
        for ax, ay in _canonical_anchors_pt()
    )

    # 1. 先直接在原图四角寻找同心定位靶标（扫描件或略斜实拍直接一次单应精确对齐）。
    direct_anchors = _detect_four_anchors(image)
    if direct_anchors is not None:
        coeffs = paper_geometry.solve_perspective_coeffs(direct_anchors, canonical_px)
        rectified = image.transform(work_size, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)
        return rectified, "anchors_direct"

    # 2. 若含桌面背景或大倾角，先调用 paper_geometry.detect_paper_quad 做粗纸面拉直，再精定位四角靶标。
    quad = paper_geometry.detect_paper_quad(image)
    is_fallback = quad == paper_geometry._DEFAULT_FALLBACK_QUAD
    if not is_fallback:
        coarse = paper_geometry.rectify_paper_image(image, quad, flatten_lighting=False)
        coarse_anchors = _detect_four_anchors(coarse)
        if coarse_anchors is not None:
            # 将粗拉直图上的亚像素锚点反投影回原图，一次单应映射避免两次重采样模糊。
            coarse_rect = ((0.0, 0.0), (float(coarse.width), 0.0), (float(coarse.width), float(coarse.height)), (0.0, float(coarse.height)))
            orig_corners = tuple((x * image.width, y * image.height) for x, y in quad)
            h_coarse_to_orig = paper_geometry.solve_homography(orig_corners, coarse_rect)
            orig_anchors: list[tuple[float, float]] = []
            for cx, cy in coarse_anchors:
                vec = h_coarse_to_orig @ np.array([cx, cy, 1.0], dtype=np.float64)
                orig_anchors.append((float(vec[0] / vec[2]), float(vec[1] / vec[2])))
            try:
                paper_geometry.validate_quad(orig_anchors, normalized=False)
                coeffs = paper_geometry.solve_perspective_coeffs(orig_anchors, canonical_px)
                rectified = image.transform(work_size, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)
                return rectified, "paper_quad_then_anchors"
            except ValueError:
                coeffs = paper_geometry.solve_perspective_coeffs(coarse_anchors, canonical_px)
                rectified = coarse.transform(work_size, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)
                return rectified, "paper_quad_then_anchors"
        return coarse.resize(work_size, Image.Resampling.LANCZOS), "paper_quad_fallback"

    # 3. 最终降级：直接按标准尺寸缩放（适用于已被裁切的纯白电子图）。
    return image.resize(work_size, Image.Resampling.LANCZOS), "direct_resize"


def _remove_small_noise_components(mask: np.ndarray, *, min_area: int) -> np.ndarray:
    """去除面积低于阈值的孤立椒盐噪点连通域，保留主体笔画与合法标点。"""
    h, w = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    cleaned = np.zeros_like(mask, dtype=bool)
    ys, xs = np.nonzero(mask)
    for sy, sx in zip(ys, xs):
        if visited[sy, sx]:
            continue
        q = deque([(int(sy), int(sx))])
        visited[sy, sx] = True
        pixels: list[tuple[int, int]] = []
        while q:
            y, x = q.popleft()
            pixels.append((y, x))
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))
        if len(pixels) >= min_area:
            for py, px in pixels:
                cleaned[py, px] = True
    return cleaned


def _extract_slot_glyph(
    bleached_rgb: np.ndarray,
    slot: TemplateSlot,
) -> tuple[Image.Image, float, float] | None:
    """从漂白后的标准采集图中切分单个书写格，返回透明掩膜 PNG、基线比和推荐字高 em。"""
    pt_to_px = _WORK_DPI / 72.0
    wx0, wy0, wx1, wy1 = slot.writing_rect
    inset_px = max(5, int(round(3.2 * pt_to_px)))
    x0 = max(0, int(round(wx0 * pt_to_px)) + inset_px)
    y0 = max(0, int(round(wy0 * pt_to_px)) + inset_px)
    x1 = min(bleached_rgb.shape[1], int(round(wx1 * pt_to_px)) - inset_px)
    y1 = min(bleached_rgb.shape[0], int(round(wy1 * pt_to_px)) - inset_px)
    if x1 - x0 < 10 or y1 - y0 < 10:
        return None

    cell = bleached_rgb[y0:y1, x0:x1].astype(np.float32)
    # 浅蓝虚线参考基线通常 R < B 且最暗通道仍较高（> 185），优先抑制此类印刷辅助线。
    r_ch, g_ch, b_ch = cell[:, :, 0], cell[:, :, 1], cell[:, :, 2]
    min_ch = np.minimum(np.minimum(r_ch, g_ch), b_ch)
    is_faint_guide = (min_ch > 170.0) & ((b_ch - r_ch) > 10.0)
    darkness = (255.0 - min_ch) / 255.0
    darkness = np.where(is_faint_guide, 0.0, darkness)

    peak = float(darkness.max())
    if peak < 0.24:
        return None

    # 对每个方格按自身峰值构建自适应核心阈值，兼顾淡墨与重墨。
    core_thresh = max(0.18, min(0.36, peak * 0.34))
    raw_mask = darkness >= core_thresh
    min_comp = 4 if slot.char in _SMALL_PUNCT else 10
    clean_mask = _remove_small_noise_components(raw_mask, min_area=min_comp)

    min_total_px = 4 if slot.char in _SMALL_PUNCT else (18 if slot.kind == "signature" else 14)
    if int(clean_mask.sum()) < min_total_px:
        return None

    # 对保留掩膜适度膨胀 2px 以保住边缘抗锯齿半透明墨迹。
    dilated = np.asarray(
        Image.fromarray(clean_mask.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(5)),
        dtype=np.uint8,
    ) > 0
    ys, xs = np.nonzero(clean_mask)
    cy0 = max(0, int(ys.min()) - 2)
    cy1 = min(cell.shape[0], int(ys.max()) + 3)
    cx0 = max(0, int(xs.min()) - 2)
    cx1 = min(cell.shape[1], int(xs.max()) + 3)

    crop_dark = darkness[cy0:cy1, cx0:cx1]
    crop_keep = dilated[cy0:cy1, cx0:cx1]
    # 连续抗锯齿 Alpha 掩膜：将 [0.08, high] 柔和映射到 [0, 255]，核心笔画饱满、边缘细腻。
    high_ref = max(0.55, float(np.percentile(crop_dark[crop_keep], 88)))
    alpha_f = np.clip((crop_dark - 0.06) / max(0.22, high_ref - 0.06), 0.0, 1.0)
    alpha_f = np.where(crop_keep, alpha_f, 0.0)
    alpha_u8 = np.rint(alpha_f * 255.0).astype(np.uint8)
    if int((alpha_u8 > 24).sum()) < min_total_px:
        return None

    rgba = np.zeros((alpha_u8.shape[0], alpha_u8.shape[1], 4), dtype=np.uint8)
    rgba[:, :, :3] = 24
    rgba[:, :, 3] = alpha_u8
    glyph_img = Image.fromarray(rgba, mode="RGBA")

    # 估算基线位置与标准 em 高度比例。
    guide_y_in_cell = slot.guide_baseline_y * pt_to_px - y0
    crop_h = float(alpha_u8.shape[0])
    raw_baseline_ratio = (guide_y_in_cell - cy0) / max(1.0, crop_h)
    # 若用户写得明显偏离参考基线，自动钳位至合理范围防止字符飞出文字行。
    if slot.char in _SMALL_PUNCT:
        baseline_ratio = float(np.clip(raw_baseline_ratio, -0.35, 1.50))
    else:
        baseline_ratio = float(np.clip(raw_baseline_ratio, 0.58, 1.18))

    # 书写框有效书写高度（假设标准数字/大写约占书写框高度的 64%）。
    writing_h_px = (wy1 - wy0) * pt_to_px
    nominal_em_px = max(12.0, writing_h_px * 0.64)
    raw_height_em = crop_h / nominal_em_px
    if slot.char in _SMALL_PUNCT:
        height_em = float(np.clip(raw_height_em, 0.16, 0.56))
    elif slot.char in _TALL_CHARS:
        height_em = float(np.clip(raw_height_em, 0.85, 1.28))
    elif slot.char in _MEDIUM_SYMBOLS:
        height_em = float(np.clip(raw_height_em, 0.42, 0.92))
    elif slot.kind == "signature":
        height_em = float(np.clip(raw_height_em, 0.80, 1.50))
    else:
        height_em = float(np.clip(raw_height_em, 0.72, 1.08))

    return glyph_img, round(baseline_ratio, 4), round(height_em, 4)


def import_glyph_patch_from_bytes(
    image_bytes: bytes,
    *,
    name: str = "我的个人笔迹",
    filename: str = "sheet.png",
    data_dir: Path | str | None = None,
    bleach_strength: float = 0.72,
) -> dict[str, Any]:
    """从采集纸实拍或扫描图切分字形，生成内容寻址补丁包并落盘保存。"""
    clean_name = str(name or "").strip()[:80] or "我的个人笔迹"
    rgb_img = _decode_input_image(image_bytes, filename)
    rectified, alignment_mode = _rectify_collection_sheet(rgb_img)
    bleached = paper_scan.bleach_to_electronic_scan(rectified, bleach_strength=bleach_strength)
    bleached_arr = np.asarray(bleached, dtype=np.uint8)

    slots = build_template_layout()
    extracted_glyphs: list[tuple[TemplateSlot, bytes, int, int, float, float, str]] = []
    hasher = hashlib.sha256()

    for slot in slots:
        res = _extract_slot_glyph(bleached_arr, slot)
        if res is None:
            continue
        glyph_img, baseline_ratio, height_em = res
        buf = io.BytesIO()
        glyph_img.save(buf, format="PNG", optimize=False)
        png_bytes = buf.getvalue()
        digest = hashlib.sha256(png_bytes).hexdigest()
        hasher.update(f"{slot.slot_id}:{slot.char}:{digest}:{baseline_ratio}:{height_em}\n".encode("utf-8"))
        extracted_glyphs.append((slot, png_bytes, glyph_img.width, glyph_img.height, baseline_ratio, height_em, digest))

    if not extracted_glyphs:
        raise ValueError("未在采集纸方格内检测到有效手写笔迹，请确认已清晰填写并拍全四角定位黑框")

    content_sha256 = hasher.hexdigest()
    patch_id = f"patch-{content_sha256[:12]}"
    validate_patch_id(patch_id)

    base_dir = get_glyph_patches_dir(data_dir)
    existing = [p for p in base_dir.iterdir() if p.is_dir() and not _is_link_or_junction(p)]
    target_dir = _patch_dir(patch_id, data_dir)
    if not target_dir.exists() and len(existing) >= _MAX_PATCH_COUNT:
        raise ValueError(f"个人笔迹补丁数量已达上限（{_MAX_PATCH_COUNT} 套），请先删除旧补丁")

    glyphs_dir = target_dir / "glyphs"
    glyphs_dir.mkdir(parents=True, exist_ok=True)

    chars_map: dict[str, list[dict[str, Any]]] = {}
    signatures_map: dict[str, dict[str, Any]] = {}
    for slot, png_bytes, w_px, h_px, baseline_ratio, height_em, digest in extracted_glyphs:
        fname = f"{digest[:16]}_{slot.slot_id}.png"
        _atomic_write_bytes(glyphs_dir / fname, png_bytes)
        entry = {
            "slot_id": slot.slot_id,
            "variant": slot.variant,
            "kind": slot.kind,
            "file": fname,
            "sha256": digest,
            "width_px": w_px,
            "height_px": h_px,
            "baseline_ratio": baseline_ratio,
            "height_em": height_em,
        }
        if slot.kind == "signature":
            signatures_map[slot.char] = entry
        else:
            chars_map.setdefault(slot.char, []).append(entry)

    now = _now_iso()
    created_at = now
    manifest_path = target_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("created_at"), str):
                created_at = old["created_at"]
        except (OSError, json.JSONDecodeError):
            pass

    glyph_count = sum(len(v) for v in chars_map.values())
    manifest: dict[str, Any] = {
        "schema": PATCH_SCHEMA,
        "schema_version": PATCH_SCHEMA_VERSION,
        "patch_id": patch_id,
        "name": clean_name,
        "created_at": created_at,
        "updated_at": now,
        "content_sha256": content_sha256,
        "alignment_mode": alignment_mode,
        "glyph_count": glyph_count,
        "char_count": len(chars_map),
        "signature_count": len(signatures_map),
        "chars": chars_map,
        "signatures": signatures_map,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _atomic_write_bytes(manifest_path, manifest_bytes)
    return _patch_summary(manifest)


def _patch_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    chars = manifest.get("chars") or {}
    signatures = manifest.get("signatures") or {}
    return {
        "patch_id": manifest["patch_id"],
        "name": manifest["name"],
        "created_at": manifest.get("created_at", ""),
        "updated_at": manifest.get("updated_at", ""),
        "content_sha256": manifest["content_sha256"],
        "alignment_mode": manifest.get("alignment_mode", "unknown"),
        "glyph_count": int(manifest.get("glyph_count", sum(len(v) for v in chars.values()))),
        "char_count": int(manifest.get("char_count", len(chars))),
        "signature_count": int(manifest.get("signature_count", len(signatures))),
        "chars_list": list(chars.keys()),
        "has_signatures": bool(signatures),
        "signatures_keys": list(signatures.keys()),
    }


def list_glyph_patches(data_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """列出当前用户数据目录中全部个人笔迹补丁摘要，按更新时间倒序排列。"""
    base_dir = get_glyph_patches_dir(data_dir)
    rows: list[dict[str, Any]] = []
    for entry in sorted(base_dir.iterdir(), key=lambda p: p.name):
        if _is_link_or_junction(entry) or not entry.is_dir():
            continue
        manifest_path = entry / "manifest.json"
        if not manifest_path.is_file() or _is_link_or_junction(manifest_path):
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest, dict) and manifest.get("schema") == PATCH_SCHEMA:
                rows.append(_patch_summary(manifest))
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
    rows.sort(key=lambda item: (item.get("updated_at", ""), item.get("patch_id", "")), reverse=True)
    return rows


def get_glyph_patch(patch_id: str, data_dir: Path | str | None = None) -> dict[str, Any]:
    """读取指定笔迹补丁的完整清单与摘要信息。"""
    target_dir = _patch_dir(patch_id, data_dir)
    manifest_path = target_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"找不到个人笔迹补丁：{patch_id}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema") != PATCH_SCHEMA:
        raise ValueError(f"个人笔迹补丁清单格式无效：{patch_id}")
    return {**_patch_summary(manifest), "manifest": manifest}


def load_glyph_patch_pack(patch_id: str, data_dir: Path | str | None = None) -> GlyphPatchPack:
    """加载可参与渲染融合的 `GlyphPatchPack` 实例。"""
    detail = get_glyph_patch(patch_id, data_dir)
    return GlyphPatchPack(detail["manifest"], _patch_dir(patch_id, data_dir))


def delete_glyph_patch(patch_id: str, data_dir: Path | str | None = None) -> bool:
    """删除指定个人笔迹补丁包及其字形掩膜目录。"""
    target_dir = _patch_dir(patch_id, data_dir)
    if not target_dir.exists():
        return False
    shutil.rmtree(target_dir)
    return True


def render_patch_preview_png(patch_id: str, data_dir: Path | str | None = None) -> bytes:
    """将补丁内全部已采集字形拼成白底清晰网格预览图 PNG，便于人工抽检切字质量。"""
    pack = load_glyph_patch_pack(patch_id, data_dir)
    items: list[tuple[str, Image.Image]] = []
    for ch, samples in pack._chars.items():
        for s in samples:
            items.append((f"{ch} #{s.variant}", pack._load_image(s)))

    sig_meta = pack.manifest.get("signatures") or {}
    sig_short = {"__name__": "姓名格", "__student_id__": "学号格", "__signature__": "签名格"}
    for key, row in sig_meta.items():
        sample = GlyphSample(
            slot_id=row["slot_id"], char=key, variant=1, kind="signature",
            file=row["file"], sha256=row["sha256"], width_px=row["width_px"],
            height_px=row["height_px"], baseline_ratio=row["baseline_ratio"], height_em=row["height_em"],
        )
        items.append((sig_short.get(key, key), pack._load_image(sample)))

    cols = 10
    cell_w, cell_h = 92, 92
    label_h = 22
    pad = 16
    rows = max(1, math.ceil(len(items) / cols))
    w = pad * 2 + cols * cell_w
    h = pad * 2 + rows * cell_h
    sheet = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(io.BytesIO(bytes(pymupdf.Font("cjk").buffer)), 13)
    except Exception:
        font = ImageFont.load_default()

    for idx, (lbl, glyph_rgba) in enumerate(items):
        r, c = divmod(idx, cols)
        x0 = pad + c * cell_w
        y0 = pad + r * cell_h
        draw.rectangle((x0 + 3, y0 + 3, x0 + cell_w - 3, y0 + cell_h - 3), outline=(212, 222, 234, 255), fill=(250, 252, 255, 255))
        draw.text((x0 + 8, y0 + 5), lbl[:10], fill=(70, 88, 110, 255), font=font)
        max_w = cell_w - 18
        max_h = cell_h - label_h - 14
        ratio = min(max_w / max(1, glyph_rgba.width), max_h / max(1, glyph_rgba.height), 1.0)
        nw = max(1, int(round(glyph_rgba.width * ratio)))
        nh = max(1, int(round(glyph_rgba.height * ratio)))
        thumb = glyph_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        # 用蓝黑墨色渲染预览，视觉清晰。
        colored = Image.new("RGBA", thumb.size, (22, 34, 52, 255))
        colored.putalpha(thumb.getchannel("A"))
        tx = x0 + (cell_w - nw) // 2
        ty = y0 + label_h + (cell_h - label_h - nh) // 2
        sheet.alpha_composite(colored, dest=(tx, ty))

    buf = io.BytesIO()
    sheet.convert("RGB").save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def _build_patched_glyph_box(
    ch: str,
    sample: GlyphSample,
    glyph_img: Image.Image,
    patch_id: str,
    size: float,
    seed: int,
    natural: float,
) -> Box:
    """将透明掩膜字形按当前字号、基线与自然微抖封装为矢量管线兼容的 `Box`。"""
    rng = np.random.default_rng(stable_seed(seed, "glyph-patch-draw", patch_id, sample.slot_id, ch))
    scale_jitter = 1.0 + float(np.clip(rng.normal(0.0, 0.025) * natural, -0.07, 0.07))
    angle_deg = float(np.clip(rng.normal(0.0, 1.5) * natural, -4.5, 4.5))

    work_img = glyph_img
    if abs(angle_deg) > 0.15:
        work_img = glyph_img.rotate(angle_deg, resample=Image.Resampling.BICUBIC, expand=True)

    target_h = max(1.5, size * sample.height_em * scale_jitter)
    aspect = work_img.width / max(1, work_img.height)
    target_w = max(1.0, target_h * aspect)

    baseline = max(size * 0.86, target_h * sample.baseline_ratio + 0.35)
    top_y = baseline - target_h * sample.baseline_ratio
    if top_y < 0.25:
        shift = 0.25 - top_y
        top_y += shift
        baseline += shift
    pad_x = max(0.35, size * 0.03)

    # 按顺时针 [tl, tr, br, bl] 存储四角点，使后续缩放/行旋转可精确还原朝向。
    quad = np.array(
        [
            [pad_x, top_y],
            [pad_x + target_w, top_y],
            [pad_x + target_w, top_y + target_h],
            [pad_x, top_y + target_h],
        ],
        dtype=float,
    )
    box_w = max(target_w + 2.0 * pad_x, size * 0.15)
    box_h = max(size * 1.18, top_y + target_h + 0.3)
    record = {
        "char": ch,
        "source": f"glyph-patch:{patch_id}",
        "slot_id": sample.slot_id,
        "variant": sample.variant,
        "seed": seed,
        "nominal_size_pt": size,
        "angle_deg": angle_deg,
        "scale_jitter": scale_jitter,
    }
    return Box(box_w, box_h, baseline, [Shape([quad], image=work_img)], [record])


def attach_glyph_patch(
    ink: FontInk,
    patch_id: str | None,
    *,
    data_dir: Path | str | None = None,
) -> FontInk:
    """返回绑定了个人笔迹补丁的浅拷贝 `FontInk`；未指定补丁时原样返回以保零漂移。"""
    if not patch_id:
        return ink
    validate_patch_id(patch_id)
    pack = load_glyph_patch_pack(patch_id, data_dir)

    cloned = copy.copy(ink)
    if getattr(ink, "math_ink", None) is not None:
        cloned.math_ink = copy.copy(ink.math_ink)

    def _wrap_provider(target: FontInk, original: FontInk) -> None:
        orig_func = original.glyph.__func__ if "glyph" in vars(original) else type(original).glyph

        def patched_glyph(self, ch, size, seed, natural=1.0, preview=False, math_mode=False):
            picked = pack.pick_variant(ch, seed)
            if picked is not None:
                sample, img = picked
                return _build_patched_glyph_box(ch, sample, img, pack.patch_id, size, seed, natural)
            return orig_func(self, ch, size, seed, natural, preview, math_mode)

        target.glyph = MethodType(patched_glyph, target)

    _wrap_provider(cloned, ink)
    if getattr(cloned, "math_ink", None) is not None and cloned.math_ink is not cloned:
        _wrap_provider(cloned.math_ink, ink.math_ink)

    cloned.glyph_patch_id = pack.patch_id
    cloned.glyph_patch_sha256 = pack.content_sha256
    return cloned
