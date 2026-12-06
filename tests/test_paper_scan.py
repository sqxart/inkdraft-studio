"""用合成纸面检验电子扫描的像素精度、纸线网格和表格降级。"""

import numpy as np
import pytest
from PIL import Image, ImageDraw

from inkdraft_core.paper_library import PaperRecommendedLayout
from inkdraft_core.paper_realism import _fit_paper_image
from inkdraft_core.paper_scan import (
    bleach_to_electronic_scan,
    build_electronic_scan,
    compute_detected_layout,
    detect_ruled_lines,
    straighten_and_redraw_ruled_lines,
)


def _draw_rule(pixels, center, thickness, color):
    """通过像素覆盖面积合成具有亚像素位置的印刷横线。"""
    rows = np.arange(pixels.shape[0])[:, None]
    coverage = np.clip(np.minimum(rows + 0.5, center + thickness / 2.0)
                       - np.maximum(rows - 0.5, center - thickness / 2.0), 0.0, 1.0)
    pixels[:] = np.rint(pixels * (1.0 - coverage[:, :, None]) + np.asarray(color) * coverage[:, :, None])


def _circle_size(pixels):
    """用红色实心区域的像素包围盒计算校徽的宽高。"""
    rows, columns = np.nonzero(pixels[24:110, :, 1] < 100)
    return int(np.ptp(columns) + 1), int(np.ptp(rows) + 1)


@pytest.fixture(scope="module")
def ruled_paper():
    """合成带圆校徽、变化端点和间距扰动的弓弯红线纸。"""
    width, height = 760, 1130
    image = Image.new("RGB", (width, height), "white")
    ImageDraw.Draw(image).ellipse((337, 29, 409, 101), fill=(189, 24, 38))
    pixels = np.array(image)
    for index in range(22):
        left = 60 + index % 3
        right = 700 - index % 4
        unit = (np.arange(left, right + 1) - 60) / 640.0
        center = 147 + index * 41.5 + 2.1 * np.sin(index * 1.4)
        center = center + (5.0 + 0.65 * np.sin(index)) * np.sin(unit * np.pi) + 5.0 * (unit - 0.5)
        bold = index in (0, 21)
        _draw_rule(pixels[:, left:right + 1], center, 4.8 if bold else 1.65,
                   (172, 30, 41) if bold else (202, 61, 76))
    return Image.fromarray(pixels)


def test_bleach_white_paper_in_slanted_light():
    """斜向光照、角落暗角和暖色纸底在全页漂白为纯白。"""
    y, x = np.mgrid[0:1:521j, 0:1:711j]
    shade = 1.0 - 0.39 * (0.68 * x + 0.32 * y) - 0.35 * ((x - 0.5)**2 + (y - 0.5)**2)
    paper = np.rint(shade[:, :, None] * (252, 242, 222)).astype(np.uint8)
    result = np.asarray(bleach_to_electronic_scan(Image.fromarray(paper)))
    np.testing.assert_array_equal(np.percentile(result, (50, 75), axis=(0, 1)), np.full((2, 3), 255))
    assert np.all(result == 255)


def test_bleach_preserves_colored_logo_and_line_edges():
    """保留深色校徽、细红线和蓝线的色相及抗锯齿过渡。"""
    image = Image.new("RGB", (720, 550), "white")
    ImageDraw.Draw(image).ellipse((50, 45, 255, 250), fill=(201, 32, 41))
    pixels = np.array(image)
    columns = np.arange(42, 670)
    curve = columns / 170.0
    _draw_rule(pixels[:, 42:670], 310 + curve, 1.25, (211, 25, 43))
    _draw_rule(pixels[:, 42:670], 375 + curve, 1.30, (36, 54, 216))
    y, x = np.mgrid[0:1:550j, 0:1:720j]
    light = (0.90 - 0.33 * x - 0.17 * y)[:, :, None] * np.asarray([1.0, 0.96, 0.87])
    photo = Image.fromarray(np.rint(pixels * light).astype(np.uint8))
    clean = np.asarray(bleach_to_electronic_scan(photo)).astype(int)
    logo = clean[65:220, 100:210]
    assert np.percentile(logo[:, :, 0] - logo[:, :, 1], 10) > 150
    assert np.all(clean[37:256, 40:265, 0] >= clean[37:256, 40:265, 1])
    for start, dominant in ((308, 0), (373, 2)):
        strip = clean[start:start + 9, 42:670]
        saturation = strip[:, :, dominant] - strip.min(axis=2)
        assert np.min(saturation.max(axis=0)) > 100
        assert np.count_nonzero((saturation > 5) & (saturation < 95)) > 100
    assert np.all(clean[260:300] == 255)


