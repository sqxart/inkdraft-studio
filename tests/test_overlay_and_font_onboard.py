"""移植模块 overlay / font_onboard 去私化、探框贴答、拍照仿真融合与 AssignmentPacket 模板分支测试。"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from inkdraft_core import font_onboard, font_registry, overlay
from inkdraft_core.schemas import RenderOptions
from studio_app.backend.app import create_app


def _prepare_fonts(tmp_path: Path) -> tuple[Path, str, object]:
    local_fonts = Path(__file__).resolve().parents[1] / "fonts"
    if (local_fonts / "MaokenYingBiKaiShuJ_0.20.ttf").is_file() and (local_fonts / "ChenYuluoyan-2.0-Thin.ttf").is_file():
        ink = font_registry.load_studio_ink(
            "MaokenYingBiKaiShuJ_0.20.ttf",
            "ChenYuluoyan-2.0-Thin.ttf",
            local_fonts,
        )
        return local_fonts, "MaokenYingBiKaiShuJ_0.20.ttf", ink
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    shutil.copy2(vera, fonts_dir / "Vera.ttf")
    ink = font_registry.load_studio_ink("Vera.ttf", None, fonts_dir)
    return fonts_dir, "Vera.ttf", ink


def _make_exam_sheet_png(width: int = 900, height: int = 1200) -> bytes:
    """生成带左侧装订线、印刷题干、扫描噪点及两大块白色作答留白区的试题原图。"""
    img = Image.new("RGB", (width, height), (249, 248, 245))
    draw = ImageDraw.Draw(img)

    # 左侧装订线与页边标记（探框须自动过滤边栏，不框住装订线）
    draw.line([(42, 40), (42, height - 40)], fill=(110, 110, 110), width=3)
    for y_dot in range(120, height - 100, 160):
        draw.ellipse([(22, y_dot - 6), (34, y_dot + 6)], outline=(120, 120, 120), width=2)

    # 题干 1（印刷深色条块模拟文字行）
    draw.rectangle([(85, 85), (760, 110)], fill=(35, 38, 44))
    draw.rectangle([(85, 125), (610, 145)], fill=(45, 48, 54))
    # 留白区 1: y=155 .. y=460

    # 题干 2（模拟中间题干与横线）
    draw.rectangle([(85, 480), (790, 505)], fill=(35, 38, 44))
    draw.rectangle([(85, 520), (540, 540)], fill=(45, 48, 54))
    # 留白区 2: y=555 .. y=980

    # 底部页脚
    draw.rectangle([(340, 1135), (560, 1152)], fill=(90, 90, 90))

    # 注入孤立椒盐噪点验证中值滤波抗噪能力
    arr = np.asarray(img, dtype=np.uint8).copy()
    rng = np.random.default_rng(42)
    noise_ys = rng.integers(170, 950, size=60)
    noise_xs = rng.integers(100, 820, size=60)
    arr[noise_ys, noise_xs] = (30, 30, 30)

    out = io.BytesIO()
    Image.fromarray(arr).save(out, format="PNG")
    return out.getvalue()


def test_font_onboard_audit_and_cli_envelope(tmp_path: Path):
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    report = font_onboard.inspect_font_file(vera)
    assert report["file_name"] == "Vera.ttf"
    assert report["coverage"]["gb2312_level1_3755"]["total"] == 3755
    assert report["coverage"]["ascii_math"]["coverage_ratio"] == 1.0
    assert set(report["calibrated_profile"]) == {"internal_em", "tilt_deg", "pen_em", "reference_height_em"}

    pub_profile = font_onboard.build_public_font_profile(report, "vera-demo", label="Vera Test")
    assert pub_profile["id"] == "vera-demo"
    assert "font_file" not in pub_profile

    # CLI font-audit --json 成功退码 0
    out_json = tmp_path / "audit.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkdraft_core.cli",
            "--json",
            "font-audit",
            "--font",
            str(vera),
            "--pack-id",
            "vera-demo",
            "--out",
            str(out_json),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    env = json.loads(proc.stdout)
    assert env["status"] == "ok" and env["exit_code"] == 0
    assert env["data"]["public_profile"]["id"] == "vera-demo"
    assert out_json.is_file()

    # 损坏或不存在字体文件退码 2
    bad_font = tmp_path / "broken.ttf"
    bad_font.write_bytes(b"not-a-font")
    proc_bad = subprocess.run(
        [sys.executable, "-m", "inkdraft_core.cli", "--json", "font-audit", "--font", str(bad_font)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_bad.returncode == 2
    assert json.loads(proc_bad.stdout)["exit_code"] == 2


def test_detect_blank_regions_and_overlay_on_image_with_realism(tmp_path: Path):
    _, _, ink = _prepare_fonts(tmp_path)
    sheet_png = _make_exam_sheet_png()
    detected = overlay.detect_blank_regions(sheet_png, is_pdf=False)
    regions = detected["detected_regions"]
    assert len(regions) >= 2
    # 确保未把左侧装订线（x=42）纳入探测框
    assert all(reg["rect_px"][0] >= 48 for reg in regions)

    placements = [
        {
            "id": regions[0]["id"],
            "rect_px": regions[0]["rect_px"],
            "answer_markdown": r"解：由题意得 $x^2 + 1 = 5$，故 $x = \pm 2$。",
        },
        {
            "id": regions[1]["id"],
            "rect_px": regions[1]["rect_px"],
            "answer_markdown": r"$$I = \int_{0}^{1} x^2 dx = \frac{1}{3}$$",
        },
    ]
    # 1. 纯净贴答校验非答题区 0 像素改动
    pure_res = overlay.overlay_on_image(
        sheet_png,
        placements,
        ink,
        RenderOptions(seed=20261203).model_dump(),
        paper="none",
        imaging="none",
    )
    assert pure_res["audit"]["outside_answer_boxes_max_pixel_diff"] == 0
    assert pure_res["preflight"]["ok"] is True
    assert pure_res["image_bytes"].startswith(b"\x89PNG")

    # 2. 开启拍照仿真层融合输出 PDF 与 PNG
    photo_res = overlay.overlay_on_image(
        sheet_png,
        placements,
        ink,
        RenderOptions(seed=20261203).model_dump(),
        paper="white-paper",
        imaging="desk-photo",
    )
    assert photo_res["pdf_bytes"].startswith(b"%PDF-")
    with pymupdf.open(stream=photo_res["pdf_bytes"], filetype="pdf") as doc:
        assert doc.page_count == 1


def _build_template_packet(packet_dir: Path, *, stage: str = "solved", human_confirmed: bool = True, asset_rel: str = "assets/sheet.png") -> None:
    (packet_dir / "assets").mkdir(parents=True, exist_ok=True)
    if asset_rel == "assets/sheet.png":
        (packet_dir / "assets" / "sheet.png").write_bytes(_make_exam_sheet_png())
    packet = {
        "schema": "coursekit/assignment-packet",
        "schema_version": "1.0",
        "packet_id": "pkt-overlay-001",
        "stage": stage,
        "course_name": "大学物理",
        "course_slug": "physics-1",
        "assignment_id": "hw-overlay-2",
        "title": "原图自动探框贴答作业",
        "deadline_at": "2026-12-10T23:59:00+08:00",
        "questions": [
            {
                "qid": "q1",
                "type": "calc",
                "stem_markdown": "求第一题表达式的值",
                "assets": ["assets/sheet.png"],
                "answer_markdown": r"解：$v = \sqrt{2gh}$。",
            },
            {
                "qid": "q2",
                "type": "proof",
                "stem_markdown": "求第二题积分",
                "assets": [],
                "answer_markdown": r"$$S = \int_{0}^{1} 2x\,dx = 1$$",
            },
        ],
        "solution_markdown": None,
        "render_hint": {
            "mode": "template_overlay",
            "template_asset": asset_rel,
            "paper": "A4",
        },
        "review": {
            "human_confirmed": human_confirmed,
            "confirmed_at": "2026-12-03T18:00:00+08:00" if human_confirmed else None,
        },
        "provenance": {
            "producer": "coursehub",
            "source_item_ids": ["item-1", "item-2"],
        },
    }
    (packet_dir / "packet.json").write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")


def test_assignment_packet_template_overlay_mode_and_gates(tmp_path: Path):
    fonts_dir, body_font, _ = _prepare_fonts(tmp_path)

    # 1. solved + human_confirmed=True 成功自动探框贴答出 PDF
    pkt_ok = tmp_path / "pkt_ok"
    _build_template_packet(pkt_ok, stage="solved", human_confirmed=True)
    out_pdf = tmp_path / "out_overlay.pdf"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkdraft_core.cli",
            "--json",
            "render",
            "--packet",
            str(pkt_ok),
            "--out",
            str(out_pdf),
            "--fonts-dir",
            str(fonts_dir),
            "--style",
            body_font,
            "--imaging",
            "clean-scan",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    env = json.loads(proc.stdout)
    assert env["status"] == "ok"
    assert env["data"]["mode"] == "template_overlay"
    assert env["data"]["page_count"] == 1
    assert out_pdf.is_file() and out_pdf.read_bytes().startswith(b"%PDF-")

    # 2. 未人工确认退码 7
    pkt_unconfirmed = tmp_path / "pkt_unconfirmed"
    _build_template_packet(pkt_unconfirmed, stage="solved", human_confirmed=False)
    proc_gate = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkdraft_core.cli",
            "--json",
            "render",
            "--packet",
            str(pkt_unconfirmed),
            "--out",
            str(tmp_path / "blocked.pdf"),
            "--fonts-dir",
            str(fonts_dir),
            "--style",
            body_font,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_gate.returncode == 7
    assert json.loads(proc_gate.stdout)["exit_code"] == 7

    # 3. 路径穿越拦截退码 6
    pkt_traversal = tmp_path / "pkt_traversal"
    _build_template_packet(pkt_traversal, stage="solved", human_confirmed=True, asset_rel="../secret.png")
    proc_trav = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkdraft_core.cli",
            "--json",
            "render",
            "--packet",
            str(pkt_traversal),
            "--out",
            str(tmp_path / "blocked2.pdf"),
            "--fonts-dir",
            str(fonts_dir),
            "--style",
            body_font,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_trav.returncode == 6
    assert json.loads(proc_trav.stdout)["exit_code"] == 6


def test_studio_api_image_upload_detect_realism_and_font_audit(tmp_path: Path):
    fonts_dir, body_font, _ = _prepare_fonts(tmp_path)
    app = create_app(fonts_dir=fonts_dir, static_dir=tmp_path / "no_static")
    sheet_png = _make_exam_sheet_png()

    with TestClient(app) as client:
        # 1. 上传 PNG 题目原图
        up = client.post(
            "/api/documents/upload?filename=exam_sheet.png",
            content=sheet_png,
            headers={"content-type": "application/octet-stream"},
        )
        assert up.status_code == 200, up.text
        doc_info = up.json()
        assert doc_info["source_kind"] == "image"
        assert doc_info["page_count"] == 1

        # 2. 自动探框
        det = client.post(f"/api/documents/{doc_info['doc_id']}/detect-regions", json={"page": 1})
        assert det.status_code == 200, det.text
        regions = det.json()["regions"]
        assert len(regions) >= 2

        # 3. 填入答案 + 启用拍照仿真渲染与导出
        template = {
            "source_sha256": doc_info["source_sha256"],
            "page_count": 1,
            "regions": [
                {k: r[k] for k in ("id", "page", "rect", "kind", "size_pt", "leading_pt")}
                for r in regions[:2]
            ],
            "protected_regions": [],
        }
        contents = {
            regions[0]["id"]: r"解：$a = 2, \vec{F} = m\vec{a}$",
            regions[1]["id"]: r"$$\lim_{x\to 0}\frac{\sin x}{x} = 1$$",
        }
        render_req = {
            "doc_id": doc_info["doc_id"],
            "template": template,
            "contents": contents,
            "body_font_id": body_font,
            "options": RenderOptions(seed=20261203).model_dump(),
            "realism": {"paper": "white-paper", "imaging": "desk-photo"},
            "allow_draft": True,
        }
        ren = client.post("/api/render", json=render_req)
        assert ren.status_code == 200, ren.text
        ren_data = ren.json()
        assert ren_data["audit"]["realism"] == {"paper": "white-paper", "imaging": "desk-photo"}

        page_png = client.get(f"/api/renders/{ren_data['render_id']}/pages/1.png")
        assert page_png.status_code == 200 and page_png.content.startswith(b"\x89PNG")

        exp = client.post("/api/export/pdf", json={**render_req, "allow_draft": False})
        assert exp.status_code == 200 and exp.content.startswith(b"%PDF-")

        # 4. 字体覆盖率深度审计接口（含 page 越界拦截）
        fa = client.post("/api/fonts/audit", json={"font_id": body_font})
        assert fa.status_code == 200, fa.text
        assert fa.json()["report"]["coverage"]["gb2312_level1_3755"]["total"] == 3755

        det_bad = client.post(f"/api/documents/{doc_info['doc_id']}/detect-regions", json={"page": 2})
        assert det_bad.status_code == 400


def test_overlay_and_table_security_boundaries(tmp_path: Path):
    from inkdraft_core import freeform_renderer
    from inkdraft_core.schemas import FreeformLayoutOptions

    _, _, ink = _prepare_fonts(tmp_path)

    # 1. 窄小图不越界且返回空区域，无空切片警告
    for w_px, h_px in ((16, 600), (40, 600)):
        tiny_buf = io.BytesIO()
        Image.new("RGB", (w_px, h_px), (255, 255, 255)).save(tiny_buf, format="PNG")
        res = overlay.detect_blank_regions(tiny_buf.getvalue(), is_pdf=False)
        assert res["detected_regions"] == []

    # 2. 长答案触发缩放到 0.52 不崩 + 非法参数拦截
    sheet_png = _make_exam_sheet_png()
    long_ans = "\n".join(f"第{i}步推导：$x_{i} = {i}$。" for i in range(1, 18))
    ov = overlay.overlay_on_image(
        sheet_png,
        [{"id": "r1", "rect_px": [80, 160, 440, 290], "answer_markdown": long_ans}],
        ink,
        RenderOptions(seed=1).model_dump(),
    )
    assert ov["audit"]["placements"][0]["used_size_scale"] == 0.52

    with pytest.raises(ValueError, match="dpi_hint"):
        overlay.overlay_on_image(sheet_png, [], ink, dpi_hint=0)
    with pytest.raises(ValueError, match="有限"):
        overlay.overlay_on_image(sheet_png, [{"id": "bad", "rect_px": [10, 10, float("inf"), 100]}], ink)

    # 3. 超过 16 列三线表拦截 + 题头与满页高表同页不产生 CLIPPED
    wide_hdr = "| " + " | ".join(f"C{i}" for i in range(18)) + " |"
    wide_sep = "| " + " | ".join("---" for _ in range(18)) + " |"
    wide_row = "| " + " | ".join("1" for _ in range(18)) + " |"
    with pytest.raises(ValueError, match="16 列"):
        freeform_renderer.render_freeform_pdf(
            f"## Wide\n{wide_hdr}\n{wide_sep}\n{wide_row}\n",
            ink,
            RenderOptions(seed=1).model_dump(),
            FreeformLayoutOptions().model_dump(),
        )

    rows = "\n".join(f"| {i} | data-{i} |" for i in range(1, 27))
    tall_tbl_md = f"## 1. 接近整页高表格\n| idx | val |\n| :---: | :---: |\n{rows}\n"
    tall_layout = FreeformLayoutOptions(text_size_pt=26.0, formula_gap_top_pt=36.0, margin_bottom_pt=12.0).model_dump()
    _, tall_res = freeform_renderer.render_freeform_pdf(tall_tbl_md, ink, RenderOptions(seed=1).model_dump(), tall_layout)
    assert not any(i["status"] == "CLIPPED" for i in tall_res["preflight"]["issues"])
