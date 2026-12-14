"""手绘风格坐标曲线图与实验数据记录表引擎及自由排版集成测试。"""

from __future__ import annotations

import base64
import io
import json
import shutil
from pathlib import Path

import numpy as np
import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient
from PIL import Image

from inkdraft_core import font_registry, freeform_renderer, hand_chart, paper_realism
from inkdraft_core.schemas import FreeformLayoutOptions, RenderOptions
from studio_app.backend.app import create_app


def _make_vera_ink(tmp_path: Path):
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    shutil.copy2(vera, fonts_dir / "Vera.ttf")
    return font_registry.load_studio_ink("Vera.ttf", None, fonts_dir), fonts_dir


def test_parse_and_render_linear_fit_chart_from_csv() -> None:
    """验证键值 + CSV 简写解析、线性拟合 R² 计算与 300 DPI 透明 PNG 渲染。"""
    source = """
title: Pendulum T^2 vs L
x_label: L / m
y_label: T^2 / s^2
fit: linear
grid: millimeter
seed: 42
---
L (m), T^2 (s^2), err
0.40, 1.61, 0.04
0.50, 2.02, 0.04
0.60, 2.41, 0.05
0.70, 2.82, 0.04
0.80, 3.21, 0.05
"""
    res = hand_chart.render_hand_chart(source)
    assert res.dpi == 300
    assert res.png_bytes.startswith(b"\x89PNG")
    assert res.width_px >= 1000 and res.height_px >= 600
    assert len(res.fits) == 1
    fit = res.fits[0]
    assert fit["mode"] == "linear"
    assert abs(fit["coeffs"][0] - 4.0) < 0.05
    assert fit["r2"] > 0.999
    assert "R²" in fit["equation"]

    # 验证为真实透明背景 RGBA PNG，既有完全透明底像素又有实体墨迹像素。
    rgba = np.asarray(res.image)
    assert rgba.ndim == 3 and rgba.shape[2] == 4
    alpha = rgba[:, :, 3]
    assert float((alpha == 0).mean()) > 0.45
    assert int((alpha > 200).sum()) > 5000

    # 同 seed 逐字节可复现，换 seed 后微抖轨迹不同。
    res_same = hand_chart.render_hand_chart(source)
    assert res_same.png_bytes == res.png_bytes
    res_other = hand_chart.render_hand_chart(source, seed=99)
    assert res_other.png_bytes != res.png_bytes


def test_render_poly2_and_multi_series_and_grid_modes() -> None:
    """验证二次多项式拟合、多曲线与网格模式切换。"""
    spec = {
        "title": "抛物线与对比组",
        "x_label": "t / s",
        "y_label": "h / m",
        "grid": "major",
        "dpi": 180,
        "series": [
            {"name": "实验A", "x": [0.1, 0.2, 0.3, 0.4, 0.5], "y": [0.05, 0.20, 0.45, 0.80, 1.25], "fit": "poly2", "marker": "circle"},
            {"name": "实验B", "x": [0.1, 0.2, 0.3, 0.4, 0.5], "y": [0.06, 0.22, 0.47, 0.83, 1.29], "fit": "none", "marker": "cross", "connect": True},
        ],
    }
    res_major = hand_chart.render_hand_chart(spec)
    assert len(res_major.fits) == 1
    assert res_major.fits[0]["mode"] == "poly2"
    assert abs(res_major.fits[0]["coeffs"][0] - 5.0) < 0.01
    assert res_major.fits[0]["r2"] > 0.9999

    spec_none = {**spec, "grid": "none"}
    res_none = hand_chart.render_hand_chart(spec_none)
    # 无网格图应比有网格图透明像素比例更高。
    alpha_major = np.asarray(res_major.image)[:, :, 3]
    alpha_none = np.asarray(res_none.image)[:, :, 3]
    assert float((alpha_none == 0).mean()) > float((alpha_major == 0).mean())


def test_render_hand_table_styles_and_inputs() -> None:
    """验证手写风格实验数据记录表的 JSON / 管道表输入与两种边框模式。"""
    pipe_source = """
title: 表 1  单摆周期记录表
style: grid
dpi: 240
---
| 次数 | 摆长 L/m | 20T / s | T / s |
| --- | --- | --- | --- |
| 1 | 0.400 | 25.42 | 1.271 |
| 2 | 0.500 | 28.36 | 1.418 |
| 3 | 0.600 | 31.18 | 1.559 |
"""
    res_grid = hand_chart.render_hand_table(pipe_source)
    assert res_grid.png_bytes.startswith(b"\x89PNG")
    rgba = np.asarray(res_grid.image)
    assert rgba.shape[2] == 4
    assert float((rgba[:, :, 3] == 0).mean()) > 0.40
    assert int((rgba[:, :, 3] > 200).sum()) > 3000

    res_three = hand_chart.render_hand_table({
        "title": "三线样式",
        "style": "three_line",
        "dpi": 200,
        "headers": ["x", "y"],
        "rows": [["1.0", "2.1"], ["2.0", "4.0"]],
    })
    assert res_three.png_bytes.startswith(b"\x89PNG")
    assert res_three.height_pt > 20


