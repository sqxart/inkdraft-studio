"""验证纸面识别、几何拉直和墨迹逆映射的像素精度。"""

import numpy as np
import pytest
from PIL import Image, ImageDraw

from inkdraft_core import paper_geometry as geometry
from inkdraft_core.paper_realism import _MAX_REALISM_PIXELS


UNIT = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
SKEWED = ((0.17, 0.12), (0.86, 0.24), (0.78, 0.87), (0.09, 0.75))
CURVED = ((0.515, 0.095), (0.882, 0.554), (0.435, 0.896), (0.072, 0.441))


def _project(homography, points):
    """以齐次坐标计算参考透视位置。"""
    xy = np.asarray(points)
    result = np.column_stack((xy, np.ones(len(xy)))) @ homography.T
    return result[:, :2] / result[:, 2:]


def _polygon_mask(size, quad):
    """把归一化四角绘制成用于计算重合度的掩膜。"""
    image = Image.new("1", size)
    ImageDraw.Draw(image).polygon([tuple(point) for point in np.asarray(quad) * size], fill=1)
    return np.asarray(image)


def _perspective_scene(image, size, quad):
    """构造带有桌面底色的四角歪斜纸张。"""
    source = np.asarray(UNIT) * image.size
    coefficients = geometry.solve_perspective_coeffs(source, np.asarray(quad) * size)
    return image.transform(size, Image.Transform.PERSPECTIVE, coefficients, Image.Resampling.BICUBIC,
                           fillcolor=(79, 56, 44))


def test_validate_quad_and_default_midpoints():
    """接受归一化与像素四角，按上右下左返回边中点。"""
    assert geometry.validate_quad(np.asarray(UNIT, dtype=np.float32)) == UNIT
    assert geometry.validate_quad(((-5, 2), (13, 2), (13, 9), (-5, 9)), normalized=False)[0] == (-5.0, 2.0)
    expected = ((0.5, 0.0), (1.0, 0.5), (0.5, 1.0), (0.0, 0.5))
    assert geometry.default_curve_midpoints(UNIT) == expected
    assert geometry.validate_curve_midpoints(expected, UNIT) == expected
    assert geometry.validate_curve_midpoints(CURVED, SKEWED) == CURVED


@pytest.mark.parametrize("quad,message", [
    ([(0, 0), (1, 0), (0.3, 0.25), (0, 1)], "严格凸"),
    ([(0, 0), (0.5, 0), (1, 0), (0, 1)], "严格凸"),
    ([(0, 0), (0.5, 0), (1, 0.0001), (0, 1)], "严格凸"),
    ([(0, 0), (1, 1), (1, 0), (0, 1)], "严格凸"),
    ([(0, 0), (0, 1), (1, 1), (1, 0)], "顺时针"),
    ([(0, 0), (1, 0), (1, 0), (0, 1)], "严格凸"),
    ([(0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1)], "面积"),
    ([(0, 0), (1.01, 0), (1, 1), (0, 1)], "0 到 1"),
    ([(np.nan, 0), *UNIT[1:]], "有限"),
    ([(0, np.inf), *UNIT[1:]], "有限"),
    ([(False, 0), *UNIT[1:]], "布尔"),
    ([(0, np.bool_(False)), *UNIT[1:]], "布尔"),
    (UNIT[:3], "4 个二维"),
])
def test_validate_quad_rejects_invalid_points(quad, message):
    """拒绝非数值坐标、退化形状和超出规范的四角。"""
    with pytest.raises(ValueError, match=message):
        geometry.validate_quad(quad)


@pytest.mark.parametrize("top,message", [
    ((0.5, 0.23), "偏移"), ((np.nan, 0.1), "有限"), ((0.5, np.inf), "有限"),
    ((True, 0.1), "布尔"), ((-0.01, 0), "0 到 1"),
])
def test_validate_curve_midpoints_rejects_invalid_points(top, message):
    """拒绝超出归一化范围或偏离对应边太远的中点。"""
    with pytest.raises(ValueError, match=message):
        geometry.validate_curve_midpoints((top, *geometry.default_curve_midpoints(UNIT)[1:]), UNIT)


def test_validate_curve_midpoints_rejects_fold():
    """中点偏移各自达标时仍能识别联合造成的曲面折叠。"""
    narrow = ((0.2, 0.2), (0.8, 0.2), (0.8, 0.5), (0.2, 0.5))
    midpoints = ((0.5, 0.38), (0.8, 0.35), (0.5, 0.32), (0.2, 0.35))
    assert geometry.validate_curve_midpoints(midpoints) == midpoints
    with pytest.raises(ValueError, match="折叠"):
        geometry.validate_curve_midpoints(midpoints, narrow)


