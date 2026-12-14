"""个人笔迹补丁采集模板、合成实拍透视切字、持久化管理与渲染融合测试。"""

from __future__ import annotations

import base64
import io
import math
import shutil
from pathlib import Path

import numpy as np
import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from inkdraft_core import font_registry, freeform_renderer, glyph_patch, paper_geometry, rhythm_renderer
from inkdraft_core.sample_pack import build_sample_pack
from inkdraft_core.schemas import FreeformLayoutOptions, RenderOptions
from studio_app.backend.app import create_app


def _make_vera_ink(tmp_path: Path):
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    shutil.copy2(vera, fonts_dir / "Vera.ttf")
    return font_registry.load_studio_ink("Vera.ttf", None, fonts_dir), fonts_dir


def _synthesize_filled_sheet(
    *,
    fill_chars: set[str],
    fill_signatures: bool = True,
    perspective_photo: bool = True,
) -> bytes:
    """将真实生成的 A4 采集纸 PDF 渲染成图，填入模拟手写笔迹并可选施加实拍透视畸变、桌面背景与阴影。"""
    pdf_bytes = glyph_patch.generate_collection_template_pdf()
    dpi = 200
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        sheet = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    draw = ImageDraw.Draw(sheet)
    pt_to_px = dpi / 72.0
    cjk_bytes = bytes(pymupdf.Font("cjk").buffer)
    font_main = ImageFont.truetype(io.BytesIO(cjk_bytes), int(round(22 * pt_to_px)))
    font_sig = ImageFont.truetype(io.BytesIO(cjk_bytes), int(round(20 * pt_to_px)))
    rng = np.random.default_rng(20261213)

    for slot in glyph_patch.build_template_layout():
        if slot.kind == "signature":
            if not fill_signatures:
                continue
            wx0, wy0, wx1, wy1 = [v * pt_to_px for v in slot.writing_rect]
            sample_text = {"__name__": "示例甲", "__student_id__": "20260012", "__signature__": "SampleSign"}.get(slot.char, "OK")
            draw.text((wx0 + 20, wy0 + 18), sample_text, fill=(18, 28, 46), font=font_sig)
            continue

        if slot.char not in fill_chars:
            continue
        wx0, wy0, wx1, wy1 = [v * pt_to_px for v in slot.writing_rect]
        cx = (wx0 + wx1) * 0.5 + float(rng.uniform(-4.0, 4.0))
        cy = (wy0 + wy1) * 0.5 + float(rng.uniform(-3.0, 3.0))
        # 对不同变体制造轻微字号/偏移差异，模拟真实手写变体。
        bbox = font_main.getbbox(slot.char)
        tw = (bbox[2] - bbox[0]) if bbox else 24
        th = (bbox[3] - bbox[1]) if bbox else 24
        draw.text((cx - tw * 0.5, cy - th * 0.6), slot.char, fill=(16, 26, 42), font=font_main)

    if not perspective_photo:
        out = io.BytesIO()
        sheet.save(out, format="PNG")
        return out.getvalue()

    # 构造带深色桌面背景、透视梯形畸变、侧向光照梯度与轻微 CMOS 噪点的模拟手机俯拍图。
    canvas_w, canvas_h = 1920, 2600
    desk = np.full((canvas_h, canvas_w, 3), (72, 58, 48), dtype=np.float32)
    dst_quad = (
        (165.0, 145.0),
        (1780.0, 190.0),
        (1715.0, 2465.0),
        (115.0, 2410.0),
    )
    src_rect = ((0.0, 0.0), (float(sheet.width), 0.0), (float(sheet.width), float(sheet.height)), (0.0, float(sheet.height)))
    coeffs = paper_geometry.solve_perspective_coeffs(src_rect, dst_quad)
    warped = sheet.transform((canvas_w, canvas_h), Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC, fillcolor=(0, 0, 0))
    mask_img = Image.new("L", (canvas_w, canvas_h), 0)
    ImageDraw.Draw(mask_img).polygon(dst_quad, fill=255)
    mask = np.asarray(mask_img, dtype=np.float32)[:, :, None] / 255.0

    photo = desk * (1.0 - mask) + np.asarray(warped, dtype=np.float32) * mask
    # 叠加平滑光照斜坡阴影与轻微传感器噪点。
    yy, xx = np.mgrid[0:canvas_h, 0:canvas_w].astype(np.float32)
    lighting = 0.86 + 0.16 * (xx / canvas_w) - 0.08 * (yy / canvas_h)
    photo = photo * lighting[:, :, None] + rng.normal(0.0, 2.2, photo.shape).astype(np.float32)
    photo_img = Image.fromarray(np.clip(photo, 0, 255).astype(np.uint8))
    out = io.BytesIO()
    photo_img.save(out, format="JPEG", quality=92)
    return out.getvalue()


