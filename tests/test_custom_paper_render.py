"""验收自由页幅排版、自定义底图、实拍光照和电子扫描纸墨效果。"""

import json
import shutil
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pymupdf
import pytest
import reportlab
from PIL import Image, ImageDraw, ImageFilter

from inkdraft_core import font_registry, freeform_renderer, packet_consumer, paper_library, paper_realism, rhythm_renderer
from inkdraft_core.schemas import FreeformLayoutOptions, RenderOptions


@pytest.fixture
def vera_dir(tmp_path):
    """仅用报告生成库自带的英文字体，并与用户字体目录隔离。"""
    directory = tmp_path / "fonts"
    directory.mkdir()
    shutil.copyfile(Path(reportlab.__file__).parent / "fonts/Vera.ttf", directory / "Vera.ttf")
    return directory


@pytest.fixture
def ink(vera_dir):
    """加载可复现的测试字形。"""
    return font_registry.load_studio_ink("Vera.ttf", None, vera_dir)


def _render(ink, markdown, **layout):
    """通过常规自由排版入口渲染，关闭位置漂移以便测量。"""
    return freeform_renderer.render_freeform_pdf(markdown, ink, RenderOptions(naturalness=0).model_dump(), layout)


def _pdf(width, height, count=1):
    """创建指定幅面和页数的空白矢量稿。"""
    with pymupdf.open() as doc:
        for _ in range(count):
            doc.new_page(width=width, height=height)
        return doc.tobytes()


def _png(image):
    """将底图编码为纸张库接收的原始文件字节。"""
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _profile(tmp_path, image, **options):
    """在本次测试的纸张库内登记图片。"""
    return paper_library.create_paper(name="作业纸", files=[("sheet.png", _png(image))], data_dir=tmp_path, **options)


@pytest.mark.parametrize("width,height", [(515.9, 728.5), (521.6, 737.0)])
def test_pdf_page_boxes_and_audit(ink, width, height):
    """核对每一页的物理页框及回传的实际边距。"""
    layout = dict(page_width_pt=width, page_height_pt=height, margin_x_pt=48, margin_right_pt=24,
                  first_page_margin_top_pt=130)
    pdf, result = _render(ink, "# Name\n" + "Step\n" * 36, **layout)
    assert result["audit"]["layout"].items() >= (layout | {"margin_left_pt": 48}).items()
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert len(doc) >= 2
        for page in doc:
            assert (page.rect.width, page.rect.height) == pytest.approx((width, height), abs=0.49)


@pytest.mark.parametrize("body", ["## One\nA\n## Two\n" + "Step\n" * 25,
                                  "## One\n| A | B |\n| --- | --- |\n" + "| 1 | 2 |\n" * 28])
def test_first_page_clearance_and_continuation(ink, body):
    """正文、身份栏与续表都遵循当前页的起点和底边。"""
    _, result = _render(ink, "# Name\n" + body, page_height_pt=344, first_page_margin_top_pt=130, margin_top_pt=22)
    items = result["audit"]["items"]
    assert result["audit"]["page_count"] >= 2
    assert min(item["rect"][1] for item in items if item["page"] == 1) >= 130
    for page in range(2, result["audit"]["page_count"] + 1):
        body_items = [i for i in items if i["page"] == page and i["kind"] != "header"]
        assert body_items[0]["rect"][1] == pytest.approx(56, abs=0.01)
        assert max(i["rect"][3] for i in body_items) <= 320.01
    if "|" in body:
        assert {i["page"] for i in items if i["kind"] == "table"} >= {1, 2}
    assert all(issue["status"] != "CLIPPED" for issue in result["preflight"]["issues"])


@pytest.mark.parametrize("block,kind", [(r"$$\begin{aligned}a &= b \\ c &= d \\ e &= f \\ g &= h\end{aligned}$$", "display"),
                                         ("| A | B |\n| --- | --- |\n" + "| 1 | 2 |\n" * 6, "table")])