def test_detect_and_straighten_bowed_rules(ruled_paper):
    """检出弯曲斜线和首末粗线，拉平后保持校徽圆度。"""
    result = build_electronic_scan(ruled_paper)
    detection = result.detection
    assert result.straightened and detection.lines_detected
    assert detection.line_count == 22
    assert detection.max_bow_px > 4.0
    assert detection.spacing_std_px > 1.0
    assert detection.first_line_is_bold and detection.last_line_is_bold
    assert detection.lines[0].x_left == pytest.approx(60, abs=1)
    assert detection.lines[0].x_right == pytest.approx(700, abs=1)
    assert detection.lines[0].y_fit.shape == (ruled_paper.width,)
    assert detection.lines[0].y_fit.dtype == np.float64
    assert detection.lines[5].rgb[0] - detection.lines[5].rgb[1] > 100
    assert result.post_detection is not None and result.post_detection.lines_detected
    assert result.post_detection.line_count == 22
    assert result.post_detection.max_bow_px < 1.0
    assert result.post_detection.spacing_std_px < 1.0
    source_width, source_height = _circle_size(np.asarray(ruled_paper))
    dest_width, dest_height = _circle_size(np.asarray(result.image))
    assert (dest_width / dest_height) / (source_width / source_height) == pytest.approx(1.0, abs=0.03)


@pytest.mark.parametrize("straighten", [True, False])
def test_redraw_clean_rules_and_keep_logo(ruled_paper, straighten):
    """重绘得到统一端点、连续墨色和纯白空隙，校徽像素保持完整。"""
    reference = build_electronic_scan(ruled_paper, straighten_lines=straighten)
    result = build_electronic_scan(ruled_paper, straighten_lines=straighten, redraw_lines=True)
    assert result.redrawn
    checked = result.post_detection
    assert checked is not None and checked.lines_detected and checked.line_count == 22
    assert checked.max_bow_px < 0.15
    assert checked.spacing_std_px < (0.4 if straighten else 2.2)
    assert checked.lines[0].thickness_px > checked.lines[10].thickness_px * 1.5
    assert checked.lines[-1].thickness_px > checked.lines[10].thickness_px * 1.5
    assert {line.x_left for line in checked.lines} == {result.detection.x_left}
    assert {line.x_right for line in checked.lines} == {result.detection.x_right}
    pixels = np.asarray(result.image)
    np.testing.assert_array_equal(pixels[:115], np.asarray(reference.image)[:115])
    allowed = np.zeros(pixels.shape[:2], dtype=bool)
    allowed[24:110, 334:413] = True
    for line in checked.lines:
        level = round(line.y_mean)
        radius = int(np.ceil(line.thickness_px / 2 + 1.0))
        allowed[level - radius:level + radius + 1, 60:701] = True
        assert np.all(np.any(pixels[level - radius:level + radius + 1, 60:701] != 255, axis=(0, 2)))
    assert np.all(pixels[~allowed] == 255)


@pytest.mark.parametrize("table", [False, True])
def test_letterhead_and_complex_table_skip_safe(ruled_paper, table):
    """无横线抬头纸和含密集内部分栏的表格只做漂白。"""
    image = Image.new("RGB", ruled_paper.size, (244, 233, 214))
    draw = ImageDraw.Draw(image)
    draw.ellipse((337, 29, 409, 101), fill=(185, 25, 40))
    draw.text((297, 115), "INKDRAFT COLLEGE", fill=(45, 45, 40))
    if table:
        for x in (65, 150, 235, 320, 405, 490, 575, 695):
            draw.line((x, 175, x, 870), fill=(70, 66, 61), width=3)
        for y in (175, 198, 265, 294, 382, 465, 515, 650, 665, 720, 870):
            draw.line((65, y, 695, y), fill=(70, 66, 61), width=3)
    result = build_electronic_scan(image, redraw_lines=True)
    assert not result.detection.lines_detected
    assert not result.straightened and not result.redrawn
    assert result.post_detection is None and result.recommended_layout == {}
    assert result.image.getpixel((0, 0)) == (255, 255, 255)
    np.testing.assert_array_equal(np.asarray(result.image), np.asarray(bleach_to_electronic_scan(image)))
    if table:
        assert "表格" in result.detection.reason
        assert result.image.getpixel((320, 500))[0] < 100


