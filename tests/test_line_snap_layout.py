"""通过实际 PDF 绘制验证横线网格、公式避让和续页。"""

from pathlib import Path

import numpy as np
import pymupdf
import pytest
import reportlab
from pydantic import ValidationError

from inkdraft_core import font_registry, freeform_renderer as ff
from inkdraft_core.schemas import FreeformLayoutOptions, RenderOptions


@pytest.fixture(scope="module")
def ink():
    """加载可独立复现的英文字体和数学字形。"""
    fonts = Path(reportlab.__file__).parent / "fonts"
    return font_registry.load_studio_ink("Vera.ttf", None, fonts)


@pytest.fixture
def render(monkeypatch, ink):
    """采集真正送入 PDF 绘制的字盒和坐标，并核对预检结果。"""
    draws = []
    draw_box = ff.draw_box

    def capture(canvas, box, x, y, height, color, weight):
        """记录墨迹盒的实际位置并正常绘制。"""
        draws.append((box, x, y, weight))
        draw_box(canvas, box, x, y, height, color, weight)

    def run(markdown, *, tweaks=None, source_ink=ink, **layout):
        """经常规入口渲染并用审计编号索引实际绘制结果。"""
        draws.clear()
        options = RenderOptions(seed=18).model_dump()
        layout = {"snap_to_lines": True, **layout}
        pdf, result = ff.render_freeform_pdf(markdown, source_ink, options, layout, tweaks=tweaks)
        assert ff.preflight_freeform(markdown, source_ink, options, layout, tweaks=tweaks) == result["preflight"]
        assert result["preflight"]["ok"], result["preflight"]["issues"]
        audit = result["audit"]
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            assert len(doc) == audit["page_count"]
        return audit, dict(zip((item["id"] for item in audit["items"]), draws, strict=True)), result["preflight"]

    monkeypatch.setattr(ff, "draw_box", capture)
    return run


def _baseline(draw):
    """将字盒基线换算成纸面坐标。"""
    box, _, y, _ = draw
    return y + box.baseline


@pytest.mark.parametrize(("field", "value"), [
    ("snap_to_lines", 1), ("snap_to_lines", "true"), ("baseline_offset_pt", True),
    ("baseline_offset_pt", "0"), ("baseline_offset_pt", float("nan")),
    ("baseline_offset_pt", float("inf")), ("baseline_offset_pt", -12.01),
    ("header_placement", None), ("header_placement", "below"),
])
def test_grid_options_reject_invalid_values(field, value):
    """验证模型和直接渲染入口均校验新字段。"""
    with pytest.raises(ValidationError, match=field):
        FreeformLayoutOptions(**{field: value})
    with pytest.raises(ValueError, match=field):
        ff._normalize_layout({field: value})


def test_two_page_mixed_layout(render):
    """核对混排双页中每一正文行及题头的网格编号和绝对基线。"""
    fonts = Path(__file__).resolve().parents[1] / "fonts"
    names = "MaokenYingBiKaiShuJ_0.20.ttf", "ChenYuluoyan-2.0-Thin.ttf"
    if not all((fonts / name).is_file() for name in names):
        pytest.skip("此用例需要仓库随附的中文和数学书写字体")
    source = r"""# 测试生  20260001
## 1. 样本均值
第一行正文，讨论测量结果。
$$\frac{\frac{x}{2}}{\frac{3}{4}}$$
公式后的第一行。
行内分数 $\frac{2\theta}{\sqrt{n}}$ 以及后续正文。
| 组次 | 测量值 |
| --- | ---: |
| 1 | 2 |
| 2 | 4 |
表格之后的正文。
## 2. 测量结果
第二题第一行。
第二题第二行。
第二题第三行。
第二题第四行。
"""
    audit, draws, _ = render(source, source_ink=font_registry.load_studio_ink(*names, fonts),
                             page_height_pt=400, margin_top_pt=25, first_page_margin_top_pt=36)
    assert audit["page_count"] == 2
    assert {i["kind"] for i in audit["items"]} >= {"display", "table", "heading", "final"}
    first_page_rows = [i for i in audit["items"] if i["page"] == 1 and i["kind"] in ("heading", "final")]
    second_page_rows = [i for i in audit["items"] if i["page"] == 2 and i["kind"] in ("heading", "final")]
    for rows, top, indices in ((first_page_rows, 36 + 34, [0, 1, 5, 6, 11]),
                               (second_page_rows, 25 + 34, [0, 1, 2, 3, 4])):
        for item, index in zip(rows, indices, strict=True):
            assert _baseline(draws[item["id"]]) == pytest.approx(top + 15 * 0.85 + index * 24.5, abs=0.04)