def test_move_intact_to_taller_second_page(ink, block, kind):
    """首页已有前置题时，下一页能容下的公式或整表保持原尺寸。"""
    _, result = _render(ink, "# ID\n## One\nx\n## Two\n" + block, page_height_pt=360, first_page_margin_top_pt=236)
    items = [i for i in result["audit"]["items"] if i["kind"] == kind]
    assert len(items) == 1 and items[0]["page"] == 2
    assert items[0]["rect"][3] - items[0]["rect"][1] > 66
    assert not result["preflight"]["overflow_warnings"]


def test_asymmetric_width_and_overhang(ink):
    """安全区宽度控制换行，拖动后的预检阈值按左右边距独立计算。"""
    layout = dict(page_width_pt=220, margin_x_pt=48, margin_right_pt=24)
    text = "# ID\n" + "ab " * 30
    _, result = _render(ink, text, **layout)
    header, *lines = result["audit"]["items"]
    assert sum(header["rect"][::2]) / 2 == pytest.approx(122, abs=0.02)
    assert len(lines) > 1 and max(i["rect"][2] for i in lines) > 172
    assert all(45.5 <= i["rect"][0] < i["rect"][2] <= 198.5 for i in lines)
    for right, expected in [(205, False), (213, True)]:
        tweak = {lines[0]["id"]: {"dx_pt": right - lines[0]["rect"][2]}}
        pre = freeform_renderer.preflight_freeform(text, ink, RenderOptions(naturalness=0).model_dump(), layout, tweaks=tweak)
        assert any(i["status"] == "OVERFLOW" for i in pre["issues"]) == expected


def test_minimum_body_space(ink):
    """分别拒绝无可用宽度或高度的版式，无身份栏的页可使用完整净高。"""
    for layout, message in [({"page_width_pt": 180, "margin_x_pt": 65}, "宽度"),
                            ({"page_height_pt": 180, "first_page_margin_top_pt": 66}, "首页"),
                            ({"page_height_pt": 180, "margin_top_pt": 66, "first_page_margin_top_pt": 22}, "续页")]:
        with pytest.raises(ValueError, match=message):
            _render(ink, "# ID\nText", **layout)
    _, result = _render(ink, "Text", page_height_pt=180, margin_top_pt=96)
    assert result["preflight"]["ok"]
    assert result["audit"]["layout"]["first_page_margin_top_pt"] == 96


def test_pdf_stationery_pages_and_vector_detail(tmp_path):
    """逐像素比对原生 300 DPI 栅格，核对 PDF 成品和 ZIP 中首页、续页标识。"""
    with pymupdf.open() as source:
        for color in [(1, 0, 0), (0, 0, 1)]:
            page = source.new_page(width=144, height=216)
            page.draw_rect((12, 8, 40, 12), color=None, fill=color)
            page.draw_line((10, 38), (110, 50), color=color, width=0.24)
        asset = source.tobytes()
        reference = [p.get_pixmap(dpi=300).samples for p in source]
    profile = paper_library.create_paper(name="红头", files=[("paper.pdf", asset)], add_paper_texture=False, data_dir=tmp_path)
    assert profile.page_mode == "first_and_continuation"
    pdf = _pdf(144, 216, 3)
    options = dict(paper="custom", custom_paper_id=profile.paper_id, dpi=300, data_dir=tmp_path)
    with zipfile.ZipFile(BytesIO(paper_realism.export_realism_png_zip(pdf, **options))) as archive:
        for i, name in enumerate(archive.namelist()):
            assert Image.open(BytesIO(archive.read(name))).tobytes() == reference[min(i, 1)]
        assert len(archive.namelist()) == 3
    with pymupdf.open(stream=paper_realism.render_realism_pdf(pdf, **options), filetype="pdf") as doc:
        assert len(doc) == 3
        for i, page in enumerate(doc):
            assert page.rect == pymupdf.Rect(0, 0, 144, 216)
            assert pymupdf.Pixmap(doc, page.get_images()[0][0]).samples == reference[min(i, 1)]


