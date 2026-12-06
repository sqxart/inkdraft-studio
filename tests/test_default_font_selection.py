"""验证默认简体正文字风优选（优先全字库简体而非 chenyuluoyan）及渲染无缺字。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from inkdraft_core import font_registry, packet_consumer

ROOT = Path(__file__).resolve().parents[1]
FONTS_DIR = ROOT / "fonts"


def _has_bundled_fonts() -> bool:
    return (
        (FONTS_DIR / "MaokenYingBiKaiShuJ_0.20.ttf").is_file()
        and (FONTS_DIR / "ChenYuluoyan-2.0-Thin.ttf").is_file()
    )


@pytest.mark.skipif(not _has_bundled_fonts(), reason="工作区未包含预装的 Maoken 与 ChenYuluoyan 字体文件")
def test_resolve_fonts_prefers_maoken_body_and_chenyuluoyan_math(tmp_path: Path) -> None:
    """当 maoken 与 chenyuluoyan 同时存在时，默认正文选 maoken、数学辅字体选 chenyuluoyan。"""
    staged = tmp_path / "fonts"
    staged.mkdir()
    shutil.copy2(FONTS_DIR / "ChenYuluoyan-2.0-Thin.ttf", staged / "ChenYuluoyan-2.0-Thin.ttf")
    shutil.copy2(FONTS_DIR / "MaokenYingBiKaiShuJ_0.20.ttf", staged / "MaokenYingBiKaiShuJ_0.20.ttf")

    directory, body, math = packet_consumer.resolve_fonts(staged, None, None)
    assert directory == staged.resolve()
    assert body == "maoken"
    assert math == "chenyuluoyan"

    # 若显式指定 chenyuluoyan 为正文，则不重复叠加同一数学字风
    _, explicit_body, explicit_math = packet_consumer.resolve_fonts(staged, "chenyuluoyan", None)
    assert explicit_body == "chenyuluoyan"
    assert explicit_math is None


@pytest.mark.skipif(not _has_bundled_fonts(), reason="工作区未包含预装的 Maoken 与 ChenYuluoyan 字体文件")
def test_default_fonts_render_common_simplified_chinese_without_missing_glyphs(tmp_path: Path) -> None:
    """使用默认解析字风渲染包含常见简体字的 AssignmentPacket 时不应触发 MISSING_GLYPHS。"""
    pkt_dir = tmp_path / "packet"
    pkt_dir.mkdir()
    packet = {
        "schema": "coursekit/assignment-packet",
        "schema_version": "1.0",
        "packet_id": "pkt-11111111-2222-4333-8444-555555555555",
        "stage": "solved",
        "course_name": "大学物理实验",
        "course_slug": "physics-lab",
        "assignment_id": "test:work:1",
        "title": "单摆误差分析",
        "deadline_at": "2026-12-25T23:59:00+08:00",
        "questions": [
            {
                "qid": "1",
                "type": "calc",
                "stem_markdown": "计算重力加速度平均值。",
                "assets": [],
                "answer_markdown": "实验测量记录平均值与相对误差分析。",
            }
        ],
        "solution_markdown": "## 第1题\n实验测量记录平均值与相对误差分析，摆长结果如下：\n$$g = \\frac{4\\pi^2 L}{T^2}$$",
        "render_hint": {"mode": "freeform", "template_asset": None, "paper": "A4"},
        "review": {"human_confirmed": True, "confirmed_at": "2026-12-03T12:00:00+08:00"},
        "provenance": {"producer": "coursehub", "source_item_ids": ["test:1"]},
    }
    (pkt_dir / "packet.json").write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    out_pdf = tmp_path / "out.pdf"
    summary = packet_consumer.render_assignment_packet(
        pkt_dir,
        out_pdf,
        fonts_dir=FONTS_DIR,
        allow_draft=False,
    )
    assert out_pdf.is_file()
    assert summary["body_font"] == "maoken"
    assert summary["math_font"] == "chenyuluoyan"
    assert summary["overflow_check"]["missing_unique"] == []


def test_resolve_fonts_picks_recommended_custom_zh_before_chenyuluoyan(tmp_path: Path) -> None:
    """即使没有 maoken，只要存在其他完整简体字风，也不应误把 chenyuluoyan 作为正文默认字风。"""
    staged = tmp_path / "fonts"
    staged.mkdir()
    if (FONTS_DIR / "ChenYuluoyan-2.0-Thin.ttf").is_file():
        shutil.copy2(FONTS_DIR / "ChenYuluoyan-2.0-Thin.ttf", staged / "ChenYuluoyan-2.0-Thin.ttf")
    else:
        pytest.skip("缺少 ChenYuluoyan 测试样本")

    # 用 maoken 改名模拟自定义全覆盖简体字体（非 catalog canonical id，文件名排在 Chen 之后）
    if not (FONTS_DIR / "MaokenYingBiKaiShuJ_0.20.ttf").is_file():
        pytest.skip("缺少 Maoken 测试样本")
    shutil.copy2(FONTS_DIR / "MaokenYingBiKaiShuJ_0.20.ttf", staged / "ZCustomHanzi.ttf")

    installed = font_registry.list_installed_fonts(staged)
    assert any(item["id"] == "ZCustomHanzi.ttf" and item["recommended_for_body"] for item in installed)
    _, body, math = packet_consumer.resolve_fonts(staged, None, None)
    assert body == "ZCustomHanzi.ttf"
    assert math == "chenyuluoyan"
