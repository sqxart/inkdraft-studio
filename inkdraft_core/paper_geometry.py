"""校验纸面几何并在照片、平面纸张与弯曲纸面之间映射。"""

from collections import deque
from numbers import Real

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

Point2D = tuple[float, float]
QuadPoints = tuple[Point2D, Point2D, Point2D, Point2D]
CurveMidpoints = tuple[Point2D, Point2D, Point2D, Point2D]

_DEFAULT_FALLBACK_QUAD = ((0.04, 0.04), (0.96, 0.04), (0.96, 0.96), (0.04, 0.96))
_MIN_QUAD_AREA = 0.02


def _validate_points(points, *, normalized: bool, label: str) -> tuple[Point2D, ...]:
    """保留原始数值类型信息，避免数组转换把布尔值隐式转成数字。"""
    try:
        values = tuple(tuple(point) for point in points)
        if len(values) != 4 or any(len(point) != 2 for point in values):
            raise ValueError
        if any(not isinstance(value, Real) or isinstance(value, (bool, np.bool_))
               for point in values for value in point):
            raise ValueError
        values = tuple((float(x), float(y)) for x, y in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label}须包含 4 个二维数值坐标，不能使用布尔值") from exc
    if not np.isfinite(values).all():
        raise ValueError(f"{label}坐标须为有限数值")
    if normalized and any(not 0.0 <= value <= 1.0 for point in values for value in point):
        raise ValueError(f"{label}归一化坐标须在 0 到 1 之间")
    return values


def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """计算二维向量的带符号叉积。"""
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def validate_quad(quad, *, normalized: bool = True) -> QuadPoints:
    """校验图像坐标系下顺时针排列的严格凸四边形。"""
    points = _validate_points(quad, normalized=normalized, label="纸张四角")
    array = np.asarray(points)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        edges = np.roll(array, -1, axis=0) - array
        lengths = np.hypot(edges[:, 0], edges[:, 1])
        directions = edges / lengths[:, None]
    # 单位边向量的叉积等于转角正弦，与像素尺度无关。
    if not np.isfinite(lengths).all() or not np.all(_cross(directions, np.roll(directions, -1, axis=0)) > 1e-3):
        raise ValueError("纸张四角须按左上、右上、右下、左下顺时针排列并构成严格凸四边形")
    if normalized and 0.5 * _cross(array, np.roll(array, -1, axis=0)).sum() < _MIN_QUAD_AREA:
        raise ValueError(f"纸张四角的归一化面积须至少为 {_MIN_QUAD_AREA}")
    if normalized:
        solve_homography(points, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)), _prevalidated=True)
    return points


def default_curve_midpoints(quad: QuadPoints) -> CurveMidpoints:
    """返回上、右、下、左四条边的几何中点。"""
    return tuple(((x + nx) * 0.5, (y + ny) * 0.5)
                 for (x, y), (nx, ny) in zip(quad, (*quad[1:], quad[0])))


def _coons_correction(quad: np.ndarray, midpoints: np.ndarray) -> np.ndarray:
    """将边中点的偏移换算为二阶贝塞尔边界的曲率项。"""
    # C = 2M - (P0 + P1)/2，边界可写作线性弦加上 4t(1-t) 倍的中点偏移。
    return 4.0 * (midpoints - (quad + np.roll(quad, -1, axis=0)) * 0.5)


def _eval_coons(u, v, quad, correction, *, derivatives: bool = False):
    """计算 Coons 点或其两个参数方向的解析导数。"""
    u, v = np.asarray(u)[..., None], np.asarray(v)[..., None]
    tl, tr, br, bl = quad
    top, right, bottom, left = correction
    horizontal = (1 - v) * top + v * bottom
    vertical = (1 - u) * left + u * right
    uv, vv = u * (1 - u), v * (1 - v)
    # 四条直弦混合后减去双线性角点插值，只余一份双线性项与边界曲率项。
    if derivatives:
        du = (1 - v) * (tr - tl) + v * (br - bl) + (1 - 2 * u) * horizontal + vv * (right - left)
        dv = (1 - u) * (bl - tl) + u * (br - tr) + uv * (bottom - top) + (1 - 2 * v) * vertical
        return du, dv
    return (1 - v) * (tl + u * (tr - tl)) + v * (bl + u * (br - bl)) + uv * horizontal + vv * vertical