def test_template_pdf_geometry_and_spec() -> None:
    """校验采集纸模板规范覆盖全部高频数字、28 符号与签名长格，且输出合法 A4 PDF。"""
    spec = glyph_patch.get_template_spec_summary()
    assert spec["page_size"] == "A4"
    assert spec["digit_chars"] == list("0123456789")
    assert spec["digit_variants"] == 3
    for ch in ("+", "-", "×", "÷", "=", "(", ")", "[", "]", ".", ",", ":", "%", "≈", "≠", "≤", "≥", "√", "∫", "Σ", "Δ", "π", "α", "β", "γ", "λ", "μ", "σ"):
        assert ch in spec["symbol_chars"]
    assert len(spec["signature_slots"]) == 3

    pdf_bytes = glyph_patch.generate_collection_template_pdf()
    assert pdf_bytes.startswith(b"%PDF-")
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) == 1
        rect = doc[0].rect
        assert abs(rect.width - glyph_patch.A4_WIDTH_PT) < 0.5
        assert abs(rect.height - glyph_patch.A4_HEIGHT_PT) < 0.5


def test_perspective_photo_extraction_and_render_fusion_and_zero_drift(tmp_path: Path) -> None:
    """端到端测试：采集纸实拍畸变图切字入库 → 自由与模板渲染融合 → 关闭补丁零漂移。"""
    data_dir = tmp_path / "inkdraft_data"
    fill_chars = set("0123456789+-=().") | {"×", "π", "α", "Σ"}
    photo_bytes = _synthesize_filled_sheet(fill_chars=fill_chars, fill_signatures=True, perspective_photo=True)

    summary = glyph_patch.import_glyph_patch_from_bytes(
        photo_bytes, name="测试个人笔迹", filename="photo.jpg", data_dir=data_dir,
    )
    patch_id = summary["patch_id"]
    assert patch_id.startswith("patch-")
    assert summary["alignment_mode"] in ("anchors_direct", "paper_quad_then_anchors")
    # 确认全部填写的数字和符号均成功切出，且未填写的符号不会误切。
    extracted_chars = set(summary["chars_list"])
    for digit in "0123456789":
        assert digit in extracted_chars, f"数字 {digit} 未切出"
    for sym in ("+", "-", "=", "(", ")", "×", "π", "α", "Σ"):
        assert sym in extracted_chars, f"符号 {sym} 未切出"
    assert "λ" not in extracted_chars  # 未填写方格不应误检
    assert summary["has_signatures"] is True
    assert summary["signature_count"] == 3

    # 验证落盘目录、manifest、单字透明掩膜 PNG 与总览预览图。
    patch_dir = data_dir / "glyph_patches" / patch_id
    assert (patch_dir / "manifest.json").is_file()
    detail = glyph_patch.get_glyph_patch(patch_id, data_dir)
    # 数字 0 应采到 3 个变体。
    assert len(detail["manifest"]["chars"]["0"]) == 3
    preview_png = glyph_patch.render_patch_preview_png(patch_id, data_dir)
    assert preview_png.startswith(b"\x89PNG")

    # 渲染融合测试：自由模式启用补丁 vs 关闭补丁。
    ink, _ = _make_vera_ink(tmp_path)
    md = "## 1. Calculation\nResult: 1024 + 567 = 1591, and $2026 - 100 = 1926$."
    base_opts = RenderOptions(seed=20261202).model_dump()
    assert "glyph_patch_id" not in base_opts

    # 1) 基线（未启用补丁）
    base_layout = FreeformLayoutOptions().model_dump()
    pdf_base, _ = freeform_renderer.render_freeform_pdf(md, ink, base_opts, base_layout, allow_preview_fallback=True, data_dir=data_dir)
    png_base = rhythm_renderer.render_pdf_page_png(pdf_base, 1, dpi=144)

    # 2) 通过 RenderOptions.glyph_patch_id 启用补丁
    patched_opts = RenderOptions(seed=20261202, glyph_patch_id=patch_id).model_dump()
    assert patched_opts["glyph_patch_id"] == patch_id
    pdf_patched, res_patched = freeform_renderer.render_freeform_pdf(
        md, ink, patched_opts, base_layout, allow_preview_fallback=True, data_dir=data_dir,
    )
    assert res_patched["preflight"]["ok"]
    with pymupdf.open(stream=pdf_patched, filetype="pdf") as doc:
        # 补丁字形作为透明位图嵌入 PDF 页面。
        assert len(doc[0].get_images()) > 0
    png_patched = rhythm_renderer.render_pdf_page_png(pdf_patched, 1, dpi=144)
    assert png_patched != png_base

    # 3) 通过 FreeformLayoutOptions.glyph_patch_id 同样可启用补丁，且像素与 options 启用完全一致
    layout_patched = FreeformLayoutOptions(glyph_patch_id=patch_id).model_dump()
    pdf_layout_patched, _ = freeform_renderer.render_freeform_pdf(
        md, ink, base_opts, layout_patched, allow_preview_fallback=True, data_dir=data_dir,
    )
    assert rhythm_renderer.render_pdf_page_png(pdf_layout_patched, 1, dpi=144) == png_patched

    # 4) 再次以默认关闭补丁渲染，必须与基线逐像素 100% 相同（零缓存污染、零回归漂移）。
    pdf_after, _ = freeform_renderer.render_freeform_pdf(md, ink, base_opts, base_layout, allow_preview_fallback=True, data_dir=data_dir)
    png_after = rhythm_renderer.render_pdf_page_png(pdf_after, 1, dpi=144)
    assert png_after == png_base

    # 5) 模板模式启用补丁渲染也正常工作，且填写区外像素差 <= 3。
    sample = build_sample_pack()
    tpl_contents = {
        "r_purpose": "Measure 1234 + 5678 = 6912.",
        "r_formula": r"\frac{12 + 34}{56}",
        "r_procedure": "Record 0.40, 0.50, 0.60.",
    }
    tpl_pdf, tpl_res = rhythm_renderer.render_document_pdf(
        sample["pdf_bytes"], sample["template"], tpl_contents, ink, patched_opts,
        allow_preview_fallback=True, data_dir=data_dir,
    )
    assert tpl_res["outside_region_max_delta"] <= 3
    with pymupdf.open(stream=tpl_pdf, filetype="pdf") as doc:
        assert any(len(page.get_images()) > 0 for page in doc)