def test_perspective_coeffs_and_homography():
    """求解两组坐标并对照已知单应矩阵验证角点和内部点。"""
    dst = np.asarray(SKEWED) * (1080, 720)
    known = np.array(((1.08, 0.19, 70), (-0.07, 0.86, 41), (0.00049, -0.00035, 1)))
    src = _project(known, dst)
    coeffs = geometry.solve_perspective_coeffs(src, dst)
    assert isinstance(coeffs, tuple) and len(coeffs) == 8
    np.testing.assert_allclose(coeffs, known.ravel()[:8], atol=1e-10)
    matrix = geometry.solve_homography(src, dst)
    assert matrix.shape == (3, 3) and matrix.dtype == np.float64
    probes = np.vstack((dst, [[420, 480], [190, 320]]))
    np.testing.assert_allclose(_project(matrix, probes), _project(known, probes), atol=1e-10)
    with pytest.raises(ValueError, match="严格凸"):
        geometry.solve_homography(src, ((0, 0), (1, 0), (2, 0), (3, 0)))


def test_detect_paper_quad_on_desk():
    """识别带印刷线和明暗渐变的歪斜纸面并验证轮廓重合度。"""
    width, height = 640, 520
    shade = np.linspace(1.0, 0.73, 420)[None, :, None]
    paper_rgb = np.broadcast_to(shade * (254, 250, 241), (320, 420, 3)).astype(np.uint8).copy()
    paper_rgb[33::26] = (160, 74, 77)
    paper = Image.fromarray(paper_rgb)
    scene = _perspective_scene(paper, (width, height), SKEWED)
    detected = geometry.detect_paper_quad(scene)
    reference, candidate = (_polygon_mask(scene.size, quad) for quad in (SKEWED, detected))
    assert (reference & candidate).sum() / (reference | candidate).sum() > 0.85
    np.testing.assert_allclose(detected, SKEWED, atol=0.035)


@pytest.mark.parametrize("kind", ["white", "desk", "gradient", "tiny"])
def test_detect_paper_quad_fallback(kind):
    """无可信纸边的单色、渐变与微小图像统一回退。"""
    if kind == "gradient":
        gradient = np.broadcast_to(np.arange(240, dtype=np.uint8), (144, 240))
        image = Image.fromarray(gradient)
    else:
        image = Image.new("RGB", (1, 1) if kind == "tiny" else (240, 144),
                          "white" if kind == "white" else (81, 56, 33))
    assert geometry.detect_paper_quad(image) == geometry._DEFAULT_FALLBACK_QUAD