def eval_coons_patch(u: np.ndarray, v: np.ndarray, quad: np.ndarray, midpoints: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """计算参数点对应的纸面坐标，参数数组可广播。"""
    quad = np.asarray(quad, dtype=np.float64)
    points = _eval_coons(u, v, quad, _coons_correction(quad, np.asarray(midpoints, dtype=np.float64)))
    return points[..., 0], points[..., 1]


def _validate_coons_jacobian(quad: np.ndarray, midpoints: np.ndarray) -> None:
    """在十七乘十七的规则网格上排除局部折叠和退化。"""
    grid = np.linspace(0.0, 1.0, 17)
    du, dv = _eval_coons(grid[None, :], grid[:, None], quad, _coons_correction(quad, midpoints), derivatives=True)
    if not np.all(_cross(du, dv) > 1e-4):
        raise ValueError("纸张曲面发生折叠或局部退化，雅可比行列式须为正")


def validate_curve_midpoints(midpoints, quad: QuadPoints | None = None) -> CurveMidpoints:
    """校验四个归一化边中点及曲面在规则网格上的局部方向。"""
    points = _validate_points(midpoints, normalized=True, label="纸张曲线中点")
    if quad is not None:
        corners = validate_quad(quad)
        if np.any(np.linalg.norm(np.asarray(points) - default_curve_midpoints(corners), axis=1) > 0.22):
            raise ValueError("纸张曲线中点距对应弦中点的偏移不能超过 0.22")
        _validate_coons_jacobian(np.asarray(corners), np.asarray(points))
    return points


def _normalize_homography_points(points: QuadPoints) -> tuple[np.ndarray, np.ndarray]:
    """将四角平移到质心并按均方根距离缩放，改善求解条件数。"""
    array = np.asarray(points, dtype=np.float64)
    center = array.mean(axis=0)
    centered = array - center
    scale = np.sqrt(2.0) / np.sqrt(np.mean(np.sum(centered ** 2, axis=1)))
    transform = np.array(((scale, 0, -scale * center[0]), (0, scale, -scale * center[1]), (0, 0, 1)))
    return centered * scale, transform


def solve_homography(src_quad, dst_quad, *, _prevalidated: bool = False) -> np.ndarray:
    """求解从目标四角到源四角的双精度单应矩阵。"""
    src_pts = src_quad if _prevalidated else validate_quad(src_quad, normalized=False)
    dst_pts = dst_quad if _prevalidated else validate_quad(dst_quad, normalized=False)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        src, src_transform = _normalize_homography_points(src_pts)
        dst, dst_transform = _normalize_homography_points(dst_pts)
    x, y = dst.T
    X, Y = src.T
    matrix = np.zeros((8, 8), dtype=np.float64)
    matrix[::2, :3] = np.column_stack((x, y, np.ones(4)))
    matrix[1::2, 3:6] = matrix[::2, :3]
    matrix[::2, 6:] = -dst * X[:, None]
    matrix[1::2, 6:] = -dst * Y[:, None]
    try:
        if (not np.isfinite(matrix).all() or not np.isfinite(src_transform).all()
                or not np.isfinite(dst_transform).all()
                or np.linalg.cond(matrix) > 1e12 or abs(np.linalg.det(matrix)) < 1e-12):
            raise ValueError("纸张透视方程奇异或病态")
        coeffs = np.linalg.solve(matrix, src.ravel())
        local = np.append(coeffs, 1.0).reshape(3, 3)
        if not np.isfinite(local).all() or abs(np.linalg.det(local)) < 1e-12:
            raise ValueError("纸张透视矩阵奇异或包含非有限系数")
        homography = np.linalg.solve(src_transform, local @ dst_transform)
    except np.linalg.LinAlgError as exc:
        raise ValueError("纸张透视矩阵不可逆") from exc
    if not np.isfinite(homography).all():
        raise ValueError("纸张透视矩阵包含非有限系数")
    return homography


def solve_perspective_coeffs(src_quad, dst_quad) -> tuple[float, ...]:
    """返回 Pillow 透视采样所需、分母常数项为一的八个系数。"""
    homography = solve_homography(src_quad, dst_quad)
    if abs(homography[2, 2]) <= np.finfo(np.float64).eps * np.max(np.abs(homography[2])):
        raise ValueError("纸张透视在坐标原点处的分母为零，无法生成 Pillow 系数")
    return tuple((homography / homography[2, 2]).ravel()[:8])


def _oriented_rgb(image: Image.Image) -> Image.Image:
    """应用照片方向并以暖白承托透明像素。"""
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        matte = Image.new("RGBA", image.size, (252, 251, 248, 255))
        image = Image.alpha_composite(matte, image.convert("RGBA"))
    return image.convert("RGB")


def _otsu_threshold(score: np.ndarray) -> float:
    """按类间方差估计纸面与背景的分割阈值。"""
    histogram, bins = np.histogram(score, bins=256, range=(float(score.min()), float(score.max())))
    counts = histogram.cumsum(dtype=np.float64)
    weighted = (histogram * np.arange(256)).cumsum()
    between = (weighted[-1] * counts - weighted * counts[-1]) ** 2
    between = between / np.maximum(counts * (counts[-1] - counts), 1)
    optimal = np.flatnonzero(between == between.max())
    return float(np.mean(bins[optimal + 1]))


def _center_component(mask: np.ndarray) -> np.ndarray:
    """提取覆盖图像中心的四连通区域并填补其中的印刷空洞。"""
    height, width = mask.shape
    # 先抠掉与外框连通的背景，中心若落在印刷内容上仍可保留纸面。
    padded = Image.fromarray(np.pad(mask, 1).astype(np.uint8) * 255).copy()
    ImageDraw.floodfill(padded, (0, 0), 128)
    candidate = np.asarray(padded)[1:-1, 1:-1] != 128
    cy, cx = height // 2, width // 2
    component = np.zeros_like(candidate)
    if not candidate[cy, cx]:
        return component
    queue = deque([(cy, cx)])
    component[cy, cx] = True
    while queue:
        y, x = queue.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < height and 0 <= nx < width and candidate[ny, nx] and not component[ny, nx]:
                component[ny, nx] = True
                queue.append((ny, nx))
    return component


def _quad_from_component(mask: np.ndarray) -> np.ndarray:
    """求轮廓凸包并按最小三角面积逐步折叠到四个顶点。"""
    ys = np.flatnonzero(np.any(mask, axis=1))
    # 同行内部点无法成为凸包顶点，只取每行轮廓的左右端点。
    points = sorted({(int(x), int(y)) for y in ys for x in (np.flatnonzero(mask[y])[[0, -1]])})

    def half_hull(ordered):
        """构建单调链凸包的一半并去除共线点。"""
        chain = []
        for x, y in ordered:
            while len(chain) >= 2:
                ax, ay = chain[-2]
                bx, by = chain[-1]
                if (bx - ax) * (y - by) - (by - ay) * (x - bx) > 0:
                    break
                chain.pop()
            chain.append((x, y))
        return chain[:-1]

    hull = np.asarray(half_hull(points) + half_hull(reversed(points)), dtype=np.float64)
    if len(hull) < 4:
        raise ValueError("纸面轮廓不足四角")
    while len(hull) > 4:
        triangle_areas = _cross(hull - np.roll(hull, 1, axis=0), np.roll(hull, -1, axis=0) - hull)
        hull = np.delete(hull, np.argmin(triangle_areas), axis=0)
    return np.roll(hull, -np.argmin(hull.sum(axis=1)), axis=0)


def _has_edge_contrast(score: np.ndarray, quad: np.ndarray) -> bool:
    """核对未贴边的纸缘内外是否存在稳定的正向桌纸对比度。"""
    height, width = score.shape
    along = np.linspace(0.15, 0.85, 11)[:, None]
    distance = max(2.0, min(width, height) * 0.014)
    diffs: list[float] = []
    for start, end in zip(quad, np.roll(quad, -1, axis=0)):
        edge = end - start
        inward = np.array((-edge[1], edge[0])) * (distance / np.linalg.norm(edge))
        inner = np.rint(start + along * edge + inward).astype(int)
        outer = np.rint(start + along * edge - inward).astype(int)
        valid = np.all((outer >= 0) & (outer < (width, height)) & (inner >= 0) & (inner < (width, height)), axis=1)
        if valid.sum() < 4:
            # 允许实拍特写中紧贴画面边缘的纸边免于外侧对比校验。
            continue
        diffs.append(float(np.median(score[inner[valid, 1], inner[valid, 0]] - score[outer[valid, 1], outer[valid, 0]])))
    if len(diffs) < 2:
        return False
    return max(diffs) >= 12.0 and min(diffs) >= -14.0 and (sum(diffs) / len(diffs)) >= 10.0


def _paper_score_map(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    """拟合中心纸面二维光照平面，生成抗阴影渐变的纸面得分图。"""
    height, width = rgb.shape[:2]
    light = rgb @ np.array((0.299, 0.587, 0.114), dtype=np.float32)
    sat = np.ptp(rgb, axis=2)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    xn, yn = xx / max(1, width - 1), yy / max(1, height - 1)
    center = (slice(height // 5, 4 * height // 5), slice(width // 5, 4 * width // 5))
    cl, cs = light[center].ravel(), sat[center].ravel()
    keep = (cl >= np.percentile(cl, 45)) & (cs <= np.percentile(cs, 75) + 8.0)
    if keep.sum() < 16:
        keep = np.ones_like(cl, dtype=bool)
    design = np.column_stack((xn[center].ravel()[keep], yn[center].ravel()[keep], np.ones(int(keep.sum()), dtype=np.float32)))
    coef, *_ = np.linalg.lstsq(design, cl[keep], rcond=None)
    plane = np.clip(coef[0] * xn + coef[1] * yn + coef[2], 32.0, 255.0)
    chroma = rgb / np.maximum(light[:, :, None], 24.0)
    c_ref = np.median(chroma[center].reshape(-1, 3)[keep], axis=0)
    c_dist = np.abs(chroma - c_ref).sum(axis=2)
    score = np.minimum(light / plane, 1.05) * 180.0 - 0.85 * sat - 95.0 * c_dist
    center_p50 = float(np.median(score[center]))
    return score, center_p50


def detect_paper_quad(image: Image.Image) -> QuadPoints:
    """识别亮色纸张的归一化四角，置信度不足时返回安全边距。"""
    try:
        # 先约束采样尺寸，再应用方向和透明处理，避免为检测复制整张照片。
        small = image.resize(tuple(max(1, round(d * min(1.0, 320 / max(image.size)))) for d in image.size),
                             Image.Resampling.BOX)
        rgb = np.asarray(_oriented_rgb(small), dtype=np.float32)
        height, width = rgb.shape[:2]
        if min(width, height) < 12:
            return _DEFAULT_FALLBACK_QUAD
        score, center_p50 = _paper_score_map(rgb)
        low, high = np.percentile(score, (10, 90))
        if high - low < 8.0:
            return _DEFAULT_FALLBACK_QUAD
        lo_bound = low + 0.18 * (high - low)
        hi_bound = max(lo_bound, min(high - 2.0, center_p50 - 8.0))
        threshold = float(np.clip(_otsu_threshold(score), lo_bound, hi_bound))
        binary = Image.fromarray((score > threshold).astype(np.uint8) * 255)
        for kernel in (ImageFilter.MaxFilter(5), ImageFilter.MinFilter(5),
                       ImageFilter.MinFilter(3), ImageFilter.MaxFilter(3)):
            binary = binary.filter(kernel)
        component = _center_component(np.asarray(binary) != 0)
        if not 0.18 <= component.mean() <= 0.985:
            return _DEFAULT_FALLBACK_QUAD
        corners = _quad_from_component(component)
        quad = validate_quad(corners / (width, height))
        if not 0.18 <= 0.5 * _cross(corners, np.roll(corners, -1, axis=0)).sum() / (width * height) <= 0.985:
            return _DEFAULT_FALLBACK_QUAD
        polygon = Image.new("1", (width, height))
        ImageDraw.Draw(polygon).polygon([tuple(p) for p in corners], fill=1)
        mask = np.asarray(polygon)
        if np.count_nonzero(mask & component) / np.count_nonzero(mask | component) >= 0.72 and _has_edge_contrast(score, corners):
            return quad
    except (ValueError, TypeError, OSError, SyntaxError, ZeroDivisionError, OverflowError):
        pass
    return _DEFAULT_FALLBACK_QUAD


def _smooth_paper_white(image: Image.Image) -> Image.Image:
    """从低分辨率图中提取三通道平滑纸白场。"""
    scale = min(1.0, 128 / max(image.size))
    size = tuple(max(1, round(length * scale)) for length in image.size)
    return image.resize(size, Image.Resampling.BOX).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(6.0))


def _check_pixel_budget(max_pixels: int) -> None:
    """校验像素预算为正整数。"""
    if type(max_pixels) is not int or max_pixels < 1:
        raise ValueError("像素预算须为正整数")


def rectify_paper_image(image: Image.Image, quad, *, flatten_lighting: bool = False, max_pixels: int = 16_000_000) -> Image.Image:
    """按归一化四角拉直纸张，并可柔和匀平光照。"""
    _check_pixel_budget(max_pixels)
    normalized = validate_quad(quad)
    # 避免超大未解码原图先完整转置和转换颜色后再裁切，节省峰值内存。
    if getattr(image, "format", None) == "JPEG" and max(image.size) > 4096:
        image.draft("RGB", (4096, 4096))
    if max(image.size) > 4096 and image.width * image.height > max_pixels:
        image = image.copy()
        image.thumbnail((4096, 4096), Image.Resampling.BILINEAR)
    image = _oriented_rgb(image)
    corners = np.asarray(normalized) * image.size
    lengths = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    width = max(64, round(max(lengths[0], lengths[2])))
    height = max(64, round(max(lengths[1], lengths[3])))
    if width * height > max_pixels:
        scale = np.sqrt(max_pixels / (width * height))
        width, height = max(1, int(width * scale)), max(1, int(height * scale))
        if width * height > max_pixels:
            width, height = min(width, max_pixels), min(height, max_pixels // min(width, max_pixels))
    rect = ((0, 0), (width, 0), (width, height), (0, height))
    coeffs = solve_perspective_coeffs(corners, rect)
    output = image.transform((width, height), Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)
    if not flatten_lighting:
        return output

    smooth = _smooth_paper_white(output)
    rgb = np.array(output)
    # 逐通道应用温和增益，保留纸色和印刷线之间的反射率差异。
    for channel, small_field in enumerate(smooth.split()):
        white = np.asarray(small_field.resize(output.size, Image.Resampling.BICUBIC), dtype=np.float32)
        reference = np.float32(np.percentile(white, 90))
        gain = 1.0 + 0.85 * (np.clip(reference / np.maximum(white, 28.0), 0.78, 1.85) - 1.0)
        rgb[:, :, channel] = np.clip(np.rint(rgb[:, :, channel] * gain), 0, 255)
    return Image.fromarray(rgb)


def _inverse_coons_grid(corners, correction, x, y):
    """在粗网格上以单应逆映射为初值，执行七次阻尼牛顿迭代。"""
    unit = ((0, 0), (1, 0), (1, 1), (0, 1))
    inverse = solve_homography(unit, corners)
    target = np.stack(np.broadcast_arrays(x, y), axis=-1)
    denominator = inverse[2, 0] * x + inverse[2, 1] * y + inverse[2, 2]
    projected = target @ inverse[:2, :2].T + inverse[:2, 2]
    uv = np.divide(projected, denominator[..., None], out=np.full_like(projected, 0.5),
                   where=np.abs(denominator[..., None]) > 1e-10)
    np.clip(uv, -0.5, 1.5, out=uv)
    for _ in range(7):
        u, v = uv[..., 0], uv[..., 1]
        error = _eval_coons(u, v, corners, correction) - target
        du, dv = _eval_coons(u, v, corners, correction, derivatives=True)
        det = _cross(du, dv)
        # 用二维叉积写出逆雅可比，并限制外推区域的单步距离。
        step = np.stack((_cross(error, dv), _cross(du, error)), axis=-1)
        np.divide(step, det[..., None], out=step, where=np.abs(det[..., None]) > 1e-12)
        step[np.abs(det) <= 1e-12] = 0
        damping = np.maximum(1.0, np.max(np.abs(step), axis=-1) / 0.35)
        uv -= step / damping[..., None]
    return uv


def _curve_scanline_crossings(corners: np.ndarray, correction: np.ndarray, y: np.ndarray) -> list[np.ndarray]:
    """计算二阶边界与像素中心扫描线的交点。"""
    crossings = []
    for origin, end, bend in zip(corners, np.roll(corners, -1, axis=0), correction):
        slope = end - origin + bend

        def edge(t):
            """按贝塞尔边界的二次多项式计算纵坐标。"""
            return origin[1] + t * (slope[1] - t * bend[1])

        turn = slope[1] / (2 * bend[1]) if bend[1] else -1.0
        knots = (0.0, turn, 1.0) if 0 < turn < 1 else (0.0, 1.0)
        # 在纵向单调段内求唯一交点，半开区间避免在共用顶点重复计数。
        for start, stop in zip(knots, knots[1:]):
            first, last = edge(start), edge(stop)
            low, high = np.searchsorted(y, (min(first, last), max(first, last)))
            if low == high:
                continue
            line = y[low:high]
            a, b = np.full_like(line, start), np.full_like(line, stop)
            for _ in range(32):
                mid = (a + b) * 0.5
                before = (edge(mid) < line) == (first < last)
                a = np.where(before, mid, a)
                b = np.where(before, b, mid)
            t = (a + b) * 0.5
            crossing = np.full_like(y, np.inf)
            crossing[low:high] = origin[0] + t * (slope[0] - t * bend[0])
            crossings.append(crossing)
    return crossings


def _warp_curved(vector_rgb, size, corners, midpoints):
    """仅在曲面包围区域内反解坐标并分段双线性采样墨迹。"""
    output = np.full((size[1], size[0], 3), 255, dtype=np.uint8)
    correction = _coons_correction(corners, midpoints)
    # 贝塞尔控制多边形包住完整边界，也覆盖切向偏移产生的极值。
    controls = 2 * midpoints - 0.5 * (corners + np.roll(corners, -1, axis=0))
    bounds = np.concatenate((corners, controls))
    margin = np.ptp(bounds, axis=0) * 0.04
    x0, y0 = np.maximum(0, np.floor(bounds.min(axis=0) - margin)).astype(int)
    x1, y1 = np.minimum(size, np.ceil(bounds.max(axis=0) + margin)).astype(int)
    width, height = x1 - x0, y1 - y0
    if width <= 0 or height <= 0:
        return output
    stride = 4
    x = x0 + (np.arange((width + stride - 1) // stride + 2)[None, :] - 0.5) * stride
    y = y0 + (np.arange((height + stride - 1) // stride + 2)[:, None] - 0.5) * stride
    coarse = _inverse_coons_grid(corners, correction, x, y)
    # 以像素中心对齐粗网格，额外采样一圈供 ROI 边缘插值。
    box = (1, 1, 1 + width / stride, 1 + height / stride)
    u, v = (np.asarray(Image.fromarray(coarse[..., axis].astype(np.float32)).resize(
        (width, height), Image.Resampling.BILINEAR, box=box)) for axis in range(2))
    pixel_x = np.arange(x0, x1) + 0.5
    # 底边和左边的中点偏移与参数方向无关，按顺时针边界判定实际覆盖区。
    crossings = _curve_scanline_crossings(corners, correction, np.arange(y0, y1) + 0.5)
    sh, sw = vector_rgb.shape[:2]
    rows = max(1, 200_000 // width)
    for start in range(0, height, rows):
        end = min(start + rows, height)
        uu, vv = u[start:end], v[start:end]
        inside = (0 <= uu) & (uu <= 1) & (0 <= vv) & (vv <= 1)
        # 粗网格在曲面外可落到另一组解，使用真实边界消除插值带出的离散墨点。
        covered = np.zeros_like(inside)
        for crossing in crossings:
            covered ^= pixel_x >= crossing[start:end, None]
        inside &= covered
        sx, sy = np.clip(uu[inside] * sw - 0.5, 0, sw - 1), np.clip(vv[inside] * sh - 0.5, 0, sh - 1)
        ix, iy = sx.astype(np.intp), sy.astype(np.intp)
        jx, jy = np.minimum(ix + 1, sw - 1), np.minimum(iy + 1, sh - 1)
        dx, dy = (sx - ix).astype(np.float32)[:, None], (sy - iy).astype(np.float32)[:, None]
        top = vector_rgb[iy, ix] * (1 - dx) + vector_rgb[iy, jx] * dx
        bottom = vector_rgb[jy, ix] * (1 - dx) + vector_rgb[jy, jx] * dx
        output[y0 + start:y0 + end, x0:x1][inside] = np.rint(top * (1 - dy) + bottom * dy).astype(np.uint8)
    return output


def warp_ink_to_scene(vector_rgb: np.ndarray, target_size: tuple[int, int], quad, curve_midpoints=None, *,
                      quad_in_pixels: bool = False, max_pixels: int = 9_000_000) -> np.ndarray:
    """将平面 RGB 墨迹投射到照片纸面，纸面以外填纯白。"""
    _check_pixel_budget(max_pixels)
    width, height = target_size
    if type(width) is not int or type(height) is not int or min(width, height) < 1 or width * height > max_pixels:
        raise ValueError(f"目标尺寸须为正整数且不超过 {max_pixels} 像素预算")
    if (not isinstance(vector_rgb, np.ndarray) or vector_rgb.dtype != np.uint8
            or vector_rgb.ndim != 3 or vector_rgb.shape[2] != 3 or min(vector_rgb.shape[:2]) < 1):
        raise ValueError("源墨迹须为非空 uint8 RGB 图像")
    sh, sw = vector_rgb.shape[:2]
    if sw * sh > max_pixels:
        raise ValueError(f"源墨迹超过 {max_pixels} 像素预算")

    points = validate_quad(quad, normalized=not quad_in_pixels)
    scale = np.ones(2) if quad_in_pixels else np.asarray(target_size)
    corners = np.asarray(points) * scale
    if curve_midpoints is not None:
        if quad_in_pixels:
            midpoints = np.asarray(_validate_points(curve_midpoints, normalized=False, label="纸张曲线中点"))
            span = np.ptp(corners, axis=0)
            origin = corners.min(axis=0)
            _validate_coons_jacobian((corners - origin) / span, (midpoints - origin) / span)
            deviation = (midpoints - default_curve_midpoints(points)) / target_size
        else:
            mids = validate_curve_midpoints(curve_midpoints, points)
            midpoints = np.asarray(mids) * scale
            deviation = np.asarray(mids) - default_curve_midpoints(points)
        if np.max(np.linalg.norm(deviation, axis=1)) > 1e-4:
            return _warp_curved(vector_rgb, target_size, corners, midpoints)

    source = Image.fromarray(vector_rgb)
    edges = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    # 大幅缩小时先做面积采样，减少细线在透视映射中的拍频。
    prefilter = tuple(original if projected >= 0.75 * original else max(1, round(projected * 1.5))
                      for original, projected in ((sw, min(edges[0], edges[2])), (sh, min(edges[1], edges[3]))))
    if prefilter != source.size:
        source = source.resize(prefilter, Image.Resampling.BOX)
    sw, sh = source.size
    source_quad = ((0, 0), (sw, 0), (sw, sh), (0, sh))
    # 将求解原点移到纸面内部，确保 Pillow 分母常数项有限。
    center = corners.mean(axis=0)
    homography = solve_homography(source_quad, corners - center)
    homography[:, 2] -= homography[:, :2] @ center
    if abs(homography[2, 2]) > np.finfo(np.float64).eps * np.max(np.abs(homography[2])):
        coeffs = tuple((homography / homography[2, 2]).ravel()[:8])
        warped = source.transform(target_size, Image.Transform.PERSPECTIVE, coeffs,
                                  Image.Resampling.BILINEAR, fillcolor=(255, 255, 255))
        return np.array(warped)
    return _warp_planar_at_origin(source, target_size, corners, homography)


def _warp_planar_at_origin(source, size, corners, homography):
    """画布原点位于透视消失线时，从纸面包围框的局部原点采样。"""
    output = np.full((size[1], size[0], 3), 255, dtype=np.uint8)
    x0, y0 = np.maximum(0, np.floor(corners.min(axis=0))).astype(int)
    x1, y1 = np.minimum(size, np.ceil(corners.max(axis=0))).astype(int)
    if x0 >= x1 or y0 >= y1:
        return output
    offset = np.array((x0, y0))
    homography[:, 2] += homography[:, :2] @ offset
    if abs(homography[2, 2]) <= np.finfo(np.float64).eps * np.max(np.abs(homography[2])):
        # 把局部输出原点平移整数行或列，绕开分母为零的消失线。
        axis = int(np.argmax(np.abs(homography[2, :2])))
        offset[axis] -= 1
        homography[:, 2] -= homography[:, axis]
    x, y = offset
    coeffs = tuple((homography / homography[2, 2]).ravel()[:8])
    pixels = source.transform((x1 - x, y1 - y), Image.Transform.PERSPECTIVE, coeffs,
                              Image.Resampling.BILINEAR, fillcolor=(255, 255, 255))
    output[y0:y1, x0:x1] = np.asarray(pixels)[y0 - y:, x0 - x:]
    return output
