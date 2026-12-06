"""将校正后的纸张照片转换为纯白底的彩色电子扫描图。"""

from dataclasses import dataclass, replace
from math import ceil, isfinite
from numbers import Real
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

from .paper_geometry import _oriented_rgb

__all__ = [
    "RuledLineTrack", "RuledLineDetection", "ElectronicScanResult",
    "bleach_to_electronic_scan", "detect_ruled_lines", "straighten_and_redraw_ruled_lines",
    "compute_detected_layout", "build_electronic_scan",
]


@dataclass(frozen=True)
class RuledLineTrack:
    """记录一条横线的条带观测、全宽轨迹和印刷属性。"""

    index: int
    x_centers: tuple[float, ...]
    y_samples: tuple[float, ...]
    y_fit: np.ndarray
    y_mean: float
    x_left: float
    x_right: float
    thickness_px: float
    rgb: tuple[int, int, int]
    is_bold: bool


@dataclass(frozen=True)
class RuledLineDetection:
    """记录通栏横线的检测结果、形变误差和目标纵坐标。"""

    lines_detected: bool
    line_count: int
    median_spacing_px: float
    max_bow_px: float
    spacing_std_px: float
    x_left: float
    x_right: float
    first_line_is_bold: bool
    last_line_is_bold: bool
    lines: tuple[RuledLineTrack, ...]
    target_ys_px: tuple[float, ...]
    reason: str


@dataclass(frozen=True)
class ElectronicScanResult:
    """交付电子扫描图、处理前后检测结果以及可选的书写版式。"""

    image: Image.Image
    detection: RuledLineDetection
    post_detection: RuledLineDetection | None
    straightened: bool
    redrawn: bool
    recommended_layout: dict[str, Any]


def _smoothstep(value: np.ndarray) -> np.ndarray:
    """将单位区间扩展成两端斜率为零的平滑过渡。"""
    unit = np.clip(value, 0.0, 1.0)
    return unit * unit * (3.0 - 2.0 * unit)


def _paper_white_field(image: Image.Image) -> Image.Image:
    """从降采样图中提取亮纸种子，扩散填补墨迹区并估计白场。"""
    scale = min(1.0, 256 / max(image.size))
    size = tuple(max(1, round(length * scale)) for length in image.size)
    small = image.resize(size, Image.Resampling.BOX)
    rgb = np.asarray(small, dtype=np.float32)
    luma = np.asarray(small.convert("L"), dtype=np.float32)
    local_light = np.asarray(small.convert("L").filter(ImageFilter.MaxFilter(17)), dtype=np.float32)
    chroma = np.ptp(rgb, axis=2) / np.maximum(rgb.max(axis=2), 1.0)
    bright = float(np.percentile(luma, 85))
    # 按亮纸本身的色度放宽阈值，允许泛黄纸底参与白场估计。
    tint = float(np.percentile(chroma[luma >= bright], 35))
    seeds = ((chroma <= min(0.30, max(0.12, tint + 0.075)))
             & (luma >= np.maximum(local_light * 0.84, bright * 0.36)))
    if not seeds.any():
        return Image.new("RGB", image.size, "white")

    field = np.where(seeds[:, :, None], rgb, 0.0)
    known = seeds
    weights = (1.0, 0.70710678, 1.0, 0.70710678, 1.0, 0.70710678, 1.0, 0.70710678)
    neighbors = ((0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0), (0, 0))
    height, width = seeds.shape
    while not known.all():
        padded_field = np.pad(field, ((1, 1), (1, 1), (0, 0)))
        padded_known = np.pad(known, 1)
        total = np.zeros_like(field)
        count = np.zeros_like(luma)
        for (row, col), weight in zip(neighbors, weights):
            total += padded_field[row:row + height, col:col + width] * weight
            count += padded_known[row:row + height, col:col + width] * weight
        fill = ~known & (count > 0)
        field[fill] = total[fill] / count[fill, None]
        known = known | fill

    estimate = Image.fromarray(np.rint(field).astype(np.uint8))
    return (estimate.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(6.0))
            .resize(image.size, Image.Resampling.BICUBIC))