@pytest.mark.parametrize("mode, page_width, page_height", [
    ("match_source", 380, 565), ("a4_contain", 400, 565), ("a4_cover", 400, 565),
])
def test_layout_matches_paper_placement_and_writing_baseline(ruled_paper, mode, page_width, page_height):
    """根据页面放置换算行距和基线，并跳过首尾装饰线。"""
    result = build_electronic_scan(ruled_paper, page_width_pt=page_width, page_height_pt=page_height,
                                   size_mode=mode)
    detection = result.post_detection
    assert detection is not None and detection.lines_detected
    layout = compute_detected_layout(detection, result.image.size, page_width_pt=page_width,
                                     page_height_pt=page_height, size_mode=mode)
    assert layout == result.recommended_layout
    PaperRecommendedLayout.model_validate(layout)
    _, (cw, ch) = _fit_paper_image(result.image, (page_width, page_height), mode == "a4_cover")
    ox, oy = (page_width - cw) / 2.0, (page_height - ch) / 2.0
    sy = ch / result.image.height
    assert layout["snap_to_lines"] is True and layout["header_placement"] == "first_line"
    assert layout["baseline_offset_pt"] == 0.0
    assert layout["leading_pt"] == pytest.approx((detection.target_ys_px[2] - detection.target_ys_px[1]) * sy)
    first_baseline = oy + detection.target_ys_px[1] * sy
    assert layout["margin_top_pt"] + layout["text_size_pt"] * 0.85 == pytest.approx(first_baseline)
    assert layout["first_page_margin_top_pt"] == layout["margin_top_pt"]
    assert layout["margin_left_pt"] == pytest.approx(ox + detection.x_left * cw / result.image.width + 4.0)
    assert layout["margin_bottom_pt"] == pytest.approx(page_height - oy - detection.target_ys_px[-2] * sy - 2.0)


def test_disabled_geometric_operations_return_original_objects(ruled_paper):
    """关闭拉平重绘时直接交回传入图像和检测报告。"""
    detection = detect_ruled_lines(ruled_paper)
    image, checked = straighten_and_redraw_ruled_lines(ruled_paper, detection, straighten_lines=False)
    assert image is ruled_paper and checked is detection


def test_straighten_uses_integer_steps_across_missing_rules():
    """偶发连续缺行时，对应空隙仍占用正确数量的网格位置。"""
    pixels = np.full((720, 440, 3), 255, dtype=np.uint8)
    unit = np.linspace(0.0, 1.0, 360)
    for index in range(15):
        if index in (6, 7):
            continue
        level = 94 + index * 39.0 + np.sin(unit * np.pi) * 5.0
        _draw_rule(pixels[:, 40:400], level, 1.6, (194, 45, 61))
    result = build_electronic_scan(Image.fromarray(pixels))
    checked = result.post_detection
    assert checked is not None and checked.lines_detected and checked.line_count == 13
    gaps = np.diff(checked.target_ys_px)
    assert gaps[5] == pytest.approx(np.median(gaps) * 3.0)
    assert checked.spacing_std_px < 1.0


def test_redraw_preserves_text_next_to_line():
    """位于擦除半径内的邻近文字笔画保持原始像素。"""
    image = Image.new("RGB", (440, 410), "white")
    draw = ImageDraw.Draw(image)
    for y in (117, 157, 197, 237, 277, 317, 357):
        draw.line((35, y, 405, y), fill=(193, 36, 51), width=3)
    draw.line((120, 155, 132, 155), fill=(31, 31, 31))
    draw.line((120, 151, 120, 155), fill=(31, 31, 31))
    detection = detect_ruled_lines(image)
    result, checked = straighten_and_redraw_ruled_lines(image, detection, straighten_lines=False, redraw_lines=True)
    assert checked.lines_detected and checked.line_count == 7
    np.testing.assert_array_equal(np.asarray(result)[151:156, 120:133], np.asarray(image)[151:156, 120:133])


@pytest.mark.parametrize("strength", [True, np.bool_(False), -0.01, 1.01, np.nan, np.inf, "0.5"])
def test_bleach_rejects_invalid_strength(strength):
    """明确拒绝布尔值、非有限数、越界值和非数字输入。"""
    with pytest.raises(ValueError, match="漂白强度"):
        bleach_to_electronic_scan(Image.new("RGB", (20, 20), "white"), bleach_strength=strength)


def test_redraw_handles_zero_norm_alternating_color_line_without_warning():
    """多色交替像素导致中位线色为纯白时跳过零范数除零且不丢失图像内容。"""
    import warnings

    image = Image.new("RGB", (320, 320), "white")
    pixels = image.load()
    palette = ((160, 255, 255), (255, 160, 255), (255, 255, 160))
    for y in (80, 120, 160, 200, 240, 280):
        for x in range(30, 290):
            pixels[x, y] = palette[x % 3]
            pixels[x, y + 1] = palette[x % 3]
    detection = detect_ruled_lines(image)
    assert detection.lines_detected and detection.line_count == 6
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("error", RuntimeWarning)
        result, _ = straighten_and_redraw_ruled_lines(image, detection, straighten_lines=True, redraw_lines=True)
    assert not caught and result.size == image.size