@pytest.mark.parametrize("bad_input", [
    "",
    {"x": [1, 2], "y": [1]},
    {"x": [1, float("nan")], "y": [1, 2]},
    {"x": [1, 2], "y": [1, 2], "fit": "cubic"},
    {"x": [1, 2], "y": [1, 2], "grid": "hex"},
    {"x": [1, 2], "y": [1, 2], "ink_color": "neon-pink"},
])
def test_hand_chart_rejects_invalid_inputs(bad_input) -> None:
    with pytest.raises(ValueError):
        hand_chart.parse_hand_chart_spec(bad_input)


def test_freeform_renders_handchart_and_handtable_with_realism(tmp_path: Path) -> None:
    """端到端测试自由排版中嵌入 handchart / handtable 代码块、出 PDF 与纸墨光学融合。"""
    ink, _ = _make_vera_ink(tmp_path)
    md = """# Name: Sample  ID: 20260001

## 1. Pendulum Experiment

We measure the period squared versus length:

```handchart
title: T^2 vs L
x_label: L / m
y_label: T^2 / s^2
fit: linear
grid: millimeter
---
0.40, 1.61, 0.04
0.50, 2.02, 0.04
0.60, 2.41, 0.05
0.70, 2.82, 0.04
```

Recorded measurements:

```handtable
title: Table 1 Measurements
style: grid
---
No., L (m), T (s)
1, 0.40, 1.27
2, 0.50, 1.42
3, 0.60, 1.55
```

Conclusion: $T^2 = 4.0 L$.
"""
    opts = RenderOptions(seed=20261202).model_dump()
    layout = FreeformLayoutOptions(snap_to_lines=True).model_dump()
    pdf_bytes, result = freeform_renderer.render_freeform_pdf(md, ink, opts, layout, allow_preview_fallback=False)
    assert result["preflight"]["ok"]
    assert pdf_bytes.startswith(b"%PDF-")

    figure_items = [it for it in result["audit"]["items"] if it["kind"] == "figure"]
    assert len(figure_items) == 2

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) >= 1
        assert sum(len(page.get_images()) for page in doc) >= 2

    # 校验纸墨融合层（横线纸 + 清爽扫描）无报错且图像有真实内容。
    realism_png = paper_realism.render_realism_page_png(
        pdf_bytes, 1, paper="lined-paper", imaging="clean-scan", dpi=144, seed=20261202,
    )
    assert realism_png.startswith(b"\x89PNG")
    with Image.open(io.BytesIO(realism_png)) as im:
        arr = np.asarray(im.convert("RGB"))
        assert arr.min() < 120 and arr.max() > 230


def test_freeform_unclosed_handchart_fence_raises_line_error() -> None:
    md = "## 1. Bad\n```handchart\n0.1, 0.2\n0.2, 0.4\n"
    with pytest.raises(freeform_renderer.FreeformCompileError) as exc_info:
        freeform_renderer.compile_freeform_markdown(md)
    assert exc_info.value.line == 2


def test_studio_api_handchart_preview_png_and_json(tmp_path: Path) -> None:
    """验证 Studio /api/handchart/preview 同时支持 PNG 直出与 JSON 元数据/代码块返回。"""
    _, fonts_dir = _make_vera_ink(tmp_path)
    app = create_app(fonts_dir=fonts_dir, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        png_resp = client.post("/api/handchart/preview", json={
            "kind": "chart",
            "spec": {
                "title": "API Chart",
                "x": [1, 2, 3, 4],
                "y": [2.1, 3.9, 6.2, 8.0],
                "fit": "linear",
                "grid": "millimeter",
            },
            "dpi": 300,
            "response_format": "png",
        })
        assert png_resp.status_code == 200, png_resp.text
        assert png_resp.headers["content-type"].startswith("image/png")
        assert png_resp.content.startswith(b"\x89PNG")
        assert float(png_resp.headers["X-Chart-Width-Pt"]) > 100

        json_resp = client.post("/api/handchart/preview", json={
            "kind": "table",
            "source": "title: Lab Data\n---\nA, B\n1, 2.5\n2, 5.0",
            "dpi": 200,
            "response_format": "json",
        })
        assert json_resp.status_code == 200, json_resp.text
        payload = json_resp.json()
        assert payload["kind"] == "table"
        assert payload["markdown_block"].startswith("```handtable\n")
        raw_png = base64.b64decode(payload["image_base64"])
        assert raw_png.startswith(b"\x89PNG")


def test_hand_chart_handles_maoken_hinting_font() -> None:
    """若本仓包含猫啃硬笔楷书 TTF，验证内存剥离 hinting 表后可正常渲染中文手绘表与坐标图。"""
    maoken = Path(__file__).resolve().parents[1] / "fonts" / "MaokenYingBiKaiShuJ_0.20.ttf"
    if not maoken.is_file():
        pytest.skip("当前环境未包含本地猫啃字体文件")
    res = hand_chart.render_hand_table(
        {"title": "单摆测量表", "headers": ["摆长", "周期"], "rows": [["0.40", "1.27"]]},
        dpi=150,
        font_path=maoken,
    )
    assert res.png_bytes.startswith(b"\x89PNG")
    assert res.width_px > 200 and res.height_px > 100