def bleach_to_electronic_scan(image: Image.Image, *, bleach_strength: float = 0.65) -> Image.Image:
    """校正纸底颜色和光照，以连续透明度保留彩色印刷和抗锯齿像素。"""
    if (isinstance(bleach_strength, (bool, np.bool_)) or not isinstance(bleach_strength, Real)
            or not 0.0 <= bleach_strength <= 1.0 or not isfinite(bleach_strength)):
        raise ValueError("漂白强度须为 0 到 1 之间的有限实数，且不能为布尔值")
    image = _oriented_rgb(image)
    if not min(image.size):
        return image
    pixels = np.asarray(image)
    white = np.asarray(_paper_white_field(image))
    result = np.empty_like(pixels)
    bg_cut = 0.04 + 0.16 * float(bleach_strength)
    for top in range(0, image.height, 128):
        rows = slice(top, top + 128)
        ref = np.clip(pixels[rows] / np.maximum(white[rows], np.float32(24.0)) * 255.0, 0.0, 255.0)
        low, high = ref.min(axis=2), ref.max(axis=2)
        score = np.maximum((1.0 - low / 255.0) * 1.15, (high - low) / 255.0 * 1.65)
        alpha = _smoothstep((score - bg_cut) / 0.18)
        # 在连续透明度合成之前，轻微加深墨色和补偿饱和度。
        neutral = (ref[:, :, 0] * 0.299 + ref[:, :, 1] * 0.587 + ref[:, :, 2] * 0.114)
        foreground = np.clip(255.0 + (ref - 255.0) * 1.06 + (ref - neutral[:, :, None]) * 0.08,
                             0.0, 255.0)
        result[rows] = np.rint(255.0 + (foreground - 255.0) * alpha[:, :, None]).astype(np.uint8)
    return Image.fromarray(result)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """返回布尔序列中各连续段的左闭右开区间。"""
    changes = np.flatnonzero(np.diff(mask, prepend=False, append=False))
    return list(zip(changes[::2], changes[1::2]))


def _strip_peaks(strip: np.ndarray, max_height: float) -> np.ndarray:
    """从横向覆盖充分的窄行带提取包含亚像素偏移的峰值。"""
    coverage = np.mean(strip > 0.12, axis=1)
    response = strip.mean(axis=1)
    peaks = []
    for start, end in _runs(coverage >= 0.52):
        if end - start > max_height:
            continue
        peak = start + int(np.argmax(response[start:end]))
        center = float(peak)
        if 0 < peak < len(response) - 1:
            left, middle, right = response[peak - 1:peak + 2]
            curvature = left - 2.0 * middle + right
            if curvature < -1e-6:
                center += float(np.clip(0.5 * (left - right) / curvature, -0.5, 0.5))
            # 平顶粗线用响应重心定位，避免峰值落在粗线的上边缘。
            if end - start >= 3:
                center = float(np.average(np.arange(start, end), weights=response[start:end]))
        peaks.append(center)
    return np.asarray(peaks, dtype=np.float64)


def _trace_peak(peaks: list[np.ndarray], seed: int, center: float, max_step: float) -> dict[int, float]:
    """从中段种子向两端逐带追踪，允许跨过一个被遮挡的条带。"""
    observed = {seed: center}
    for direction in (-1, 1):
        last_strip, last_y, slope = seed, center, 0.0
        for index in range(seed + direction, len(peaks) if direction > 0 else -1, direction):
            gap = abs(index - last_strip)
            if gap > 2:
                break
            choices = peaks[index][np.abs(peaks[index] - last_y) <= max_step * gap]
            if choices.size:
                next_y = float(choices[np.argmin(np.abs(choices - (last_y + slope * gap)))])
                slope = (next_y - last_y) / gap
                observed[index] = next_y
                last_strip, last_y = index, next_y
    return observed