@pytest.mark.parametrize("mode,side", [("a4_contain", 10), ("match_source", 10), ("a4_cover", 20)])
def test_image_aspect_and_transparency(tmp_path, mode, side):
    """透明像素露出暖白底，正方形的边长随适配模式等比变化。"""
    image = Image.new("RGBA", (200, 100))
    ImageDraw.Draw(image).rectangle((90, 40, 109, 59), fill=(255, 0, 0, 255))
    profile = _profile(tmp_path, image, size_mode=mode)
    rgb = paper_realism.render_realism_page_rgb(_pdf(100, 100), 1, paper="custom", dpi=72,
                                               custom_paper=profile.model_dump(), data_dir=tmp_path)
    assert tuple(rgb[0, 0]) == tuple(rgb[50, 10]) == (252, 251, 248)
    ys, xs = np.where(rgb[:, :, 1] < 120)
    assert (np.ptp(xs) + 1, np.ptp(ys) + 1) == (side, side)
    assert xs.min() + xs.max() == ys.min() + ys.max() == 99


@pytest.mark.parametrize("mode,side", [("a4_contain", 10), ("match_source", 10), ("a4_cover", 20)])
def test_pdf_aspect_and_raster_budget(tmp_path, monkeypatch, mode, side):
    """宽幅 PDF 保留正方形比例，铺满时触发像素限额仍能裁到目标画布。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.draw_rect((90, 40, 110, 60), color=None, fill=(1, 0, 0))
        profile = paper_library.create_paper(name="宽幅纸", files=[("wide.pdf", doc.tobytes())],
                                            size_mode=mode, add_paper_texture=False, data_dir=tmp_path)
    monkeypatch.setattr(paper_realism, "_MAX_PAPER_SOURCE_PIXELS", 12_000)
    rgb = paper_realism.render_realism_page_rgb(_pdf(100, 100), 1, paper="custom", custom_paper=profile,
                                               dpi=72, data_dir=tmp_path)
    ys, xs = np.where(rgb[:, :, 1] < 120)
    assert (np.ptp(xs) + 1, np.ptp(ys) + 1) == pytest.approx((side, side), abs=1)
    assert tuple(rgb[0, 0]) == ((255, 255, 255) if mode == "a4_cover" else (252, 251, 248))


@pytest.mark.parametrize("order", ["sequential", "random_no_repeat"])
def test_pool_order_and_texture(tmp_path, order):
    """轮换池同种子可复现且相邻不重复，纤维开关只引入低幅纹理。"""
    colors = [(200, 75, 60), (35, 165, 120), (185, 195, 225)]
    files = [(f"sheet{i}.png", _png(Image.new("RGB", (24, 24), c))) for i, c in enumerate(colors)]
    profile = paper_library.create_paper(name="轮换纸", files=files, pool_order=order, data_dir=tmp_path)
    pdf = _pdf(48, 48, 8)

    def pages(paper):
        """用真实页码生成一组预览。"""
        return [paper_realism.render_realism_page_rgb(pdf, i, paper="custom", custom_paper=paper,
                                                      dpi=72, seed=42, data_dir=tmp_path) for i in range(1, 9)]

    plain = pages(profile)
    selected = [tuple(page[0, 0]) for page in plain]
    assert all(a != b for a, b in zip(selected, selected[1:]))
    if order == "sequential":
        assert selected == (colors * 3)[:8]
    np.testing.assert_array_equal(plain, pages(profile))
    textured = pages(profile.model_copy(update={"add_paper_texture": True}))
    diff = np.abs(np.asarray(textured, dtype=int) - plain)
    assert 0.1 < diff.mean() < 3 and diff.max() < 10


@pytest.mark.parametrize("white", [False, True])
def test_ink_under_diagonal_shadow(tmp_path, ink, white):
    """同色笔画在实拍阴影中随色温变暗，均匀白底上开关结果一致。"""
    y, x = np.indices((240, 240))
    shade = np.clip((x + y - 150) / 160, 0, 1)[:, :, None]
    photo = (245 - shade * np.array([105, 115, 125])).astype(np.uint8)
    profile = _profile(tmp_path, Image.fromarray(np.full_like(photo, 255) if white else photo))
    pdf, _ = freeform_renderer.render_freeform_pdf(
        "Ink\nInk", ink, RenderOptions(ink_color="ink-navy", naturalness=0).model_dump(),
        dict(page_width_pt=240, page_height_pt=240, text_size_pt=24),
        tweaks={"p0-b1-r0": {"dx_pt": 105, "dy_pt": 130}},
    )
    opts = dict(paper="custom", dpi=72, data_dir=tmp_path)
    on = paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=profile, **opts)
    off = paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=profile.model_copy(update={"match_lighting_field": False}), **opts)
    if white:
        assert np.abs(on.astype(int) - off).mean() < 0.5
        return
    vector = paper_realism.render_realism_page_rgb(pdf, 1, dpi=72)
    core = vector[:, :, 0] < 30
    bright, dark = core & (y < 50), core & (y > 155)
    assert bright.sum() > 70 and dark.sum() > 70
    assert on[dark].mean() + 6 < min(on[bright].mean(), off[dark].mean())
    assert on[dark].min() > 0
    assert on[dark, 2].mean() + 20 < off[dark, 2].mean()


def test_electronic_scan_keeps_white_space_and_sharp_ink(tmp_path, ink):
    """扫描纸叠加手写后保留纯白空白区与细笔锋，并可选用成像效果。"""
    with Image.new("RGB", (330, 210), (244, 233, 217)) as image:
        profile = _profile(tmp_path, image, size_mode="a4_contain")
    quad = [(0.06, 0.06), (0.94, 0.06), (0.94, 0.94), (0.06, 0.94)]
    scanned = paper_library.rectify_paper_slot(profile.paper_id, quad, mode="electronic_scan", data_dir=tmp_path)
    pdf, _ = _render(ink, "InkDraft", page_width_pt=230, page_height_pt=230, text_size_pt=26)
    opts = dict(paper="custom", dpi=150, data_dir=tmp_path)
    vector = paper_realism.render_realism_page_rgb(pdf, 1, dpi=150)
    rendered = paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=scanned, **opts)

    ink_pixels = vector.min(axis=2) < 255
    with Image.fromarray(ink_pixels.astype(np.uint8) * 255) as mask:
        near_ink = np.asarray(mask.filter(ImageFilter.MaxFilter(7))) != 0
    assert np.all(rendered[~near_ink] == 255)
    core = vector.min(axis=2) <= 45
    assert core.sum() > 100 and np.percentile(rendered[core], 90) < 75
    assert np.count_nonzero(rendered.min(axis=2) < 128) == pytest.approx(
        np.count_nonzero(vector.min(axis=2) < 128), rel=0.14,
    )
    unlit = scanned.model_copy(update={"match_lighting_field": False})
    np.testing.assert_array_equal(paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=unlit, **opts), rendered)
    for imaging in ("clean-scan", "desk-photo"):
        image = paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=scanned, imaging=imaging, **opts)
        assert np.any(image[~near_ink] != 255)
    textured = scanned.model_copy(update={"add_paper_texture": True})
    image = paper_realism.render_realism_page_rgb(pdf, 1, custom_paper=textured, **opts)
    assert np.any(image[~near_ink] != 255)


def test_electronic_scan_uses_white_transparency_matte_and_ignores_sensor_grain(tmp_path):
    """透明垫底和留边均为白色，扫描纸跳过实拍传感器估计。"""
    with Image.new("RGBA", (220, 160), (72, 50, 30, 0)) as image:
        profile = _profile(tmp_path, image, geometry_mode="electronic_scan", size_mode="a4_contain")
    background = paper_realism.generate_custom_paper_background(120, 160, profile, data_dir=tmp_path)
    assert np.all(background == 255)
    noisy = np.random.default_rng(52).normal(241, 4, background.shape).astype(np.float32)
    assert paper_realism._analyze_custom_paper(noisy)["noise_sigma"] > 2.0
    scan = paper_realism._analyze_custom_paper(noisy, electronic_scan=True)
    assert scan["noise_sigma"] == scan["blur_radius"] == 0.0


@pytest.mark.parametrize("match_lighting", [False, True])
def test_black_ink_preserves_red_rule(match_lighting):
    """黑墨覆盖红线时保留局部纸张反射色和笔画对比。"""
    paper = np.full((100, 120, 3), 246, dtype=np.float32)
    paper[47:53] = (215, 58, 72)
    vector = np.full(paper.shape, 255, dtype=np.uint8)
    vector[20:80, 43:77] = (28, 25, 25)
    analysis = paper_realism._analyze_custom_paper(paper)
    merged = paper_realism._apply_ink_to_paper(paper.copy(), vector, dpi=72, seed=27, page_index=1,
                                              custom_analysis=analysis, match_lighting=match_lighting)
    red_ink = merged[49:51, 50:70].mean(axis=(0, 1))
    pale_ink = merged[30:40, 50:70].mean(axis=(0, 1))
    assert red_ink[0] - red_ink[1] > 15
    assert red_ink[0] > 16 and pale_ink[0] - red_ink[0] > 2
    assert pale_ink[1] - red_ink[1] > 15
    np.testing.assert_array_equal(merged[:, :30], paper[:, :30])


def test_custom_paper_analysis_and_sensor_grain():
    """纸面柔焦和传感器颗粒可复现，并局限在墨迹覆盖处。"""
    clean = Image.new("RGB", (240, 220), (230, 226, 218))
    draw = ImageDraw.Draw(clean)
    for y in range(20, 210, 24):
        draw.rectangle((15, y, 220, y + 4), fill=(130, 40, 55))
    sharp = np.asarray(clean, dtype=np.float32)
    blurred = np.asarray(clean.filter(ImageFilter.GaussianBlur(1.25)), dtype=np.float32)
    noise = np.random.default_rng(4).normal(0, 4, blurred.shape)
    photo = np.round(np.clip(blurred + noise, 0, 255)).astype(np.float32)
    analysis = paper_realism._analyze_custom_paper(photo)
    assert 3.1 <= analysis["noise_sigma"] <= 5.0
    assert 0.2 <= analysis["blur_radius"] <= 0.7
    assert analysis["white_field"].shape == photo.shape
    assert np.all(analysis["white_field"][46, 110] > 210)
    white = np.full(photo.shape, 255, dtype=np.float32)
    gradient = np.broadcast_to(np.linspace(140, 245, photo.shape[1]).astype(np.uint8)[None, :, None], photo.shape)
    for synthetic in (white, gradient, sharp):
        optics = paper_realism._analyze_custom_paper(synthetic)
        assert optics["noise_sigma"] == optics["blur_radius"] == 0.0

    vector = np.full(photo.shape, 255, dtype=np.uint8)
    vector[50:170, 100:140] = 42

    def merge(seed, page_index, optics):
        """在相同照片上合成墨迹以比较颗粒的随机性和作用区域。"""
        return paper_realism._apply_ink_to_paper(photo.copy(), vector, dpi=72, seed=seed, page_index=page_index,
                                                 custom_analysis=optics, match_lighting=True)

    baseline = merge(38, 1, analysis)
    np.testing.assert_array_equal(baseline, merge(38, 1, analysis))
    for changed in (merge(39, 1, analysis), merge(38, 2, analysis)):
        assert np.std((baseline - changed)[70:150, 110:130]) > 3
        np.testing.assert_array_equal(changed[:, :85], photo[:, :85])
    no_blur = merge(38, 1, analysis | {"blur_radius": 0.0})
    assert baseline[70:150, 99].mean() < no_blur[70:150, 99].mean() - 8


@pytest.mark.parametrize("mode,placement", [
    ("a4_contain", (0, 25, 100, 50)), ("a4_cover", (-50, 0, 200, 100)),
])
def test_scene_warp_profile_placement_and_optical_blend(tmp_path, mode, placement):
    """鸭子类型配置通过正常渲染入口对准留白或裁满的照片。"""
    width, height = 200, 100
    corners = ((0.12, 0.22), (0.86, 0.36), (0.76, 0.88), (0.22, 0.80))
    midpoints = ((0.49, 0.18), (0.84, 0.62), (0.49, 0.87), (0.15, 0.51))
    # 中心点等于四条曲线中点的半和减去四角的四分之一和。
    center = 0.5 * np.sum(midpoints, axis=0) - 0.25 * np.sum(corners, axis=0)
    image = Image.new("RGB", (width, height), (78, 64, 49))
    draw = ImageDraw.Draw(image)
    draw.polygon([tuple(point) for point in np.asarray(corners) * (width, height)], fill=(238, 231, 223))
    rule_y = round(center[1] * height)
    draw.rectangle((int(width * 0.30), rule_y - 3, int(width * 0.70), rule_y + 3), fill=(218, 64, 74))
    base = _profile(tmp_path, image, size_mode=mode)
    asset = SimpleNamespace(**base.first_asset.model_dump(),
                            geometry=SimpleNamespace(quad=corners, curve_midpoints=midpoints))
    scene = SimpleNamespace(**(base.model_dump() | {"first_asset": asset}), geometry_mode="scene_warp")
    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.draw_rect((43, 43, 57, 57), color=None, fill=(0.14, 0.12, 0.12))
        pdf = doc.tobytes()

    bg, actual = paper_realism._generate_custom_paper_with_placement(100, 100, scene, dpi=72, data_dir=tmp_path)
    assert actual == placement
    opts = dict(paper="custom", custom_paper=scene, dpi=72, data_dir=tmp_path)
    merged = paper_realism.render_realism_page_rgb(pdf, 1, **opts)
    ox, oy, cw, ch = placement
    x, y = np.floor(center * (cw, ch) + (ox, oy)).astype(int)
    assert bg[y, x, 0] - bg[y, x, 1] > 100
    assert 20 < int(merged[y, x, 0]) < 85 and int(merged[y, x, 0]) - int(merged[y, x, 1]) > 12
    actual_y, actual_x = np.where(bg[:, :, 0] - merged[:, :, 0] > 130)
    assert len(actual_x) > 25
    assert (actual_x.mean(), actual_y.mean()) == pytest.approx((x, y), abs=1.2)
    np.testing.assert_array_equal(merged[:12], bg[:12].astype(np.uint8))


def test_preview_line_contrast_and_dimensions(tmp_path):
    """高分辨率单像素细横线在缩略预览中仍可分辨，两层尺寸完全对齐。"""
    paper = np.full((1000, 1500, 3), 255, dtype=np.uint8)
    paper[24::24] = 32
    profile = _profile(tmp_path, Image.fromarray(paper))
    pdf = _pdf(360, 240)
    png = paper_realism.render_realism_page_png(pdf, 1, paper="custom", dpi=300, custom_paper=profile,
                                               max_width=640, data_dir=tmp_path)
    reference = paper_realism.downsample_png_max_width(rhythm_renderer.render_pdf_page_png(pdf, 1, dpi=300), 640)
    image = Image.open(BytesIO(png))
    assert image.size == Image.open(BytesIO(reference)).size == (640, 427)
    levels = np.asarray(image)[:, 320, 0]
    assert 35 <= np.count_nonzero(levels < 205) <= 50 and levels.max() == 255


@pytest.mark.parametrize("entry,args", [(paper_realism.render_realism_pdf, ()), (paper_realism.export_realism_png_zip, ()),
                                        (paper_realism.render_realism_page_png, (1,)), (paper_realism.render_realism_page_rgb, (1,))])
def test_unknown_paper_errors(tmp_path, entry, args):
    """四个公开入口在底图缺失时都给出可读错误。"""
    for paper, paper_id, message in [("custom", None, "custom_paper_id"), ("custom", "absent", "找不到"), ("other", None, "未知纸型")]:
        with pytest.raises(ValueError, match=message):
            entry(_pdf(72, 72), *args, paper=paper, custom_paper_id=paper_id, data_dir=tmp_path)


@pytest.mark.parametrize("packet", [False, True])
def test_consumer_reads_isolated_paper_library(tmp_path, vera_dir, packet):
    """直接输入及已确认作业包均能通过编号读取指定目录的纸张。"""
    color = (140, 180, 209)
    profile = _profile(tmp_path, Image.new("RGB", (32, 32), color), size_mode="a4_cover")
    options = dict(fonts_dir=vera_dir, body_font="Vera.ttf", paper="custom", custom_paper_id=profile.paper_id,
                   data_dir=tmp_path, layout=FreeformLayoutOptions(page_width_pt=240, page_height_pt=320))
    out = tmp_path / "output.pdf"
    if packet:
        src = Path(__file__).resolve().parents[1] / "contracts/fixtures/valid/assignment_solved.json"
        fixture = json.loads(src.read_text(encoding="utf-8"))
        fixture["render_hint"].update(mode="freeform", template_asset=None)
        fixture["solution_markdown"] = "## 1\nAnswer"
        (tmp_path / "packet.json").write_text(json.dumps(fixture), encoding="utf-8")
        packet_consumer.render_assignment_packet(tmp_path, out, **options)
    else:
        src = tmp_path / "work.md"
        src.write_text("# ID\n## Question\nAnswer", encoding="utf-8")
        packet_consumer.render_direct_input(src, out, **options)
    with pymupdf.open(out) as doc:
        assert doc[0].rect == pymupdf.Rect(0, 0, 240, 320)
        assert doc[0].get_pixmap().pixel(2, 2) == color


def test_lined_paper_snap_syncs_builtin_rules_across_pages(ink):
    """启用横线基线网格吸附时，内置横线纸首续页横线严格贴合各页基线。"""
    layout = {
        "snap_to_lines": True,
        "header_placement": "first_line",
        "first_page_margin_top_pt": 42.0,
        "margin_top_pt": 24.0,
        "leading_pt": 24.0,
        "text_size_pt": 15.0,
        "baseline_offset_pt": 2.0,
        "page_height_pt": 220.0,
    }
    markdown = "# ID\n## One\n" + "\n".join(f"Line {i}" for i in range(12))
    pdf, result = _render(ink, markdown, **layout)
    eff_layout = result["audit"]["layout"]
    header = result["audit"]["header"]
    assert result["audit"]["page_count"] >= 2
    snap1 = paper_realism.compute_snap_first_line_pt(eff_layout, header, 1)
    snap2 = paper_realism.compute_snap_first_line_pt(eff_layout, header, 2)
    assert snap1 != snap2
    realism_pdf = paper_realism.render_realism_pdf(
        pdf,
        paper="lined-paper",
        dpi=144,
        leading_pt=eff_layout["leading_pt"],
        top_margin_pt=eff_layout["margin_top_pt"],
        first_page_margin_top_pt=eff_layout["first_page_margin_top_pt"],
        snap_first_line_pt=snap2,
        first_page_snap_first_line_pt=snap1,
        header_height_pt=0.0,
        left_margin_pt=eff_layout["margin_x_pt"],
    )
    with pymupdf.open(stream=realism_pdf, filetype="pdf") as doc:
        assert len(doc) >= 2
    for page_idx, expected_pt in ((1, snap1), (2, snap2)):
        rgb = paper_realism.render_realism_page_rgb(
            pdf,
            page_idx,
            paper="lined-paper",
            dpi=144,
            leading_pt=eff_layout["leading_pt"],
            top_margin_pt=eff_layout["margin_top_pt"],
            first_page_margin_top_pt=eff_layout["first_page_margin_top_pt"],
            snap_first_line_pt=snap2,
            first_page_snap_first_line_pt=snap1,
            header_height_pt=0.0,
            left_margin_pt=eff_layout["margin_x_pt"],
        )
        strip = rgb[:, int(rgb.shape[1] * 0.8), :]
        blueness = strip[:, 2].astype(np.float32) - strip[:, 0].astype(np.float32)
        expected_px = round(expected_pt * 144.0 / 72.0)
        assert np.max(blueness[expected_px - 2 : expected_px + 3]) > 8.0