def test_rectify_paper_image_and_flatten_lighting():
    """校验拉直后物理边长、印刷位置和柔和匀光。"""
    y, x = np.indices((240, 320))
    shade = 1.0 - 0.45 * (x / 319) ** 1.4
    paper = np.broadcast_to([249, 244, 233], (240, 320, 3)).copy()
    paper[117:123] = (201, 53, 58)
    paper = (paper * shade[:, :, None]).astype(np.uint8)
    scene = _perspective_scene(Image.fromarray(paper), (440, 360), SKEWED)
    rectified = geometry.rectify_paper_image(scene, SKEWED)
    even = geometry.rectify_paper_image(scene, SKEWED, flatten_lighting=True)
    edges = np.linalg.norm((np.roll(SKEWED, -1, axis=0) - SKEWED) * scene.size, axis=1)
    assert rectified.size == even.size == (round(max(edges[::2])), round(max(edges[1::2])))
    raw, leveled = np.asarray(rectified, dtype=float), np.asarray(even, dtype=float)
    w, h = even.size
    cx = int(0.75 * w)
    assert abs(np.argmin(raw[20:-20, cx, 1]) + 20 - h / 2) < 4
    left = slice(w // 15, w // 5)
    right = slice(w * 3 // 4, w * 9 // 10)
    original_difference = raw[30:60, left].mean() - raw[30:60, right].mean()
    leveled_difference = leveled[30:60, left].mean() - leveled[30:60, right].mean()
    assert original_difference > 55 and 0 < leveled_difference < original_difference * 0.45
    red_line = leveled[h // 2, right].mean(axis=0)
    assert red_line[0] - red_line[1] > 95 and red_line[0] < 225
    assert leveled[40, cx, 0] - leveled[40, cx, 2] > 8
    capped = geometry.rectify_paper_image(scene, SKEWED, max_pixels=8_000)
    assert capped.width * capped.height <= 8_000
    assert capped.width / capped.height == pytest.approx(w / h, abs=0.025)


def test_rectify_orientation_and_transparency():
    """先还原 EXIF 方向，再用暖白承托透明像素。"""
    image = Image.new("RGBA", (120, 80))
    ImageDraw.Draw(image).rectangle((0, 0, 25, 18), fill=(190, 20, 30, 255))
    image.getexif()[274] = 6
    rectified = geometry.rectify_paper_image(image, UNIT)
    assert rectified.size == (80, 120)
    assert rectified.getpixel((70, 10)) == (190, 20, 30)
    assert rectified.getpixel((20, 70)) == (252, 251, 248)


@pytest.mark.parametrize("curved", [False, True])
def test_warp_ink_mapping_and_outside_white(curved):
    """按独立参考几何验证多处墨迹位置、颜色和边界填白。"""
    w, h = 180, 160
    target_size = (303, 237)
    y, x = np.indices((h, w), dtype=float)
    source = np.dstack((20 + x * 200 / w, 25 + y * 195 / h, np.full((h, w), 75))).astype(np.uint8)
    points = np.array(((0.2, 0.12), (0.32, 0.72), (0.51, 0.51), (0.81, 0.27), (0.83, 0.85)))
    warped = geometry.warp_ink_to_scene(source, target_size, SKEWED, CURVED if curved else None)
    if curved:
        u, v = points.T[:, :, None]
        tl, tr, br, bl = np.asarray(SKEWED)

        def bezier(t, start, end, midpoint):
            """用二阶贝塞尔公式独立计算边界参考位置。"""
            control = 2 * np.asarray(midpoint) - (start + end) / 2
            return (1 - t) ** 2 * start + 2 * t * (1 - t) * control + t ** 2 * end

        top = bezier(u, tl, tr, CURVED[0])
        right = bezier(v, tr, br, CURVED[1])
        bottom = bezier(u, bl, br, CURVED[2])
        left = bezier(v, tl, bl, CURVED[3])
        bilinear = (1 - v) * ((1 - u) * tl + u * tr) + v * ((1 - u) * bl + u * br)
        expected = (1 - v) * top + v * bottom + (1 - u) * left + u * right - bilinear
        np.testing.assert_allclose(np.column_stack(geometry.eval_coons_patch(
            points[:, 0], points[:, 1], SKEWED, CURVED)), expected, atol=1e-12)
        assert warped[35, 155, 2] == 75  # 位于向上弯出的纸面内部。
        assert warped[12, 155, 2] == 255
    else:
        expected = _project(geometry.solve_homography(SKEWED, UNIT), points)
        np.testing.assert_array_equal(warped, geometry.warp_ink_to_scene(
            source, target_size, SKEWED, geometry.default_curve_midpoints(SKEWED)))
        assert warped[35, 155, 2] == 255
    px, py = (expected * target_size).astype(int).T
    expected_color = np.column_stack((20 + points[:, 0] * 200, 25 + points[:, 1] * 195, np.full(5, 75)))
    np.testing.assert_allclose(warped[py, px], expected_color, atol=2.5)
    assert warped.shape == (237, 303, 3) and warped.dtype == np.uint8
    assert np.all(warped[:12] == 255) and np.all(warped[:, -12:] == 255)


def test_coons_edges_and_straight_midpoints():
    """边界严格通过指定中点，直边情形精确退化到双线性角点插值。"""
    u, v = np.array((0.5, 1, 0.5, 0)), np.array((0, 0.5, 1, 0.5))
    x, y = geometry.eval_coons_patch(u, v, SKEWED, CURVED)
    np.testing.assert_allclose(np.column_stack((x, y)), CURVED, atol=1e-14)
    x, y = geometry.eval_coons_patch(u, v, UNIT, geometry.default_curve_midpoints(UNIT))
    np.testing.assert_array_equal(x, u)
    np.testing.assert_array_equal(y, v)


def test_warp_rejects_excess_destination_and_source_pixels():
    """在变换之前分别拒绝超过单页预算的目标和源墨迹。"""
    small = np.zeros((8, 12, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="目标尺寸.*像素预算"):
        geometry.warp_ink_to_scene(small, (_MAX_REALISM_PIXELS + 1, 1), UNIT)
    oversized = np.broadcast_to(small[0, 0], (3001, 3000, 3))
    with pytest.raises(ValueError, match="源墨迹.*像素预算"):
        geometry.warp_ink_to_scene(oversized, (8, 8), UNIT)


def test_coons_17x17_catches_fine_fold_and_touching_desk_quad() -> None:
    """十七乘十七采样拦截粗网格漏网的局部折叠，贴边高对比纸照仍准确检出。"""
    inset = ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))
    midpoints = ((0.7068, 0.0908), (0.7809, 0.4311), (0.4465, 0.8162), (0.1694, 0.646))
    with pytest.raises(ValueError, match="折叠"):
        geometry.validate_curve_midpoints(midpoints, inset)

    close_quad = ((0.14, 0.08), (0.99, 0.06), (0.98, 0.99), (0.09, 0.99))
    scene = Image.new("RGB", (320, 420), (62, 46, 36))
    ImageDraw.Draw(scene).polygon([(round(x * 320), round(y * 420)) for x, y in close_quad], fill=(242, 237, 226))
    detected = geometry.detect_paper_quad(scene)
    assert detected != geometry._DEFAULT_FALLBACK_QUAD
    ref, cand = _polygon_mask(scene.size, close_quad), _polygon_mask(scene.size, detected)
    assert (ref & cand).sum() / (ref | cand).sum() > 0.90