def _fit_track(x: np.ndarray, y: np.ndarray, columns: np.ndarray) -> np.ndarray:
    """以归一化横坐标和 Huber 重加权拟合二次轨迹。"""
    scale = max(1.0, (len(columns) - 1) / 2.0)
    unit = (x - scale) / scale
    design = np.column_stack((unit * unit, unit, np.ones_like(unit)))
    weights = np.ones_like(y)
    for _ in range(5):
        coeff = np.linalg.lstsq(design * weights[:, None], y * weights, rcond=None)[0]
        residual = np.abs(y - design @ coeff)
        cutoff = max(0.45, float(np.median(residual)) * 2.2)
        weights = np.sqrt(cutoff / np.maximum(residual, cutoff))
    return np.polyval(coeff, (columns - scale) / scale)


def _measure_track(
    rgb: np.ndarray, ink: np.ndarray, x: np.ndarray, y: np.ndarray, columns: np.ndarray,
) -> RuledLineTrack | None:
    """沿拟合轨迹逐列复测墨迹、真实端点、半高宽和印刷颜色。"""
    height, width = ink.shape
    fitted = _fit_track(x, y, columns)
    residual = np.abs(y - np.interp(x, columns, fitted))
    radius = ceil(max(3.0, max(14, height * 0.018) / 2 + float(np.quantile(residual, 0.8))))
    offsets = np.arange(-radius, radius + 1)[:, None]
    rows = np.rint(fitted).astype(int) + offsets
    window = np.where((rows >= 0) & (rows < height), ink[rows.clip(0, height - 1), columns], 0.0)
    peak_index = np.argmax(window, axis=0)
    peak = window[peak_index, columns]
    core = (columns >= x[0]) & (columns <= x[-1])
    threshold = max(0.12, float(np.median(peak[core])) * 0.30)
    present = peak > threshold
    hits = np.flatnonzero(present)
    if not hits.size:
        return None
    segments = np.split(hits, np.flatnonzero(np.diff(hits) > max(3, width * 0.012)) + 1)
    longest = max(segments, key=len)
    left, right = int(longest[0]), int(longest[-1])
    span = right - left + 1
    if span < width * 0.48 or len(longest) < span * 0.84:
        return None

    window = window[:, longest]
    peak_index, peak = peak_index[longest], peak[longest]
    row_grid = np.arange(window.shape[0])[:, None]
    half = peak * 0.5
    below = window < half
    low = np.max(np.where(below & (row_grid < peak_index), row_grid, -1), axis=0)
    high = np.min(np.where(below & (row_grid > peak_index), row_grid, len(window)), axis=0)
    padded = np.pad(window, ((1, 1), (0, 0)))
    samples = np.arange(len(longest))
    lower_out, lower_in = padded[low + 1, samples], padded[low + 2, samples]
    upper_out, upper_in = padded[high + 1, samples], padded[high, samples]
    lower = low + (half - lower_out) / np.maximum(lower_in - lower_out, 1e-6)
    upper = high - (half - upper_out) / np.maximum(upper_in - upper_out, 1e-6)
    thickness = upper - lower
    typical = float(np.median(thickness))
    stable = (thickness >= max(0.5, typical * 0.55)) & (thickness <= typical * 1.65 + 0.35)
    if stable.mean() < 0.85 or typical > max(8.0, height * 0.012):
        return None

    # 使用逐列半高中心修正二次模型未表达的缓慢形变，并剔除交叉处的异常值。
    actual = rows[0, longest] + (lower + upper) / 2.0
    delta = actual - fitted[longest]
    stable &= np.abs(delta) <= max(1.75, float(np.quantile(residual, 0.8)) * 3.0 + 0.7)
    if stable.mean() < 0.75:
        return None
    correction = np.interp(columns, longest[stable], delta[stable])
    sigma = max(1.0, width / 180.0)
    distances = np.arange(-ceil(sigma * 3), ceil(sigma * 3) + 1)
    kernel = np.exp(-0.5 * (distances / sigma) ** 2)
    smoothed = np.convolve(np.pad(correction, len(kernel) // 2, mode="edge"), kernel / kernel.sum(),
                           mode="valid")
    fitted += smoothed
    color_mask = ((window >= peak * 0.80) & (row_grid > low) & (row_grid < high) & stable)
    color_rows, color_cols = np.nonzero(color_mask)
    color_x = longest[color_cols]
    color_y = rows[color_rows, color_x].clip(0, height - 1)
    color = tuple(int(value) for value in np.rint(np.median(rgb[color_y, color_x], axis=0)))
    return RuledLineTrack(0, tuple(x.tolist()), tuple(y.tolist()), fitted,
                          float(np.median(fitted[left:right + 1])), float(left), float(right),
                          typical, color, False)


def _has_table_columns(ink: np.ndarray, lines: list[RuledLineTrack]) -> bool:
    """检查横线内部是否存在两条以上贯穿纵向的分栏线。"""
    left = float(np.median([line.x_left for line in lines]))
    right = float(np.median([line.x_right for line in lines]))
    inset = (right - left) * 0.08
    y0, y1 = round(lines[0].y_mean), round(lines[-1].y_mean)
    interior = ink[y0:y1 + 1, ceil(left + inset):int(right - inset) + 1] > 0.15
    if not interior.size:
        return False
    # 合并少量横向抖动，竖线仍须贯穿大部分表格并跨越中间各段。
    padded = np.pad(interior, ((0, 0), (2, 2)))
    joined = np.logical_or.reduce([padded[:, shift:shift + interior.shape[1]] for shift in range(5)])
    bands = np.array_split(joined, 4, axis=0)
    strong = (joined.mean(axis=0) >= 0.78) & np.logical_and.reduce(
        [band.mean(axis=0) >= 0.60 for band in bands if len(band)]
    )
    return len(_runs(strong)) >= 2


def _undetected(reason: str = "未检测到足够规则横线") -> RuledLineDetection:
    """构造无可靠横线时的空报告。"""
    return RuledLineDetection(False, 0, 0.0, 0.0, 0.0, 0.0, 0.0, False, False, (), (), reason)


def detect_ruled_lines(image: Image.Image) -> RuledLineDetection:
    """检测通栏横线的真实轨迹，并排除文字块和带内部分栏的表格。"""
    image = _oriented_rgb(image)
    width, height = image.size
    if width < 20 or height < 4:
        return _undetected()
    rgb = np.asarray(image)
    # 最小通道不高于亮度，因此直接取其反值即可覆盖两种前景响应。
    ink = 1.0 - rgb.min(axis=2).astype(np.float32) / 255.0
    edges = np.linspace(0, width, 21, dtype=int)
    centers = (edges[:-1] + edges[1:] - 1) / 2.0
    peaks = [_strip_peaks(ink[:, start:end], max(14, height * 0.018))
             for start, end in zip(edges[:-1], edges[1:])]
    columns = np.arange(width)
    tracks = []
    # 依次尝试最接近页心的条带，补足恰好被局部内容遮住的种子。
    for seed in (9, 10, 8, 11, 7, 12):
        for peak in peaks[seed]:
            at = round(centers[seed])
            if any(abs(track.y_fit[at] - peak) <= 1.25 for track in tracks):
                continue
            observed = _trace_peak(peaks, seed, peak, max(6.0, height * 0.008))
            if len(observed) < 10:
                continue
            indices = sorted(observed)
            x = centers[indices]
            y = np.asarray([observed[index] for index in indices])
            track = _measure_track(rgb, ink, x, y, columns)
            if track is not None and all(abs(track.y_mean - other.y_mean) > 1.25 for other in tracks):
                tracks.append(track)
    if len(tracks) < 4:
        return _undetected()

    tracks.sort(key=lambda line: line.y_mean)
    if _has_table_columns(ink, tracks):
        return _undetected("检测到疑似表格结构，已安全跳过")
    paths = np.stack([line.y_fit for line in tracks])
    if np.any(np.diff(paths, axis=0) <= 0.0):
        return _undetected()
    means = np.asarray([line.y_mean for line in tracks])
    gaps = np.diff(means)
    median_gap = float(np.median(gaps))
    steps = np.maximum(1, np.rint(gaps / median_gap)).astype(int)
    per_step = gaps / steps
    if (np.mean(np.abs(gaps / median_gap - 1.0) < 0.16) < 0.85
            or np.mean(np.abs(per_step / median_gap - 1.0) < 0.16) < 0.85
            or np.median(np.abs(per_step - median_gap)) / median_gap >= 0.18):
        return _undetected()

    slots = np.r_[0, np.cumsum(steps)]
    spacing, origin = np.linalg.lstsq(np.column_stack((slots, np.ones_like(slots))), means, rcond=None)[0]
    targets = origin + slots * spacing
    if min(paths[0].min(), targets[0]) < 0 or max(paths[-1].max(), targets[-1]) > height - 1:
        return _undetected()

    fine = float(np.median([line.thickness_px for line in tracks[1:-1]]))
    first_bold = tracks[0].thickness_px >= max(fine * 1.45, fine + 0.55)
    last_bold = tracks[-1].thickness_px >= max(fine * 1.45, fine + 0.55)
    maximum_bow = 0.0
    for line in tracks:
        left, right = int(line.x_left), int(line.x_right)
        chord = np.linspace(line.y_fit[left], line.y_fit[right], right - left + 1)
        maximum_bow = max(maximum_bow, float(np.max(np.abs(line.y_fit[left:right + 1] - chord))))
    lines = tuple(replace(line, index=index, is_bold=(index == 0 and first_bold)
                          or (index == len(tracks) - 1 and last_bold))
                  for index, line in enumerate(tracks))
    return RuledLineDetection(
        True, len(lines), float(np.median(per_step)), maximum_bow, float(np.std(per_step)),
        min(line.x_left for line in lines), max(line.x_right for line in lines),
        first_bold, last_bold, lines, tuple(targets.tolist()), "检测到规则通栏横线",
    )


def _edge_displacement(distance: np.ndarray, available: float, delta: np.ndarray) -> np.ndarray:
    """只在页边缓冲带衰减位移，保持页眉和页脚的逐列平移。"""
    magnitude = float(np.max(np.abs(delta)))
    length = min(available, max(4.0, min(32.0, available * 0.15), 2.0 * magnitude))
    unit = np.clip(distance / length, 0.0, 1.0)
    # 缓冲带很窄时降低平滑分量，限制衰减斜率以保持映射单调。
    blend = np.clip(2.0 * (length / max(magnitude, 1e-6) - 1.0) * 0.99, 0.0, 1.0)
    return delta * (unit + blend * (_smoothstep(unit) - unit))


def _warp_rows(pixels: np.ndarray, paths: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """按目标横线网格反查源纵坐标，分块进行双线性重采样。"""
    height, width = pixels.shape[:2]
    result = np.empty_like(pixels)
    columns = np.arange(width)
    for top in range(0, height, 96):
        dest = np.arange(top, min(top + 96, height))
        segments = np.searchsorted(targets[1:-1], dest, side="right")
        fraction = ((dest - targets[segments]) / np.diff(targets)[segments]).clip(0.0, 1.0)[:, None]
        source_y = paths[segments] * (1.0 - fraction) + paths[segments + 1] * fraction
        before = dest < targets[0]
        after = dest > targets[-1]
        if before.any():
            y = dest[before, None]
            source_y[before] = y + _edge_displacement(y, targets[0], paths[0] - targets[0])
        if after.any():
            y = dest[after, None]
            available = height - 1 - targets[-1]
            source_y[after] = y + _edge_displacement(height - 1 - y, available, paths[-1] - targets[-1])

        lower = np.floor(source_y).astype(int)
        upper = lower + 1
        weight = (source_y - lower)[:, :, None]
        low_rgb = np.where(((lower >= 0) & (lower < height))[:, :, None],
                           pixels[lower.clip(0, height - 1), columns], 255)
        high_rgb = np.where(((upper >= 0) & (upper < height))[:, :, None],
                            pixels[upper.clip(0, height - 1), columns], 255)
        result[top:top + len(dest)] = np.rint(low_rgb * (1.0 - weight) + high_rgb * weight)
    return result


def _redraw_tracks(
    pixels: np.ndarray, detection: RuledLineDetection, levels: np.ndarray, straightened: bool,
) -> None:
    """清理各横线的窄条带，再以实测颜色和宽度绘制抗锯齿直线。"""
    height, width = pixels.shape[:2]
    lines = detection.lines
    colors = {bold: np.asarray(np.median([line.rgb for line in lines if line.is_bold == bold], axis=0))
              for bold in {line.is_bold for line in lines}}
    left, right = detection.x_left, detection.x_right
    columns = np.arange(max(0, ceil(left - 2)), min(width, int(right + 2) + 1))
    # 逐列沿实测轨迹擦除，重绘模式单独启用时也能去掉弓弯的旧线。
    for line, level in zip(lines, levels):
        centers = np.full(len(columns), level) if straightened else line.y_fit[columns]
        radius = line.thickness_px * 0.85 + 1.5
        offsets = np.arange(-ceil(radius), ceil(radius) + 1)[:, None]
        rows = np.rint(centers).astype(int) + offsets
        # 白底抗锯齿仅改变墨色强度。保留色相不同或与纸线隔开的笔画。
        ink = 255.0 - pixels[rows.clip(0, height - 1), columns]
        tone = 255.0 - np.asarray(line.rgb, dtype=np.float64)
        norm = float(np.linalg.norm(tone))
        if norm <= 1e-6:
            # 极端多色交替导致三通道中位均落为纯白时跳过擦除，避免零范数除法产生 NaN。
            continue
        tone /= norm
        strength = ink @ tone
        difference = np.linalg.norm(ink - strength[:, :, None] * tone, axis=2)
        matching = (strength > 0.0) & (difference <= 9.0 + strength * 0.12)
        center_row = len(offsets) // 2
        upper = np.logical_and.accumulate(matching[:center_row + 1][::-1], axis=0)
        matching[:center_row] = upper[1:][::-1]
        matching[center_row + 1:] = np.logical_and.accumulate(matching[center_row:], axis=0)[1:]
        erase = (matching & (np.abs(rows - centers) <= radius) & (rows >= 0) & (rows < height)
                 & (columns >= line.x_left - 2) & (columns <= line.x_right + 2))
        row_index, col_index = np.nonzero(erase)
        pixels[rows[row_index, col_index], columns[col_index]] = 255

    for line, level in zip(lines, levels):
        if float(np.linalg.norm(255.0 - colors[line.is_bold])) <= 1e-6:
            continue
        half = line.thickness_px / 2.0
        rows = np.arange(max(0, int(np.floor(level - half))), min(height, ceil(level + half) + 1))
        # 像素与线体的垂直相交长度决定覆盖率，端部另做横向渐隐。
        vertical = np.clip(np.minimum(rows + 0.5, level + half)
                           - np.maximum(rows - 0.5, level - half), 0.0, 1.0)
        caps = _smoothstep(np.minimum(columns - left + 0.75, right - columns + 0.75))
        alpha = vertical[:, None, None] * caps[None, :, None]
        region = np.ix_(rows, columns)
        ruled = np.rint(255.0 + (colors[line.is_bold] - 255.0) * alpha)
        pixels[region] = np.minimum(pixels[region], ruled)


def straighten_and_redraw_ruled_lines(
    image: Image.Image, detection: RuledLineDetection, *, straighten_lines: bool = True, redraw_lines: bool = False,
) -> tuple[Image.Image, RuledLineDetection]:
    """按检测网格拉平或重绘横线，并对实际输出像素重新检测。"""
    if not detection.lines_detected or not (straighten_lines or redraw_lines):
        return image, detection

    image = _oriented_rgb(image)
    pixels = np.asarray(image)
    if straighten_lines:
        levels = np.asarray(detection.target_ys_px)
        paths = np.stack([line.y_fit for line in detection.lines])
        pixels = _warp_rows(pixels, paths, levels)
    else:
        levels = np.asarray([line.y_mean for line in detection.lines])
        pixels = pixels.copy()
    if redraw_lines:
        _redraw_tracks(pixels, detection, levels, straighten_lines)
    result = Image.fromarray(pixels)
    return result, detect_ruled_lines(result)


def compute_detected_layout(
    detection: RuledLineDetection, image_size: tuple[int, int], *, page_width_pt: float, page_height_pt: float,
    size_mode: str = "match_source", text_size_pt: float = 15.0,
) -> dict[str, Any]:
    """将检测网格换算为目标页上的行距、边距和书写基线。"""
    if not detection.lines_detected:
        return {}
    width, height = image_size
    ratios = (page_width_pt / width, page_height_pt / height)
    scale = max(ratios) if size_mode == "a4_cover" else min(ratios)
    ox, oy = (page_width_pt - width * scale) / 2.0, (page_height_pt - height * scale) / 2.0
    targets = detection.target_ys_px
    first = targets[int(detection.first_line_is_bold and len(targets) >= 5)]
    last = targets[-2 if detection.last_line_is_bold and len(targets) >= 5 else -1]
    text_size = float(np.clip(text_size_pt, 10.0, 26.0))
    top = oy + first * scale - text_size * 0.85
    return {
        "leading_pt": float(np.clip(np.median(np.diff(targets)) * scale, 14.0, 50.0)),
        "margin_left_pt": float(np.clip(ox + detection.x_left * scale + 4.0, 12.0, 120.0)),
        "margin_right_pt": float(np.clip(page_width_pt - (ox + detection.x_right * scale) + 4.0, 12.0, 120.0)),
        "margin_top_pt": float(np.clip(top, 12.0, 240.0)),
        "first_page_margin_top_pt": float(np.clip(top, 12.0, 320.0)),
        "margin_bottom_pt": float(np.clip(page_height_pt - (oy + last * scale + 2.0), 12.0, 180.0)),
        "text_size_pt": text_size,
        "snap_to_lines": True,
        "baseline_offset_pt": 0.0,
        "header_placement": "first_line",
    }


def build_electronic_scan(
    image: Image.Image, *, bleach_strength: float = 0.65, straighten_lines: bool = True, redraw_lines: bool = False,
    page_width_pt: float | None = None, page_height_pt: float | None = None,
    size_mode: str = "match_source", text_size_pt: float = 15.0,
) -> ElectronicScanResult:
    """依次漂白、检测、处理横线，并按需生成推荐书写版式。"""
    cleaned = bleach_to_electronic_scan(image, bleach_strength=bleach_strength)
    detection = detect_ruled_lines(cleaned)
    straightened = detection.lines_detected and straighten_lines
    redrawn = detection.lines_detected and redraw_lines
    result, checked = straighten_and_redraw_ruled_lines(
        cleaned, detection, straighten_lines=straightened, redraw_lines=redrawn,
    )
    post = checked if straightened or redrawn else None
    layout = {}
    if page_width_pt is not None and page_height_pt is not None:
        layout = compute_detected_layout(
            checked if checked.lines_detected else detection, result.size,
            page_width_pt=page_width_pt, page_height_pt=page_height_pt,
            size_mode=size_mode, text_size_pt=text_size_pt,
        )
    return ElectronicScanResult(result, detection, post, straightened, redrawn, layout)