def test_display_formula_avoids_rules_and_reserves_whole_rows(render):
    """从真实分数线轮廓核对红线避让，并测量块后的网格基线。"""
    source = r"""Start
$$\frac{\frac{x}{2}}{\frac{3}{4}}$$
Finish"""
    audit, draws, _ = render(source)
    first, display, following = audit["items"]
    box, _, y, weight = draws[display["id"]]
    top, bottom = display["rect"][1::2]
    span = max(1, int(np.ceil((bottom - top + 5.95) / 24.5)))
    previous = _baseline(draws[first["id"]])
    assert span >= 2
    assert _baseline(draws[following["id"]]) - previous == pytest.approx((1 + span) * 24.5, abs=0.04)
    rules = [previous + i * 24.5 for i in range(1, span + 1)]
    bars = [(contour, shape.stroke * weight / 2) for shape in box.shapes if shape.stroke
            for contour in shape.contours if np.ptp(contour[:, 0]) > 5 and np.ptp(contour[:, 1]) < 2]
    assert len(bars) >= 3
    main_bar, radius = max(bars, key=lambda pair: np.ptp(pair[0][:, 0]))
    lo, hi = main_bar[:, 1].min() + y - radius, main_bar[:, 1].max() + y + radius
    assert all(not lo - 0.45 <= rule <= hi + 0.45 for rule in rules)


@pytest.mark.parametrize(("leading", "span"), [(28.0, 1), (21.0, 2)])
def test_inline_formula_uses_line_safety_zone(render, leading, span):
    """高分数先轻缩公式自身，必要时占两格并避开前后正文墨迹。"""
    source = "Start here\n" + r"$\frac{2x}{\sqrt{n}}$" + "\nFinish here"
    audit, draws, _ = render(source, leading_pt=leading)
    _, unsnapped, _ = render(source, leading_pt=leading, snap_to_lines=False)
    first, formula, last = audit["items"]
    assert formula["rect"][1] - first["rect"][3] >= 1.75
    assert last["rect"][1] - formula["rect"][3] >= 1.75
    assert _baseline(draws[formula["id"]]) - _baseline(draws[first["id"]]) == pytest.approx(leading, abs=0.04)
    assert _baseline(draws[last["id"]]) - _baseline(draws[formula["id"]]) == pytest.approx(span * leading, abs=0.04)
    scale = draws[formula["id"]][0].width / unsnapped[formula["id"]][0].width
    assert 0.78 <= scale < 1.0
    assert draws[last["id"]][0].width == unsnapped[last["id"]][0].width


@pytest.mark.parametrize("placement", ["above", "first_line", "hide"])
def test_header_placement_and_page_reanchoring(render, placement):
    """核对身份栏三模式、首续页各自边距以及基线偏移的方向。"""
    source = "# Test ID\n## A\n" + "Line\n" * 14
    layout = dict(header_placement=placement, page_height_pt=236, first_page_margin_top_pt=36, margin_top_pt=22)
    for offset in (-3, 0, 3):
        audit, draws, _ = render(source, baseline_offset_pt=offset, **layout)
        assert audit["page_count"] >= 2
        header_ids = [i["id"] for i in audit["items"] if i["kind"] == "header"]
        if placement == "first_line":
            assert header_ids == ["header-p1"]
            assert _baseline(draws["header-p1"]) == pytest.approx(36 + 12.75 - offset, abs=0.04)
        elif placement == "hide":
            assert not header_ids
        else:
            assert header_ids == [f"header-p{p}" for p in range(1, audit["page_count"] + 1)]
        for page in range(1, audit["page_count"] + 1):
            first = next(i for i in audit["items"] if i["page"] == page and i["kind"] != "header")
            header_space = 34 if placement == "above" else (24.5 if placement == "first_line" and page == 1 else 0)
            top = (36 if page == 1 else 22) + header_space
            assert _baseline(draws[first["id"]]) == pytest.approx(top + 12.75 - offset, abs=0.04)


def test_header_height_validation():
    """按身份栏在首续页的实际占位验证最少 60 点正文空间。"""
    layout = dict(page_height_pt=180, first_page_margin_top_pt=66, margin_top_pt=90)
    with pytest.raises(ValueError, match="首页"):
        ff._normalize_layout(layout)
    ff._normalize_layout(dict(layout, header_placement="first_line"))
    ff._normalize_layout(dict(layout, header_placement="hide"))
    ff._normalize_layout(layout, has_header=False)


def test_problem_and_paragraph_gaps_use_whole_rows(render):
    """同页题距和段距取整，跨页题目整块从第零格起排。"""
    source = "## A\nFirst\nSecond\n## B\nThird\nFourth"
    layout = dict(paragraph_gap_pt=16, problem_gap_pt=15, leading_pt=24.5)
    _, draws, _ = render(source, **layout)
    baselines = [_baseline(draw) for draw in draws.values()]
    assert np.diff(baselines) == pytest.approx([49] * 5, abs=0.04)

    audit, draws, preflight = render(source, page_height_pt=240, **layout)
    assert [p["problems"] for p in audit["pages"]] == [["A"], ["B"]]
    assert [p["line_count"] for p in audit["pages"]] == [3, 3]
    assert _baseline(draws["p1-b0-r0"]) == pytest.approx(22 + 12.75, abs=0.04)
    assert not preflight["overflow_warnings"]


