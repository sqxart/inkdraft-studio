"""黄金样本像素回归测试：验证搬迁至 inkdraft_core 后页数与渲染像素与冻结基线一致。"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pymupdf
import pytest
import reportlab
from PIL import Image

from inkdraft_core import font_registry, freeform_renderer, paper_realism, rhythm_renderer
from inkdraft_core.sample_pack import build_freeform_sample, build_sample_pack
from inkdraft_core.schemas import FreeformLayoutOptions, PaperRealismOptions, RenderOptions

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "tests" / "golden"
FONTS_DIR = ROOT / "fonts"
MAX_PIXEL_DIFF_RATIO = 0.005


def _load_manifest() -> dict:
    return json.loads((GOLDEN_DIR / "manifest.json").read_text(encoding="utf-8"))


def _png_to_rgb(png_bytes: bytes) -> np.ndarray:
    import io

    with Image.open(io.BytesIO(png_bytes)) as img:
        return np.asarray(img.convert("RGB"), dtype=np.int16)


def _assert_pages_match(rendered_pngs: list[bytes], expected_pages: list[dict]) -> None:
    assert len(rendered_pngs) == len(expected_pages)
    for png_bytes, meta in zip(rendered_pngs, expected_pages):
        expected_bytes = (GOLDEN_DIR / meta["file"]).read_bytes()
        actual_rgb = _png_to_rgb(png_bytes)
        expected_rgb = _png_to_rgb(expected_bytes)
        assert actual_rgb.shape == expected_rgb.shape
        assert actual_rgb.shape[1] == meta["width"] and actual_rgb.shape[0] == meta["height"]
        diff_mask = np.any(np.abs(actual_rgb - expected_rgb) > 2, axis=-1)
        diff_ratio = float(diff_mask.mean())
        assert diff_ratio <= MAX_PIXEL_DIFF_RATIO, (
            f"{meta['file']} 像素差异比例 {diff_ratio:.6f} 超过阈值 {MAX_PIXEL_DIFF_RATIO}"
        )


def test_golden_template_vera_pixel_regression(tmp_path: Path) -> None:
    """使用内置 Vera.ttf 的模板叠加在搬迁后须与黄金基线保持一致。"""
    manifest = _load_manifest()
    case = manifest["cases"]["template_vera"]
    vera_src = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    assert hashlib.sha256(vera_src.read_bytes()).hexdigest() == case["vera_sha256"]

    fonts_tmp = tmp_path / "fonts"
    fonts_tmp.mkdir()
    shutil.copy2(vera_src, fonts_tmp / "Vera.ttf")

    with pymupdf.open() as doc:
        page = doc.new_page(width=595.2756, height=841.8898)
        page.insert_text((48, 60), "InkDraft Golden Template (Vera)", fontsize=14)
        base_pdf = doc.tobytes(no_new_id=True, deflate=True)

    opts = RenderOptions(seed=case["seed"]).model_dump()
    ink = font_registry.load_studio_ink("Vera.ttf", None, fonts_tmp, glyph_style=opts["glyph_style"])
    out_pdf, result = rhythm_renderer.render_document_pdf(
        base_pdf,
        case["template"],
        case["contents"],
        ink,
        opts,
        allow_preview_fallback=True,
    )
    assert bool(result["preflight"]["ok"]) == case["preflight_ok"]
    rendered = [
        rhythm_renderer.render_pdf_page_png(out_pdf, idx, dpi=case["dpi"])
        for idx in range(1, case["page_count"] + 1)
    ]
    _assert_pages_match(rendered, case["pages"])


def test_golden_pendulum_and_freeform_pixel_regression() -> None:
    """单摆实验报告与自由排版+数学黄金样本须与搬迁前逐页对齐。"""
    manifest = _load_manifest()
    required_fonts = ("MaokenYingBiKaiShuJ_0.20.ttf", "ChenYuluoyan-2.0-Thin.ttf")
    for fname in required_fonts:
        font_path = FONTS_DIR / fname
        if not font_path.is_file():
            pytest.skip(f"缺少本地测试字体 {fname}，跳过完整中文字体黄金回归")
        assert hashlib.sha256(font_path.read_bytes()).hexdigest() == manifest["fonts_sha256"][fname]

    seed = manifest["seed"]
    dpi = manifest["dpi"]
    opts = RenderOptions(seed=seed).model_dump()
    ink = font_registry.load_studio_ink(
        "MaokenYingBiKaiShuJ_0.20.ttf",
        "ChenYuluoyan-2.0-Thin.ttf",
        FONTS_DIR,
        glyph_style=opts["glyph_style"],
    )

    # 1. 单摆实验报告模板叠加
    pendulum_case = manifest["cases"]["pendulum_sample"]
    sample = build_sample_pack()
    pendulum_pdf, pendulum_res = rhythm_renderer.render_document_pdf(
        sample["pdf_bytes"],
        sample["template"],
        sample["contents"],
        ink,
        opts,
        allow_preview_fallback=True,
    )
    assert bool(pendulum_res["preflight"]["ok"]) == pendulum_case["preflight_ok"]
    pendulum_pngs = [
        rhythm_renderer.render_pdf_page_png(pendulum_pdf, idx, dpi=dpi)
        for idx in range(1, pendulum_case["page_count"] + 1)
    ]
    _assert_pages_match(pendulum_pngs, pendulum_case["pages"])

    # 2. 自由排版 + 数学 + 纸墨后处理
    ff_case = manifest["cases"]["freeform_math"]
    ff_sample = build_freeform_sample()
    ff_layout = FreeformLayoutOptions().model_dump()
    ff_realism = ff_case["realism"]
    ff_pdf, ff_res = freeform_renderer.render_freeform_pdf(
        ff_sample["markdown"],
        ink,
        opts,
        ff_layout,
        allow_preview_fallback=True,
    )
    assert ff_res["preflight"]["page_count"] == ff_case["page_count"]
    assert bool(ff_res["preflight"]["ok"]) == ff_case["preflight_ok"]

    ff_vector_pngs = [
        rhythm_renderer.render_pdf_page_png(ff_pdf, idx, dpi=dpi)
        for idx in range(1, ff_case["page_count"] + 1)
    ]
    _assert_pages_match(ff_vector_pngs, ff_case["vector_pages"])

    header_h = ff_layout["header_height_pt"] if ff_res["audit"].get("header") else 0.0
    ff_realism_pngs = [
        paper_realism.render_realism_page_png(
            ff_pdf,
            idx,
            paper=ff_realism["paper"],
            imaging=ff_realism["imaging"],
            dpi=dpi,
            leading_pt=ff_layout["leading_pt"],
            top_margin_pt=ff_layout["margin_top_pt"],
            header_height_pt=header_h,
            left_margin_pt=ff_layout["margin_x_pt"],
            seed=seed,
        )
        for idx in range(1, ff_case["page_count"] + 1)
    ]
    _assert_pages_match(ff_realism_pngs, ff_case["realism_pages"])