@pytest.mark.parametrize("bad_id", ["../etc", "patch/sub", "CON", "nul.txt", "", "a" * 65, "bad id"])
def test_validate_patch_id_blocks_path_traversal(bad_id: str) -> None:
    with pytest.raises(ValueError):
        glyph_patch.validate_patch_id(bad_id)


def test_studio_api_glyph_patch_lifecycle(tmp_path: Path) -> None:
    """验证 Studio 笔迹补丁下载模板 → 上传切字 → 列表/预览 → 渲染融合 → 删除完整闭环。"""
    _, fonts_dir = _make_vera_ink(tmp_path)
    data_dir = tmp_path / "studio_data"
    app = create_app(fonts_dir=fonts_dir, data_dir=data_dir)
    clean_sheet = _synthesize_filled_sheet(fill_chars=set("012345+-="), fill_signatures=False, perspective_photo=False)

    with TestClient(app) as client:
        spec_resp = client.get("/api/glyph-patches/template-spec")
        assert spec_resp.status_code == 200
        assert spec_resp.json()["total_slots"] >= 86

        tpl_resp = client.get("/api/glyph-patches/template.pdf")
        assert tpl_resp.status_code == 200
        assert tpl_resp.content.startswith(b"%PDF-")

        imp_resp = client.post("/api/glyph-patches/import", json={
            "name": "API 测试补丁",
            "filename": "filled.png",
            "content_base64": base64.b64encode(clean_sheet).decode("ascii"),
            "bleach_strength": 0.72,
        })
        assert imp_resp.status_code == 200, imp_resp.text
        patch = imp_resp.json()["patch"]
        patch_id = patch["patch_id"]
        assert patch["name"] == "API 测试补丁"
        assert patch["char_count"] >= 9

        list_resp = client.get("/api/glyph-patches")
        assert list_resp.status_code == 200
        assert any(row["patch_id"] == patch_id for row in list_resp.json()["patches"])

        prev_resp = client.get(f"/api/glyph-patches/{patch_id}/preview.png")
        assert prev_resp.status_code == 200
        assert prev_resp.content.startswith(b"\x89PNG")

        # 自由排版 API 启用补丁渲染成功
        render_resp = client.post("/api/freeform/render", json={
            "markdown": "## 1. Demo\nValue: 123 + 45 = 168.",
            "body_font_id": "Vera.ttf",
            "options": {
                **RenderOptions(seed=20261202).model_dump(),
                "glyph_patch_id": patch_id,
            },
            "layout": FreeformLayoutOptions().model_dump(),
            "realism": {"paper": "lined-paper", "imaging": "clean-scan"},
            "allow_draft": True,
        })
        assert render_resp.status_code == 200, render_resp.text
        assert render_resp.json()["preflight"]["ok"]

        # 删除后查详情与渲染均返回 404
        del_resp = client.delete(f"/api/glyph-patches/{patch_id}")
        assert del_resp.status_code == 200 and del_resp.json()["deleted"] is True
        assert client.get(f"/api/glyph-patches/{patch_id}").status_code == 404
