"""零 OpenCV 依赖的高仿真纸墨与拍照/扫描后处理层（不修改源矢量 PDF）。

基于 PyMuPDF + NumPy + Pillow 独立读取源矢量 PDF，提取墨迹通道并叠加：
1. 纸底物理纹理（纯白微纤维纸 / 与行距对齐的横线作业纸 / 5mm 方格纸）；
2. 签字笔墨迹质感（亚像素微渗、纸纤维吸收与交叉笔画自然叠深）；
3. 自然成像预设（none 仅纸墨 / clean-scan 清爽扫描件 / desk-photo 克制自然桌面俯拍）。

所有随机过程均由固定 seed 驱动，保证逐像素可复现。
"""

from __future__ import annotations

import hashlib
import io
import math
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageOps

from . import paper_geometry, paper_library
from .rhythm_renderer import DEFAULT_EXPORT_DPI, _MAX_ZIP_PIXELS, _PDF_LOCK, _page_pixels

PAPER_PRESETS = ("none", "white-paper", "lined-paper", "grid-paper")
IMAGING_PRESETS = ("none", "clean-scan", "desk-photo")
# A4 在公开接口最高 300 DPI 下约为 870 万像素。浮点纸墨缓冲需单独限额。
_MAX_REALISM_PIXELS = 9_000_000
_MAX_PAPER_SOURCE_PIXELS = 25_000_000


def _validate_paper_layout(dpi, leading, top, header, left):
    if type(dpi) is not int or not 1 <= dpi <= 300:
        raise ValueError("纸墨分辨率须为 1 到 300 之间的整数")
    if type(leading) not in (float, int) or not 0 < leading <= 5000:
        raise ValueError("纸张行距须为不超过 5000 pt 的正数")
    if any(type(v) not in (float, int) or not 0 <= v <= 5000 for v in (top, header, left)):
        raise ValueError("纸张边距和身份栏高度须在 0 到 5000 pt 之间")


def compute_snap_first_line_pt(layout: Mapping[str, Any], header: Any, page_no: int = 1) -> float | None:
    """根据自由排版参数计算内置横线纸首条横线纵坐标，未启用网格对齐时返回 None。"""
    if not layout.get("snap_to_lines"):
        return None
    first_top = layout.get("first_page_margin_top_pt")
    top = float(first_top if page_no == 1 and first_top is not None else layout.get("margin_top_pt", 22.0))
    text_size = float(layout.get("text_size_pt", 15.0))
    has_header = bool(str(header or "").strip())
    placement = layout.get("header_placement", "above")
    header_space = (float(layout.get("header_height_pt", 26.0)) + 8.0) if (has_header and placement == "above") else 0.0
    return top + header_space + text_size * 0.85