def test_continued_table_repeats_header_and_respects_tweaks(render):
    """跨页切片重复表头，缩放旋转和流式微调均参与实际排版。"""
    source = ("# ID\n## Data\n| Header | Value |\n| --- | --- |\n"
              + "\n".join(f"| {i} | {i * 2} |" for i in range(20)) + "\nFinish")
    layout = dict(page_height_pt=232, header_placement="first_line")
    audit, draws, preflight = render(source, tweaks={
        "header-p1": {"dx_pt": 2, "dy_pt": 1},
        "p0-b1-r0": {"dx_pt": 3, "dy_pt": 1, "gap_before_pt": 4, "scale": 0.92, "rotate_deg": 0.6},
    }, **layout)
    tables = [item for item in audit["items"] if item["kind"] == "table"]
    assert [item["page"] for item in tables] == list(range(1, audit["page_count"] + 1))
    assert len(tables) >= 2
    for item in tables:
        assert item["tweaked"]
        assert item["rect"][3] <= 232 - 24 + 0.01
        box = draws[item["id"]][0]
        assert "HeaderValue" in "".join(r["char"] for r in box.records)
    assert any("重复表头" in issue["message"] for issue in preflight["overflow_warnings"])
    assert all(issue["status"] == "PAGE_CONTINUATION" for issue in preflight["overflow_warnings"])


def test_text_tweaks_keep_explicit_flow_shift_on_current_page(render):
    """局部纵移仅影响目标行，段前间距顺移本页后续基线。"""
    source = "First line\nMiddle line\nFinal line"
    _, normal, _ = render(source)
    audit, moved, _ = render(source, tweaks={
        "p0-b1-r0": {"dx_pt": 5, "dy_pt": -2, "gap_before_pt": 4, "scale": 0.9, "rotate_deg": 0.5},
    })
    assert [i["tweaked"] for i in audit["items"]] == [False, True, False]
    middle = "p0-b1-r0"
    assert moved[middle][1] - normal[middle][1] == pytest.approx(5)
    assert moved[middle][0].width / normal[middle][0].width == pytest.approx(0.9)
    assert _baseline(moved[middle]) - _baseline(normal[middle]) == pytest.approx(2)
    assert _baseline(moved["p0-b2-r0"]) - _baseline(normal["p0-b2-r0"]) == pytest.approx(4)


def test_disabled_mode_preserves_pdf_bytes(ink):
    """新字段使用默认设置时，与旧调用生成字节相同的矢量 PDF。"""
    options = RenderOptions(seed=18).model_dump()
    markdown = "# ID\n## Question\n" + r"Inline $\frac{x}{2}$" + "\n" + "Step\n" * 32
    legacy_pdf, legacy_result = ff.render_freeform_pdf(markdown, ink, options)
    pdf, result = ff.render_freeform_pdf(markdown, ink, options, {
        "snap_to_lines": False, "header_placement": "above", "baseline_offset_pt": 0.0,
    })
    assert pdf == legacy_pdf
    assert result == legacy_result


def test_continued_table_respects_slice_specific_tweak(render) -> None:
    """跨页续表的切片独立微调仅作用于目标切片且不影响首页切片。"""
    source = ("# ID\n## Data\n| Header | Value |\n| --- | --- |\n"
              + "\n".join(f"| {i} | {i * 2} |" for i in range(20)))
    base_audit, base_draws, _ = render(source, page_height_pt=232, header_placement="first_line")
    base_slices = [item for item in base_audit["items"] if item["kind"] == "table"]
    assert len(base_slices) >= 2
    p1_id, p2_id = base_slices[0]["id"], base_slices[1]["id"]
    assert p2_id.endswith("-p2")

    tweaked_audit, tweaked_draws, _ = render(
        source,
        page_height_pt=232,
        header_placement="first_line",
        tweaks={p2_id: {"dx_pt": 9.0, "dy_pt": -3.0, "gap_before_pt": 4.0, "scale": 0.9}},
    )
    tweaked_slices = {item["id"]: item for item in tweaked_audit["items"] if item["kind"] == "table"}
    assert not tweaked_slices[p1_id]["tweaked"]
    assert tweaked_slices[p2_id]["tweaked"]
    assert tweaked_draws[p1_id][1] == pytest.approx(base_draws[p1_id][1], abs=1e-4)
    assert tweaked_draws[p2_id][1] - base_draws[p2_id][1] == pytest.approx(9.0, abs=1e-4)
    assert tweaked_draws[p2_id][0].width < base_draws[p2_id][0].width
