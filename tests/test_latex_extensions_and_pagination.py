"""理工 LaTeX 扩展（cases/aligned/vec/nroot/lim）、三线表与超页智能续页测试。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
import reportlab

from inkdraft_core import font_registry, freeform_renderer
from inkdraft_core.latex_parser import LatexParseError, parse_latex_math
from inkdraft_core.math_nodes import math_strings, normalize_math
from inkdraft_core.schemas import FreeformLayoutOptions, RenderOptions


def _load_test_ink(tmp_path: Path):
    local_fonts = Path(__file__).resolve().parents[1] / "fonts"
    if (local_fonts / "MaokenYingBiKaiShuJ_0.20.ttf").is_file() and (local_fonts / "ChenYuluoyan-2.0-Thin.ttf").is_file():
        return font_registry.load_studio_ink(
            "MaokenYingBiKaiShuJ_0.20.ttf",
            "ChenYuluoyan-2.0-Thin.ttf",
            local_fonts,
        )
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    shutil.copy2(vera, fonts_dir / "Vera.ttf")
    return font_registry.load_studio_ink("Vera.ttf", None, fonts_dir)


def test_extended_latex_ast_and_strings():
    assert parse_latex_math(r"\vec{v}+\overrightarrow{AB}") == [
        {"op": "vec", "args": ["v"]},
        "+",
        {"op": "vec", "args": ["AB"]},
    ]
    assert parse_latex_math(r"\sqrt[3]{x^2+1}") == {
        "op": "nroot",
        "args": ["3", [{"op": "sup", "args": ["x", "2"]}, "+1"]],
    }
    lim_ast = parse_latex_math(r"\lim_{x\to 0}\frac{\sin x}{x}=1")
    assert lim_ast == [
        {"op": "lim", "args": ["x→0", {"op": "frac", "args": ["sinx", "x"]}]},
        "=1",
    ]
    assert parse_latex_math(r"\lim_{n\to\infty}") == {"op": "lim", "args": ["n→∞", None]}
    assert parse_latex_math(r"\lim") == "lim"

    cases_ast = parse_latex_math(r"f(x)=\begin{cases}x^2, & x\ge 0\\ -x, & x<0\end{cases}")
    assert normalize_math(cases_ast)[1][0] == "cases"
    assert "".join(math_strings(lim_ast)).startswith("lim")

    aligned_ast = parse_latex_math(r"\begin{aligned}a &= b + c \\ &= d\end{aligned}")
    assert aligned_ast == {"op": "aligned", "args": [[["a", "=b+c"], ["", "=d"]]]}

    with pytest.raises(LatexParseError, match="最多两列"):
        parse_latex_math(r"\begin{cases}1&2&3\end{cases}")


def test_render_extended_math_and_three_line_tables(tmp_path: Path):
    ink = _load_test_ink(tmp_path)
    opts = RenderOptions(seed=20261203).model_dump()
    md = r"""# 姓名：测试生  学号：20260001

## 1. 理工公式综合渲染
已知矢量 $\vec{F} = m\vec{a}$，以及分段函数与对齐推导：
$$f(x) = \begin{cases} \sqrt[3]{x^2 + 1}, & x \ge 0 \\ \lim_{t \to 0}\frac{\sin t}{t}, & x < 0 \end{cases}$$
$$\begin{aligned} I_n &= \int_{0}^{1} x^n e^{-x} dx \\ &= 1 - n I_{n-1} \end{aligned}$$

| 组次 | 摆长 $l$ (m) | 周期 $T$ (s) | 误差 $|\Delta T|$ |
| :--- | :---: | :---: | ---: |
| 1 | 0.800 | 1.795 | 0.002 |
| 2 | 1.000 | 2.006 | 0.001 |