def _rng_for(*parts) -> np.random.Generator:
    digest = hashlib.sha256("|".join(map(str, parts)).encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def _smooth_noise(height: int, width: int, scale: int, rng: np.random.Generator) -> np.ndarray:
    """使用 Pillow 双三次插值生成平滑低频二维噪声场（范围约 [-1, 1]）。"""
    sh = max(2, int(math.ceil(height / max(scale, 1))))
    sw = max(2, int(math.ceil(width / max(scale, 1))))
    grid = rng.normal(0.0, 1.0, (sh, sw)).astype(np.float32)
    pil = Image.fromarray(grid).resize((width, height), resample=Image.Resampling.BICUBIC)
    up = np.array(pil, dtype=np.float32, copy=True)
    std = float(np.std(up))
    if std > 1e-6:
        up /= std
    return np.clip(up * 0.45, -1.0, 1.0)


def _blur_channel(arr: np.ndarray, radius: float) -> np.ndarray:
    """对单通道 float32 数组（0..1）做高斯模糊。"""
    if radius <= 0.05:
        return arr
    scaled = np.clip(arr * 255.0, 0.0, 255.0).astype(np.uint8)
    blurred = Image.fromarray(scaled).filter(ImageFilter.GaussianBlur(radius=radius))
    return np.asarray(blurred, dtype=np.float32) / 255.0


def generate_paper_background(
    width_px: int,
    height_px: int,
    *,
    paper: str = "white-paper",
    dpi: int = 200,
    leading_pt: float = 24.5,
    top_margin_pt: float = 22.0,
    header_height_pt: float = 26.0,
    left_margin_pt: float = 28.0,
    seed: int = 20261202,
    page_index: int = 1,
    snap_first_line_pt: float | None = None,
) -> np.ndarray:
    """程序化生成纸张底图（float32 RGB，范围 0..255）。"""
    _validate_paper_layout(dpi, leading_pt, top_margin_pt, header_height_pt, left_margin_pt)
    if paper not in PAPER_PRESETS:
        raise ValueError(f"未知纸型预设：{paper}")
    if (type(width_px) is not int or type(height_px) is not int or min(width_px, height_px) < 1
            or width_px * height_px > _MAX_REALISM_PIXELS):
        raise ValueError(f"纸张宽高须为正整数且不超过 {_MAX_REALISM_PIXELS} 像素预算")
    if type(page_index) is not int or page_index < 1:
        raise ValueError("页码从 1 开始")
    if paper == "none":
        return np.full((height_px, width_px, 3), 255.0, dtype=np.float32)

    rng = _rng_for("paper", seed, page_index, paper)
    if paper == "white-paper":
        base = np.array([250.0, 248.5, 244.5], dtype=np.float32)
    elif paper == "lined-paper":
        base = np.array([251.0, 249.5, 244.0], dtype=np.float32)
    else:
        base = np.array([249.5, 249.0, 245.5], dtype=np.float32)

    img = np.broadcast_to(base, (height_px, width_px, 3)).copy()
    macro = _smooth_noise(height_px, width_px, max(48, dpi // 2), rng)
    fiber = _smooth_noise(height_px, width_px, max(4, dpi // 45), rng)
    grain = rng.normal(0.0, 0.85, (height_px, width_px)).astype(np.float32)
    tex = macro * 2.1 + fiber * 1.5 + grain
    for channel, weight in enumerate((0.95, 1.0, 1.08)):
        img[:, :, channel] += tex * weight

    pt_to_px = dpi / 72.0
    lw = max(1, int(round(dpi / 160.0)))

    if paper == "lined-paper":
        line_color = np.array([178.0, 198.0, 218.0], dtype=np.float32)
        header_color = np.array([198.0, 142.0, 146.0], dtype=np.float32)
        margin_color = np.array([216.0, 165.0, 168.0], dtype=np.float32)

        y_header = int(round((top_margin_pt + header_height_pt - 2.0) * pt_to_px))
        x_left = int(round(max(16.0, left_margin_pt - 6.0) * pt_to_px))
        x_right = width_px - int(round(max(16.0, left_margin_pt - 6.0) * pt_to_px))

        # 顶部双红线
        header_line_y = (
            int(round((snap_first_line_pt - max(14.0, leading_pt) * 0.85) * pt_to_px))
            if snap_first_line_pt is not None and header_height_pt <= 0.0
            else y_header
        )
        if 10 < header_line_y < height_px - 20:
            y0, y1 = max(0, header_line_y), min(height_px, header_line_y + lw)
            img[y0:y1, x_left:x_right] = img[y0:y1, x_left:x_right] * 0.45 + header_color * 0.55
            gap = max(2, lw * 2 + 1)
            y2, y3 = max(0, header_line_y + gap), min(height_px, header_line_y + gap + max(1, lw))
            img[y2:y3, x_left:x_right] = img[y2:y3, x_left:x_right] * 0.55 + header_color * 0.45

        # 左侧淡红竖线
        if 10 < x_left < width_px // 3:
            yt = max(8, header_line_y - int(20 * pt_to_px))
            yb = height_px - int(18 * pt_to_px)
            img[yt:yb, x_left : x_left + lw] = img[yt:yb, x_left : x_left + lw] * 0.55 + margin_color * 0.45

        # 对齐行距的淡蓝横线（使首行文字基线自然落在第一条横线略上方）
        first_y = (
            snap_first_line_pt * pt_to_px
            if snap_first_line_pt is not None
            else (top_margin_pt + header_height_pt + max(14.0, leading_pt * 0.72)) * pt_to_px
        )
        step = max(14.0, leading_pt) * pt_to_px
        bottom_limit = height_px - int(18 * pt_to_px)
        y = first_y
        while y < bottom_limit:
            yi = int(round(y))
            y0, y1 = max(0, yi), min(height_px, yi + lw)
            img[y0:y1, x_left:x_right] = img[y0:y1, x_left:x_right] * 0.62 + line_color * 0.38
            y += step

    elif paper == "grid-paper":
        step = (5.0 * 72.0 / 25.4) * pt_to_px
        grid_color = np.array([196.0, 210.0, 206.0], dtype=np.float32)
        bold_color = np.array([175.0, 194.0, 189.0], dtype=np.float32)
        margin = int(round(16.0 * pt_to_px))
        idx = 0
        x = float(margin)
        while x < width_px - margin:
            xi = int(round(x))
            color = bold_color if idx % 5 == 0 else grid_color
            alpha = 0.40 if idx % 5 == 0 else 0.25
            x0, x1 = max(0, xi), min(width_px, xi + lw)
            img[margin : height_px - margin, x0:x1] = (
                img[margin : height_px - margin, x0:x1] * (1.0 - alpha) + color * alpha
            )
            x += step
            idx += 1
        idx = 0
        y = float(margin)
        while y < height_px - margin:
            yi = int(round(y))
            color = bold_color if idx % 5 == 0 else grid_color
            alpha = 0.40 if idx % 5 == 0 else 0.25
            y0, y1 = max(0, yi), min(height_px, yi + lw)
            img[y0:y1, margin : width_px - margin] = (
                img[y0:y1, margin : width_px - margin] * (1.0 - alpha) + color * alpha
            )
            y += step
            idx += 1

    return np.clip(img, 0.0, 255.0)


def _resolve_custom_paper(paper, custom_paper, custom_paper_id, data_dir) -> paper_library.PaperProfile | None:
    """校验纸型，优先采用调用方提供的配置，否则按编号读取纸张库。"""
    if paper != "custom":
        if paper not in PAPER_PRESETS:
            raise ValueError(f"未知纸型预设：{paper}")
        return None
    if custom_paper is not None:
        if not isinstance(custom_paper, Mapping) and getattr(custom_paper, "geometry_mode", None) == "scene_warp":
            return custom_paper
        return paper_library.PaperProfile.model_validate(custom_paper)
    if not custom_paper_id:
        raise ValueError("自定义纸张需要纸张配置或 custom_paper_id")
    try:
        return paper_library.get_paper(custom_paper_id, data_dir)
    except FileNotFoundError as exc:
        raise ValueError(f"找不到自定义纸张：{custom_paper_id}") from exc


def _fit_paper_image(image: Image.Image, size: tuple[int, int], cover: bool) -> tuple[Image.Image, tuple[float, float]]:
    """等比适配画布，并返回完整原图在目标尺度下的宽高。"""
    ratios = (size[0] / image.width, size[1] / image.height)
    scale = max(ratios) if cover else min(ratios)
    resample = Image.Resampling.BOX if scale <= 0.5 else Image.Resampling.LANCZOS
    if cover:
        # 先取可见的居中源区域，避免狭长底图铺满时产生巨大的中间图。
        return ImageOps.fit(image, size, method=resample), (image.width * scale, image.height * scale)
    fitted = tuple(max(1, round(length * scale)) for length in image.size)
    return image.resize(fitted, resample=resample), fitted


def generate_custom_paper_background(
    width_px: int, height_px: int, profile: paper_library.PaperProfile, *, dpi: int = 200,
    seed: int = 20261202, page_index: int = 1, data_dir: Path | str | None = None,
) -> np.ndarray:
    """按纸张槽位、尺寸和几何模式生成底板，返回浮点 RGB 像素。"""
    canvas, _ = _generate_custom_paper_with_placement(
        width_px, height_px, profile, dpi=dpi, seed=seed, page_index=page_index, data_dir=data_dir,
    )
    return canvas


def _generate_custom_paper_with_placement(
    width_px: int, height_px: int, profile: paper_library.PaperProfile, *, dpi: int = 200,
    seed: int = 20261202, page_index: int = 1, data_dir: Path | str | None = None,
    asset: paper_library.PaperAssetRef | None = None,
) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """按几何模式选择纸底颜色，并返回原图在画布中的完整放置矩形。"""
    if (type(width_px) is not int or type(height_px) is not int or min(width_px, height_px) < 1
            or width_px * height_px > _MAX_REALISM_PIXELS):
        raise ValueError(f"纸张宽高须为正整数且不超过 {_MAX_REALISM_PIXELS} 像素预算")
    if asset is None:
        asset = paper_library.resolve_paper_page_asset(profile, page_index, seed=seed)
    raw = paper_library.load_paper_asset_bytes(asset, data_dir)
    size = (width_px, height_px)
    paper_white = (255, 255, 255) if getattr(profile, "geometry_mode", "flat") == "electronic_scan" else (252, 251, 248)
    cover = profile.size_mode == "a4_cover"
    content_size = None
    if asset.source_kind == "pdf":
        with _PDF_LOCK, pymupdf.open(stream=raw, filetype="pdf") as pdf:
            if not 1 <= asset.page_index <= len(pdf):
                raise ValueError("纸张资产页码超出 PDF 页数")
            page = pdf[asset.page_index - 1]
            w, h = page.rect.width, page.rect.height
            ratios = (width_px / w, height_px / h)
            scale = max(ratios) if cover else min(ratios)
            capped = math.ceil(w * scale) * math.ceil(h * scale) > _MAX_PAPER_SOURCE_PIXELS
            if capped:
                # 给光栅边界向上取整预留一像素，再将可见区域等比铺满。
                limit = math.sqrt(_MAX_PAPER_SOURCE_PIXELS / (w * h))
                scale = min(math.floor(w * limit) / w, math.floor(h * limit) / h)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            del pix
        if capped:
            image, content_size = _fit_paper_image(image, size, cover)
    else:
        with Image.open(io.BytesIO(raw)) as source:
            if getattr(source, "n_frames", 1) > 1:
                source.seek(0)
            if source.format == "JPEG" and max(source.size) > max(width_px, height_px) * 2:
                limit_edge = max(width_px, height_px) * 2
                source.draft("RGB", (limit_edge, limit_edge))
            try:
                image = ImageOps.exif_transpose(source)
            except (OSError, SyntaxError, ValueError, TypeError, ZeroDivisionError):
                image = source.copy()
            if "A" in image.getbands() or "transparency" in image.info:
                matte = Image.new("RGBA", image.size, paper_white + (255,))
                image = Image.alpha_composite(matte, image.convert("RGBA"))
            image, content_size = _fit_paper_image(image.convert("RGB"), size, cover)

    canvas = np.full((height_px, width_px, 3), paper_white, dtype=np.float32)
    w, h = min(image.width, width_px), min(image.height, height_px)
    x, y = (width_px - w) // 2, (height_px - h) // 2
    sx, sy = (image.width - w) // 2, (image.height - h) // 2
    if cover and content_size is not None:
        cw, ch = content_size
        placement = ((width_px - cw) * 0.5, (height_px - ch) * 0.5, cw, ch)
    else:
        placement = (float(x - sx), float(y - sy), float(image.width), float(image.height))
    if image.size != (w, h):
        image = image.crop((sx, sy, sx + w, sy + h))
    canvas[y:y + h, x:x + w] = np.asarray(image)
    if profile.add_paper_texture:
        rng = _rng_for("custom-paper", seed, page_index)
        texture = 1.4 * _smooth_noise(height_px, width_px, max(48, dpi // 2), rng)
        texture += _smooth_noise(height_px, width_px, max(4, dpi // 45), rng)
        texture += 0.6 * rng.standard_normal((height_px, width_px), dtype=np.float32)
        canvas += texture[:, :, None]
        np.clip(canvas, 0.0, 255.0, out=canvas)
    return canvas, placement


def _estimate_edge_blur(samples: tuple[np.ndarray, np.ndarray], noise_sigma: float) -> float:
    """从显著边缘的梯度扩散程度估计可用于墨迹的柔焦半径。"""
    widths = []
    for patch in samples:
        gradients = np.diff(patch, axis=1)
        center = gradients[:, 1:-1]
        before, after = gradients[:, :-2], gradients[:, 2:]
        peak = np.abs(center)
        # 只度量局部梯度峰，沿峰值方向统计相邻像素分担的梯度。
        strong = (peak > max(8.0, 3.5 * noise_sigma)) & (peak > np.abs(before)) & (peak >= np.abs(after))
        direction = np.sign(center[strong])
        left = np.maximum(0, before[strong] * direction) / peak[strong]
        right = np.maximum(0, after[strong] * direction) / peak[strong]
        widths.append(1.0 + 2 * np.minimum(left, right))
    widths = np.concatenate(widths)
    if widths.size < 12:
        return 0.0
    spread = float(np.median(widths))
    return float(np.clip(0.48 * (spread - 1.15), 0.2, 0.7)) if spread >= 1.55 else 0.0


def _analyze_custom_paper(paper_rgb: np.ndarray, *, electronic_scan: bool = False) -> dict:
    """估计纸白场，并为实拍纸面估计传感器噪点和柔焦半径。"""
    h, w = paper_rgb.shape[:2]
    smooth = paper_geometry._smooth_paper_white(Image.fromarray(paper_rgb.astype(np.uint8)))
    white_field = np.empty_like(paper_rgb, dtype=np.float32)
    for channel, field in enumerate(smooth.split()):
        white_field[:, :, channel] = field.resize((w, h), Image.Resampling.BICUBIC)
    np.maximum(white_field, 12.0, out=white_field)
    noise_sigma = blur_radius = 0.0
    if not electronic_scan and min(w, h) >= 5:
        # 抽样时保留原生单像素邻域，避免重采样压低噪点或改变边缘宽度。
        sy, sx = max(1, h // 512), max(1, w // 512)
        green = paper_rgb[:, :, 1].astype(np.float32, copy=False)
        center = green[1:-1:sy, 1:-1:sx]
        left, right = green[1:-1:sy, :-2:sx], green[1:-1:sy, 2::sx]
        top, bottom = green[:-2:sy, 1:-1:sx], green[2::sy, 1:-1:sx]
        smooth_pixels = np.hypot(right - left, bottom - top) < 12.0
        laplacian = (left + right + top + bottom - 4.0 * center)[smooth_pixels]
        if laplacian.size >= 16:
            # 四邻域拉普拉斯的噪声增益为 sqrt(20)，MAD 换算为高斯标准差。
            mad = float(np.median(np.abs(laplacian - np.median(laplacian))))
            sigma = mad / (0.67449 * math.sqrt(20.0))
            if sigma >= 0.35:
                noise_sigma = min(6.0, sigma)
        # 分别取连续的行和列，保留检测方向上的原始梯度。
        blur_radius = _estimate_edge_blur((green[::sy, :], green[:, ::sx].T), noise_sigma)
    return {"white_field": white_field, "noise_sigma": noise_sigma, "blur_radius": blur_radius}


def _apply_ink_to_paper(paper_rgb: np.ndarray, vector_rgb: np.ndarray, dpi: int, seed: int, page_index: int,
                        *, lighting_field: np.ndarray | None = None, custom_analysis: dict | None = None,
                        match_lighting: bool | None = None) -> np.ndarray:
    """将白底纯矢量页面中的墨迹以纸纤维吸收和微渗方式压印到纸底上。"""
    # 计算每个像素的墨迹强度（白底 255 为 0，深色笔迹接近 1）
    darkness = (255 - vector_rgb.min(axis=2)).astype(np.float32) / 255
    if float(darkness.max()) < 1e-4:
        return paper_rgb

    rng = _rng_for("ink", seed, page_index)
    # 轻微纸纤维吸收起伏，避免墨色完全死板均一
    ink_var = 0.94 + 0.08 * _smooth_noise(paper_rgb.shape[0], paper_rgb.shape[1], max(6, dpi // 28), rng)
    bleed = _blur_channel(darkness, radius=max(0.35, dpi / 340.0))
    # 核心笔迹 + 极微边缘晕染
    alpha = np.clip(darkness * 0.92 + bleed * 0.14, 0.0, 1.0) * ink_var
    # 模拟笔迹交叉处的非线性叠深
    alpha = np.clip(alpha + 0.10 * (alpha ** 2), 0.0, 0.98)

    sensor = None
    if custom_analysis is not None:
        alpha = _blur_channel(alpha, custom_analysis["blur_radius"])
        noise_sigma = custom_analysis["noise_sigma"]
        if noise_sigma > 0.05:
            sensor = _rng_for(seed, page_index, "sensor").standard_normal(alpha.shape, dtype=np.float32)
            sensor *= noise_sigma * alpha

    # 保留原始矢量墨色（黑 / 蓝黑 / 藏青）
    safe_dark = np.maximum(darkness, 0.08)
    strong_mask = darkness > 0.45
    dominant = (np.median(vector_rgb[strong_mask], axis=0) if strong_mask.any()
                else (28.0, 28.0, 32.0))
    if custom_analysis is not None:
        # 用实色墨迹校准覆盖率，避免把深蓝等非纯黑墨色的最暗通道还原成零。
        dominant_darkness = np.float32(max(0.08, (255.0 - min(dominant)) / 255.0))
        safe_dark = np.clip(darkness / dominant_darkness, 0.08, 1.0)
    blend_weight = np.clip((darkness - 0.12) / 0.35, 0.0, 1.0)
    # 按颜色通道融合，避免同时保留多份整页 RGB 浮点图。
    for channel, color in enumerate(dominant):
        tint = np.clip(255.0 - (255.0 - vector_rgb[:, :, channel].astype(np.float32)) / safe_dark, 0.0, 255.0)
        ink = np.float32(color) * (1.0 - blend_weight) + tint * blend_weight
        if custom_analysis is not None:
            paper = paper_rgb[:, :, channel]
            white = custom_analysis["white_field"][:, :, channel]
            if match_lighting is False:
                reflectance = np.clip(paper / np.maximum(white, 18.0), 0.0, 1.05)
                lit_ink = ink * reflectance
            else:
                # 以吸收率保留纸面印刷色，再按局部阴影深度加入环境散射底光。
                transmittance = np.clip(ink / 255.0, 0.0, 1.0)
                reference = np.float32(max(np.percentile(white, 92), 120.0))
                relative = np.clip(white / reference, 0.35, 1.05)
                shadow_depth = np.maximum(0.0, 1.0 - relative)
                photo_factor = np.clip(noise_sigma / 2.0, 0.0, 1.0)
                glare = reference * shadow_depth * np.float32(0.085 + 0.075 * photo_factor) * (1.0 - transmittance)
                lit_ink = np.minimum(paper, paper * transmittance + glare)
            paper[:] = paper * (1.0 - alpha) + lit_ink * alpha
            if sensor is not None:
                np.clip(paper + sensor, 0.0, 255.0, out=paper)
        elif lighting_field is None:
            paper_rgb[:, :, channel] *= 1.0 - alpha + ink * (alpha / 255.0)
        else:
            # 保留直接传入旧版光照系数的调用方式。
            lit_ink = ink * lighting_field[:, :, channel]
            paper_rgb[:, :, channel] = paper_rgb[:, :, channel] * (1.0 - alpha) + lit_ink * alpha
    return paper_rgb


def _warp_custom_paper_ink(vector_rgb, geometry, placement):
    """验证源图归一化几何，并按底图放置矩形投射墨迹。"""
    if geometry is None:
        return vector_rgb
    read = geometry.get if isinstance(geometry, Mapping) else lambda name: getattr(geometry, name, None)
    try:
        quad = paper_geometry.validate_quad(read("quad"))
    except ValueError:
        return vector_rgb
    midpoints = read("curve_midpoints")
    if midpoints is not None:
        try:
            midpoints = paper_geometry.validate_curve_midpoints(midpoints, quad)
        except ValueError:
            midpoints = None
    ox, oy, cw, ch = placement
    # 裁满模式的原图矩形可延伸到画布外，保留负偏移以对准实际纸面。
    corners_px = np.asarray(quad) * (cw, ch) + (ox, oy)
    midpoints_px = None if midpoints is None else np.asarray(midpoints) * (cw, ch) + (ox, oy)
    return paper_geometry.warp_ink_to_scene(vector_rgb, (vector_rgb.shape[1], vector_rgb.shape[0]),
                                            corners_px, midpoints_px, quad_in_pixels=True, max_pixels=_MAX_REALISM_PIXELS)


def _apply_imaging(rgb: np.ndarray, *, imaging: str, dpi: int, seed: int, page_index: int) -> np.ndarray:
    """叠加清爽扫描件或克制自然的桌面俯拍光照与镜头质感。"""
    if imaging not in IMAGING_PRESETS:
        raise ValueError(f"未知成像预设：{imaging}")
    if imaging == "none":
        return np.clip(rgb, 0.0, 255.0).astype(np.uint8)

    h, w, _ = rgb.shape
    rng = _rng_for("imaging", seed, page_index, imaging)
    out = rgb.astype(np.float32)
    xn = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    yn = np.linspace(0, 1, h, dtype=np.float32)[:, None]

    if imaging == "clean-scan":
        # 扫描仪轻微提亮、高反差、极微弱传感器底噪与边缘微暗
        vignette = 1.0 - 0.025 * ((xn - 0.5) ** 2 + (yn - 0.5) ** 2) * 4.0
        out = (out - 128.0) * 1.05 + 132.0
        out *= vignette[:, :, None]
        out += rng.normal(0.0, 1.1, (h, w, 1)).astype(np.float32)
        pil = Image.fromarray(np.clip(out, 0.0, 255.0).astype(np.uint8))
        pil = pil.filter(ImageFilter.UnsharpMask(radius=max(0.8, dpi / 200.0), percent=45, threshold=3))
        return np.asarray(pil, dtype=np.uint8)

    # desk-photo：自然桌面俯拍（单向柔和侧窗光 + 轻微暖色温 + 克制暗角 + 轻微镜头柔和与微噪点）
    angle = float(rng.uniform(-0.7, 0.7))
    dx = math.cos(angle) * (xn - 0.5) + math.sin(angle) * (yn - 0.5)
    light_grad = 1.0 + 0.065 * dx
    vignette = 1.0 - 0.075 * ((xn - 0.5) ** 2 + (yn - 0.5) ** 2) * 2.2
    shadow_wave = 1.0 + 0.018 * _smooth_noise(h, w, max(64, dpi), rng)
    illumination = light_grad * vignette * shadow_wave

    out *= illumination[:, :, None]
    # 轻微暖白光色温偏移
    out[:, :, 0] *= 1.012
    out[:, :, 1] *= 1.002
    out[:, :, 2] *= 0.976
    # 轻微镜头柔和与低幅胶片/CMOS 颗粒
    pil = Image.fromarray(np.clip(out, 0.0, 255.0).astype(np.uint8))
    if dpi >= 140:
        pil = pil.filter(ImageFilter.GaussianBlur(radius=0.35))
    arr = np.array(pil, dtype=np.float32, copy=True)
    arr += rng.normal(0.0, 1.7, (h, w, 3)).astype(np.float32)
    return np.clip(arr, 0.0, 255.0).astype(np.uint8)


def render_realism_page_rgb(
    pdf_bytes: bytes,
    page_number: int,
    *,
    paper: str = "none",
    imaging: str = "none",
    dpi: int = 150,
    leading_pt: float = 24.5,
    top_margin_pt: float = 22.0,
    header_height_pt: float = 26.0,
    left_margin_pt: float = 28.0,
    seed: int = 20261202,
    custom_paper: Any = None,
    custom_paper_id: str | None = None,
    data_dir: Path | str | None = None,
    first_page_margin_top_pt: float | None = None,
    snap_first_line_pt: float | None = None,
    first_page_snap_first_line_pt: float | None = None,
) -> np.ndarray:
    """渲染指定页的 RGB 像素，并按纸张模式选择纸墨成像方式。"""
    _validate_paper_layout(dpi, leading_pt, top_margin_pt, header_height_pt, left_margin_pt)
    profile = _resolve_custom_paper(paper, custom_paper, custom_paper_id, data_dir)
    if imaging not in IMAGING_PRESETS:
        raise ValueError(f"未知成像预设：{imaging}")
    with _PDF_LOCK:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            if type(page_number) is not int or not 1 <= page_number <= len(doc):
                raise ValueError("页码从 1 开始，须在文档页数范围内")
            page = doc[page_number - 1]
            pixels = _page_pixels(page.rect, dpi)
            if (paper != "none" or imaging != "none") and pixels > _MAX_REALISM_PIXELS:
                raise ValueError(f"纸墨仿真超过单页 {_MAX_REALISM_PIXELS} 像素预算")
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            vector_rgb = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()

        del pix
        if paper == "none" and imaging == "none":
            return vector_rgb

    h, w = vector_rgb.shape[:2]
    custom_analysis = match_lighting = None
    if profile is not None:
        asset = paper_library.resolve_paper_page_asset(profile, page_number, seed=seed)
        bg, placement = _generate_custom_paper_with_placement(
            w, h, profile, dpi=dpi, seed=seed, page_index=page_number, data_dir=data_dir, asset=asset,
        )
        if vector_rgb.min() == 255:
            return _apply_imaging(bg, imaging=imaging, dpi=dpi, seed=seed, page_index=page_number)
        geometry_mode = getattr(profile, "geometry_mode", "flat")
        if geometry_mode == "scene_warp":
            vector_rgb = _warp_custom_paper_ink(vector_rgb, getattr(asset, "geometry", None), placement)
        electronic_scan = geometry_mode == "electronic_scan"
        custom_analysis = _analyze_custom_paper(bg, electronic_scan=electronic_scan)
        match_lighting = profile.match_lighting_field and not electronic_scan
    else:
        page_snap_first_line = (
            first_page_snap_first_line_pt
            if page_number == 1 and first_page_snap_first_line_pt is not None
            else snap_first_line_pt
        )
        bg = generate_paper_background(
            w, h, paper="white-paper" if paper == "none" else paper, dpi=dpi, leading_pt=leading_pt,
            top_margin_pt=first_page_margin_top_pt if page_number == 1 and first_page_margin_top_pt is not None else top_margin_pt,
            header_height_pt=header_height_pt, left_margin_pt=left_margin_pt, seed=seed, page_index=page_number,
            snap_first_line_pt=page_snap_first_line,
        )
    blended = _apply_ink_to_paper(bg, vector_rgb, dpi=dpi, seed=seed, page_index=page_number,
                                 custom_analysis=custom_analysis, match_lighting=match_lighting)
    return _apply_imaging(blended, imaging=imaging, dpi=dpi, seed=seed, page_index=page_number)


def _validate_max_width(max_width: int | None) -> None:
    """校验可选预览缩放最大宽度限制。"""
    if max_width is not None and (type(max_width) is not int or max_width < 1):
        raise ValueError("预览缩放最大宽度 max_width 须为正整数")


def downsample_image_max_width(img: Image.Image, max_width: int | None) -> Image.Image:
    """按比例将预览图像等比缩小至不超过 max_width（不放大；>=2x 缩小使用 BOX 保线防拍频）。"""
    _validate_max_width(max_width)
    if max_width is None or img.width <= max_width:
        return img
    target_height = max(1, int(round(img.height * max_width / img.width)))
    resample = Image.Resampling.BOX if img.width >= max_width * 2 else Image.Resampling.LANCZOS
    return img.resize((max_width, target_height), resample=resample)


def downsample_png_max_width(png_bytes: bytes, max_width: int | None) -> bytes:
    """将 PNG 字节按比例缩小至不超过 max_width；无需缩小时直接原样返回字节。"""
    _validate_max_width(max_width)
    if max_width is None:
        return png_bytes
    with Image.open(io.BytesIO(png_bytes)) as img:
        if img.width <= max_width:
            return png_bytes
        resized = downsample_image_max_width(img, max_width)
        buf = io.BytesIO()
        resized.save(buf, format="PNG", optimize=False)
        return buf.getvalue()


def render_realism_page_png(
    pdf_bytes: bytes,
    page_number: int,
    *,
    paper: str = "none",
    imaging: str = "none",
    dpi: int = 150,
    leading_pt: float = 24.5,
    top_margin_pt: float = 22.0,
    header_height_pt: float = 26.0,
    left_margin_pt: float = 28.0,
    seed: int = 20261202,
    custom_paper: Any = None,
    custom_paper_id: str | None = None,
    data_dir: Path | str | None = None,
    first_page_margin_top_pt: float | None = None,
    max_width: int | None = None,
    snap_first_line_pt: float | None = None,
    first_page_snap_first_line_pt: float | None = None,
) -> bytes:
    """渲染单页为 PNG 字节流，可选按 max_width 等比降采样以消除前端缩放拍频。"""
    _validate_max_width(max_width)
    arr = render_realism_page_rgb(
        pdf_bytes,
        page_number,
        custom_paper=custom_paper, custom_paper_id=custom_paper_id, data_dir=data_dir,
        first_page_margin_top_pt=first_page_margin_top_pt,
        snap_first_line_pt=snap_first_line_pt,
        first_page_snap_first_line_pt=first_page_snap_first_line_pt,
        paper=paper,
        imaging=imaging,
        dpi=dpi,
        leading_pt=leading_pt,
        top_margin_pt=top_margin_pt,
        header_height_pt=header_height_pt,
        left_margin_pt=left_margin_pt,
        seed=seed,
    )
    img = downsample_image_max_width(Image.fromarray(arr), max_width)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def render_realism_pdf(
    pdf_bytes: bytes,
    *,
    paper: str = "none",
    imaging: str = "none",
    dpi: int = DEFAULT_EXPORT_DPI,
    leading_pt: float = 24.5,
    top_margin_pt: float = 22.0,
    header_height_pt: float = 26.0,
    left_margin_pt: float = 28.0,
    seed: int = 20261202,
    custom_paper: Any = None,
    custom_paper_id: str | None = None,
    data_dir: Path | str | None = None,
    first_page_margin_top_pt: float | None = None,
    snap_first_line_pt: float | None = None,
    first_page_snap_first_line_pt: float | None = None,
) -> bytes:
    """生成带纸墨与拍照仿真层的 PDF（保持精确原页面尺寸与页序，不改源矢量 PDF）。"""
    _validate_paper_layout(dpi, leading_pt, top_margin_pt, header_height_pt, left_margin_pt)
    profile = _resolve_custom_paper(paper, custom_paper, custom_paper_id, data_dir)
    if paper == "none" and imaging == "none":
        return pdf_bytes
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as src:
        rects = [page.rect for page in src]
        total_px = sum(_page_pixels(r, dpi) for r in rects)
        if total_px > _MAX_ZIP_PIXELS:
            raise ValueError(f"纸墨仿真导出超出总像素预算 {_MAX_ZIP_PIXELS}，请降低分辨率")
        page_count = len(src)

    with _PDF_LOCK:
        out = pymupdf.open()
    try:
        for idx in range(1, page_count + 1):
            rect = rects[idx - 1]
            png = render_realism_page_png(
                pdf_bytes,
                idx,
                custom_paper=profile, custom_paper_id=custom_paper_id, data_dir=data_dir,
                first_page_margin_top_pt=first_page_margin_top_pt,
                snap_first_line_pt=snap_first_line_pt,
                first_page_snap_first_line_pt=first_page_snap_first_line_pt,
                paper=paper,
                imaging=imaging,
                dpi=dpi,
                leading_pt=leading_pt,
                top_margin_pt=top_margin_pt,
                header_height_pt=header_height_pt,
                left_margin_pt=left_margin_pt,
                seed=seed,
            )
            with _PDF_LOCK:
                page = out.new_page(width=rect.width, height=rect.height)
                page.insert_image(rect, stream=png, keep_proportion=False)
        with _PDF_LOCK:
            return out.tobytes(no_new_id=True, deflate=True)
    finally:
        with _PDF_LOCK:
            out.close()


def export_realism_png_zip(
    pdf_bytes: bytes,
    *,
    paper: str = "none",
    imaging: str = "none",
    dpi: int = DEFAULT_EXPORT_DPI,
    leading_pt: float = 24.5,
    top_margin_pt: float = 22.0,
    header_height_pt: float = 26.0,
    left_margin_pt: float = 28.0,
    seed: int = 20261202,
    custom_paper: Any = None,
    custom_paper_id: str | None = None,
    data_dir: Path | str | None = None,
    first_page_margin_top_pt: float | None = None,
    snap_first_line_pt: float | None = None,
    first_page_snap_first_line_pt: float | None = None,
) -> bytes:
    """导出逐页仿真 PNG 的内存 ZIP 压缩包。"""
    profile = _resolve_custom_paper(paper, custom_paper, custom_paper_id, data_dir)
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as src:
        if sum(_page_pixels(page.rect, dpi) for page in src) > _MAX_ZIP_PIXELS:
            raise ValueError(f"PNG 导出超过总像素预算 {_MAX_ZIP_PIXELS}，请降低分辨率")
        page_count = len(src)

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for idx in range(1, page_count + 1):
            png = render_realism_page_png(
                pdf_bytes,
                idx,
                custom_paper=profile, custom_paper_id=custom_paper_id, data_dir=data_dir,
                first_page_margin_top_pt=first_page_margin_top_pt,
                snap_first_line_pt=snap_first_line_pt,
                first_page_snap_first_line_pt=first_page_snap_first_line_pt,
                paper=paper,
                imaging=imaging,
                dpi=dpi,
                leading_pt=leading_pt,
                top_margin_pt=top_margin_pt,
                header_height_pt=header_height_pt,
                left_margin_pt=left_margin_pt,
                seed=seed,
            )
            archive.writestr(zipfile.ZipInfo(f"page_{idx:02d}.png"), png)
    return stream.getvalue()


def apply_template_realism_pdf(
    composite_pdf_bytes: bytes,
    *,
    paper: str = "none",
    imaging: str = "none",
    dpi: int = DEFAULT_EXPORT_DPI,
    seed: int = 20261202,
) -> bytes:
    """为已叠加手写笔迹的模板/原图 PDF 施加保留原图色彩的纸纹与拍照/扫描仿真层。"""
    if paper not in PAPER_PRESETS:
        raise ValueError(f"未知纸型预设：{paper}")
    if imaging not in IMAGING_PRESETS:
        raise ValueError(f"未知成像预设：{imaging}")
    if paper == "none" and imaging == "none":
        return composite_pdf_bytes

    with _PDF_LOCK, pymupdf.open(stream=composite_pdf_bytes, filetype="pdf") as src:
        rects = [page.rect for page in src]
        total_px = sum(_page_pixels(r, dpi) for r in rects)
        if total_px > _MAX_ZIP_PIXELS:
            raise ValueError(f"纸墨仿真导出超出总像素预算 {_MAX_ZIP_PIXELS}，请降低分辨率")
        page_count = len(src)

        rendered_pages: list[bytes] = []
        for idx in range(1, page_count + 1):
            page = src[idx - 1]
            if _page_pixels(page.rect, dpi) > _MAX_REALISM_PIXELS:
                raise ValueError(f"纸墨仿真超过单页 {_MAX_REALISM_PIXELS} 像素预算")
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            rgb = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, 3).astype(np.float32)

            if paper != "none":
                paper_bg = generate_paper_background(
                    pix.width,
                    pix.height,
                    paper=paper,
                    dpi=dpi,
                    seed=seed,
                    page_index=idx,
                )
                # 通过正片叠底保留原图印刷色块与手写墨迹色彩，同时赋予真实纸面纤维感
                rgb = np.clip(rgb * (paper_bg / 255.0), 0.0, 255.0)

            out_u8 = _apply_imaging(rgb, imaging=imaging, dpi=dpi, seed=seed, page_index=idx)
            buf = io.BytesIO()
            Image.fromarray(out_u8).save(buf, format="PNG", optimize=False)
            rendered_pages.append(buf.getvalue())

    with _PDF_LOCK:
        out = pymupdf.open()
        try:
            for rect, png in zip(rects, rendered_pages):
                pg = out.new_page(width=rect.width, height=rect.height)
                pg.insert_image(rect, stream=png, keep_proportion=False)
            return out.tobytes(no_new_id=True, deflate=True)
        finally:
            out.close()