\begin{tabular}{l c r}
\toprule
物理量 & 公式表达 & 实测值 \\
\midrule
重力加速度 & $g = \frac{4\pi^2 l}{T^2}$ & 9.80 \\
相对误差 & $\frac{\Delta g}{g}$ & 0.5\% \\
\bottomrule
\end{tabular}
"""
    pdf_bytes, res = freeform_renderer.render_freeform_pdf(md, ink, opts, FreeformLayoutOptions().model_dump())
    assert res["preflight"]["page_count"] >= 1
    assert res["audit"]["problem_count"] == 1
    kinds = {item["kind"] for item in res["audit"]["items"]}
    assert "table" in kinds and "display" in kinds
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert doc.page_count == res["preflight"]["page_count"]


def test_long_table_auto_continuation_and_overflow_warnings(tmp_path: Path):
    ink = _load_test_ink(tmp_path)
    opts = RenderOptions(seed=20261203).model_dump()
    rows = "\n".join(f"| {i} | ${i * 0.1:.1f}$ | {1.4 + i * 0.02:.3f} | 正常 |" for i in range(1, 42))
    md = (
        "# 学号：20260002\n\n"
        "## 1. 长实验数据三线表跨页续表\n"
        "下表为连续 41 组测得数据，自动按页边界重复表头并补底线：\n\n"
        "| 序号 | 摆长 $l$ | 周期 $T$ | 状态 |\n"
        "| :---: | :---: | :---: | :---: |\n"
        + rows
    )
    pdf_bytes, res = freeform_renderer.render_freeform_pdf(md, ink, opts, FreeformLayoutOptions().model_dump())
    preflight = res["preflight"]
    assert preflight["page_count"] >= 2
    statuses = [w["status"] for w in preflight["overflow_warnings"]]
    assert "PAGE_CONTINUATION" in statuses
    table_items = [item for item in res["audit"]["items"] if item["kind"] == "table"]
    assert len(table_items) >= 2
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert doc.page_count == preflight["page_count"]


def test_tall_formula_auto_scale_and_cli_overflow_warnings(tmp_path: Path):
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    shutil.copy2(vera, fonts_dir / "Vera.ttf")

    tall_rows = r" \\ ".join(f"y_{i} &= x_{i} + \\frac{{{i}}}{{2}}" for i in range(1, 12))
    md_file = tmp_path / "tall.md"
    # 使用超小页面高度触发单行超高公式自动缩放，或超长段落触发自动续页
    md_file.write_text(
        "## P1\n" + "\n".join(f"Step {i}: $x_{i} = {i}$." for i in range(1, 55)) + "\n",
        encoding="utf-8",
    )
    out_pdf = tmp_path / "out.pdf"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "inkdraft_core.cli",
            "--json",
            "render",
            "--input",
            str(md_file),
            "--out",
            str(out_pdf),
            "--fonts-dir",
            str(fonts_dir),
            "--style",
            "Vera.ttf",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    envelope = json.loads(proc.stdout)
    assert envelope["status"] == "ok"
    assert envelope["data"]["page_count"] >= 2
    assert "overflow_warnings" in envelope["data"]["overflow_check"]
    assert any(w["status"] == "PAGE_CONTINUATION" for w in envelope["data"]["overflow_check"]["overflow_warnings"])

    # 验证单块超高公式自动等比缩放（不抛 ValueError，返回 AUTO_SCALED 告警）
    ink = font_registry.load_studio_ink("Vera.ttf", None, fonts_dir)
    opts = RenderOptions(seed=1).model_dump()
    tall_rows = r" \\ ".join(f"y_{i} &= \\frac{{\\frac{{x_{i}}}{{2}}}}{{\\frac{{3}}{{4}}}}" for i in range(1, 13))
    tall_md = f"## Tall\n$$\\begin{{aligned}}{tall_rows}\\end{{aligned}}$$\n"
    layout = FreeformLayoutOptions(text_size_pt=22.0, math_size_pt=22.0, leading_pt=28.0, margin_top_pt=56.0, margin_bottom_pt=56.0).model_dump()
    _, res2 = freeform_renderer.render_freeform_pdf(tall_md, ink, opts, layout)
    assert res2["preflight"]["page_count"] >= 1
    assert any(w["status"] == "AUTO_SCALED" for w in res2["preflight"]["overflow_warnings"])
