"""公开工作室的解析、字体隔离、排版和 PDF 端到端验收。"""

import hashlib
import io
import json
import re
import tempfile
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from urllib.request import Request

import numpy as np
import pymupdf
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from handwritten_lab.math_nodes import normalize_math
from studio_app.backend import font_registry as fonts
from studio_app.backend import freeform_renderer as freeform
from studio_app.backend import paper_realism as paper
from studio_app.backend import rhythm_renderer as render
from studio_app.backend.ai_normalizer import normalize_ai_markdown
from studio_app.backend.latex_parser import (
    LatexParseError, compile_region_content, parse_latex_math, parse_mixed_text, validate_latex_snippet,
)
from studio_app.backend.sample_pack import build_sample_pack


def op(name, *args):
    return {"op": name, "args": list(args)}


def test_web_latex_commands_and_wrappers():
    symbols = ("therefore because implies iff longrightarrow longleftarrow mapsto mid parallel perp angle triangle "
               "land lor neg emptyset varnothing ast star vert lvert rvert colon dots ldots cdots vdots").split()
    assert parse_latex_math(" ".join("\\" + name for name in symbols)) == "∴∵⇒⇔→←→|∥⊥∠△∧∨¬∅∅**|||:…………"
    assert parse_latex_math(r"\displaystyle\boldsymbol{\boxed{\operatorname{Var}(x)}}") == "Var(x)"
    assert parse_latex_math(r"\sum\limits_{i=0}^n i") == op("sum", "i=0", "n", "i")
    for command in ("text", "mbox", "hbox", "textbf", "textit"):
        assert parse_latex_math("\\" + command + "{a b}") == "a b"
    assert parse_latex_math(r"\vec{x}") == op("vec", "x")
    assert parse_latex_math(r"\begin{vmatrix}1&2\\3&4\end{vmatrix}") == op("abs", op("matrix", [["1","2"],["3","4"]]))
    assert normalize_math(parse_latex_math(r"\begin{aligned}a&=1\\&=b\end{aligned}"))[0] == "aligned"


def test_normalize_ai_web_answer():
    source = r"""### 第1题
> **证明**：\(x^2\)
---
#### 小结
  - *由此* __可得__ 2 * 3
\[
\begin{aligned} a &= \boxed{\frac{1}{2}} \label{a}\\
  &= b \nonumber \tag{2}\end{aligned}
\]
$$f(x)=\begin{cases}x & x>0\\0 & x=0\end{cases}$$"""
    result = normalize_ai_markdown("```markdown\r\n" + source + "\r\n```")
    clean = result["markdown"]
    assert clean.startswith("## 第1题\n证明：$x^2$\n小结\n  由此 可得 2 * 3")
    assert result["stats"]["delimiters_converted"] == result["stats"]["environments_expanded"] == 2
    assert result["changes"] and not result["warnings"]
    [problem] = freeform.compile_freeform_markdown(clean)["problems"]
    rows = [b["raw"] for b in problem["blocks"] if b["kind"] == "math"]
    assert rows == [r"a = \frac{1}{2}", "= b", r"f(x)=x \quad  x>0", r"f(x)=0 \quad  x=0"]
    assert normalize_ai_markdown(clean)["changed"] is False


def test_normalize_plain_math_and_protected_text():
    plain = "1/2、3/4、x/y、(x+1)/(x-1)、a/(b+1)、√(x+1)、√9、√x、x^2、e^(-x)"
    expected = (r"$\frac{1}{2}$、$\frac{3}{4}$、$\frac{x}{y}$、$\frac{x+1}{x-1}$、"
                r"$\frac{a}{b+1}$、$\sqrt{x+1}$、$\sqrt{9}$、$\sqrt{x}$、$x^2$、$e^{-x}$")
    protected = (r"2026/12/02 12/02 2026/12 https://a.com/b/c http://a.co/1/2 a/b/c 10 m/s km/h "
                 r"rad/s kg/m mol/L g/cm N/m J/K 是/否 男/女 word^2 \\(x\\) $1/2 **a**$ $$x^2$$")
    source = plain + "\n" + protected
    assert normalize_ai_markdown(source)["markdown"] == source
    result = normalize_ai_markdown(source, auto_convert_plain_math=True)
    assert result["markdown"] == expected + "\n" + protected
    assert result["stats"]["plain_math_converted"] == 10
    for fragment in ("$未闭合 **原文**", r"\[x"):
        result = normalize_ai_markdown(fragment)
        assert result["markdown"] == fragment and result["warnings"]
    with pytest.raises(ValueError):
        normalize_ai_markdown("x" * 200001)


@pytest.mark.parametrize(("source", "expected"), [
    (r"\frac{\tfrac{1}{x}}{\dfrac{a}{b}}", op("frac", op("frac", "1", "x"), op("frac", "a", "b"))),
    (r"\sqrt{x}", op("sqrt", "x")),
    ("a_i", op("sub", "a", "i")), ("x^2", op("sup", "x", "2")),
    ("x_{i+1}^{2}", op("sup", op("sub", "x", "i+1"), "2")),
    ("x^2_i", op("sup", op("sub", "x", "i"), "2")),
    ("|x|", op("abs", "x")), (r"\left|x\right|", op("abs", "x")), (r"\abs{x}", op("abs", "x")),
    (r"\hat{\bar{x}}", op("hat", op("bar", "x"))),
    (r"\overline{\widehat{x}}", op("bar", op("hat", "x"))),
    (r"\sum_{i=1}^{n} x_i", op("sum", "i=1", "n", op("sub", "x", "i"))),
    (r"\int^1_0 f(x)dx+c", [op("int", "0", "1", "f(x)dx"), "+c"]),
    (r"\prod^n a_i=b", [op("prod", None, "n", op("sub", "a", "i")), "=b"]),
    (r"\sum_{i}", op("sum", "i", None, None)), (r"\int", op("int", None, None, None)),
    (r"\prod x", op("prod", None, None, "x")), (r"\sum_{i=1}^n", op("sum", "i=1", "n", None)),
    (r"|\int f(x+y)dx|", op("abs", op("int", None, None, "f(x+y)dx"))),
    (r"\left.\frac{a}{b}\right|_0", op("sub", [op("frac", "a", "b"), "|"], "0")),
    (r"\left\{x\right\}+\left[y\right]", "{x}+[y]"),
    (r"\text{速度 v}\mathrm{m}\mathbf{N}\mathit{i}", "速度 vmNi"),
    (r"\mathrm{m^2}", op("sup", "m", "2")),
    (r"\mathbf{x_{\mathrm{i}}}", op("sub", "x", "i")),
    (r"\mathit{\frac{a}{b}}", op("frac", "a", "b")),
    (r"\text{m^2}", "m^2"),
    (r"\alpha\Omega\varphi\vartheta\varrho\leq\neq\approx\Rightarrow\infty", "αΩϕϑϱ≤≠≈⇒∞"),
    (r"\sin x\,\cos y\!\quad\log z", "sinx cosy logz"),
])
def test_math_tree(source, expected):
    ast = parse_latex_math(source)
    assert ast == expected
    assert normalize_math(json.loads(json.dumps(ast))) == normalize_math(expected)


@pytest.mark.parametrize("env", ["pmatrix", "bmatrix", "matrix"])
def test_matrix(env):
    source = r"\begin{ENV} 1 & \frac{x_i}{2} \\ 0 & \sqrt{y} \end{ENV}".replace("ENV", env)
    ast = parse_latex_math(source)
    assert ast == op("matrix", [["1", op("frac", op("sub", "x", "i"), "2")], ["0", op("sqrt", "y")]])
    assert normalize_math(ast)[0] == "matrix"


@pytest.mark.parametrize(("source", "offset", "message"), [
    ("x+\n{a", 3, "未闭合"), ("a+|x", 2, "绝对值"), (r"x^2^3", 3, "重复上标"),
    (r"\sum_i_i", 6, "重复下标"), (r"\unknown", 0, "未知命令"), (r"\frac{}{x}", 6, "不能为空"),
    (r"\sqrt[]{x}", 6, "根指数"), (r"\begin{matrix}a&\end{matrix}", 16, "单元格"),
    (r"\begin{matrix}a", 0, "未闭合"), (r"\begin{matrix}a&b\\c\end{matrix}", 20, "列数"),
])
def test_math_error_position(source, offset, message):
    with pytest.raises(LatexParseError) as caught:
        parse_latex_math(source, line_offset=7, col_offset=4)
    error = caught.value
    row = source[:offset].count("\n")
    assert (error.offset, error.line, error.column) == (
        offset, 7 + row, offset - source.rfind("\n", 0, offset) + (0 if row else 3))
    assert error.snippet == source.splitlines()[row]
    assert message in error.to_dict()["message"]


def test_all_symbol_families_and_spacing():
    names = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau "
             "upsilon phi chi psi omega varepsilon varphi vartheta varrho Gamma Delta Theta Lambda Xi Pi Sigma "
             "Phi Psi Omega pm mp times div cdot le leq ge geq neq ne approx equiv sim propto infty partial nabla "
             "in notin subset subseteq cup cap to rightarrow leftarrow Rightarrow Leftrightarrow forall exists "
             "circ degree ldots cdots dots prime").split()
    assert all(len(normalize_math(parse_latex_math("\\" + name))) == 1 for name in names)
    functions = "sin cos tan cot sec csc arcsin arccos arctan ln log exp lim max min sup inf det arg".split()
    assert all(parse_latex_math("\\" + name) == name for name in functions)
    assert parse_latex_math(r"a\,b\;c\:d\!e\ f\quad g\qquad h") == "a b c de f g  h"


def test_matrix_limits():
    row = "&".join("12345678")
    valid = r"\begin{matrix}" + r"\\".join([row] * 8) + r"\end{matrix}"
    assert len(normalize_math(parse_latex_math(valid))[1]) == 8
    for cells in (row + "&9", r"\\".join(["x"] * 9)):
        with pytest.raises(LatexParseError, match="最多八"):
            parse_latex_math(r"\begin{matrix}" + cells + r"\end{matrix}")


@pytest.mark.parametrize(("source", "kind", "line", "col"), [
    ("正文\n甲 $x", "text", 2, 3), ("第一行\n$$a", "text", 2, 1),
    ("一\n例 $x+\n\\错$。", "text", 3, 1), ("\n  $$ \\bad $$", "math", 2, 6),
])
def test_editor_errors(source, kind, line, col):
    result = validate_latex_snippet(source, kind)
    assert not result["valid"] and result["has_math"]
    [error] = result["errors"]
    assert (error["line"], error["column"]) == (line, col)
    assert error["snippet"] == source.splitlines()[line - 1]
    assert source[error["offset"]] in "$\\"
    assert re.search("[一-龥]", error["message"])


def test_mixed_round_trip_and_regions():
    source = "费用\\$5，周期 $T_i$。\n\n$$a=b$$\n完"
    parts = parse_mixed_text(source)
    assert [p["kind"] for p in parts] == [
        "text", "inline_math", "text", "newline", "newline", "display_math", "newline", "text"]
    assert "".join(p["raw"] for p in parts) == source
    assert parts[0]["text"] == "费用$5，周期 "
    assert (parts[5]["line"], parts[5]["column"]) == (3, 1)
    assert all(normalize_math(p["math"]) for p in parts if "math" in p)
    assert compile_region_content(source)["handwritten_lab_block"] == {"text": source}
    assert compile_region_content("付\\$5\n元")["handwritten_lab_block"] == {"text": "付$5\n元"}
    for outer in ("", "$", "$$"):
        code = "\n " + outer + r"\sqrt{x}" + outer + " "
        block = compile_region_content(code, "math")
        assert block == dict(kind="math", raw_text=code, math=op("sqrt", "x"),
                             handwritten_lab_block={"math": op("sqrt", "x")})
    assert validate_latex_snippet(None)["errors"]


def test_crlf_segments_and_error_offsets():
    assert [(s["kind"], s["raw"], s["line"], s["column"]) for s in parse_mixed_text("a\r\nb")] == [
        ("text", "a", 1, 1), ("newline", "\r\n", 1, 2), ("text", "b", 2, 1)]
    source = "a\r\nb $x^2^3$\r\nc"
    [error] = validate_latex_snippet(source)["errors"]
    assert (error["offset"], error["line"], error["column"], error["snippet"]) == (9, 2, 7, "b $x^2^3$")


@pytest.mark.parametrize("raw", ["", " \t\r\n", "$$", "$$$$", "$ $", "$$  $$"])
def test_blank_math_region_and_empty_delimiters(raw):
    result = validate_latex_snippet(raw, "math")
    assert result["valid"] == (not raw.strip())
    if result["valid"]:
        assert result["ast"] is None and not result["errors"]
        assert compile_region_content(raw, "math")["handwritten_lab_block"] == {"math": ""}


@pytest.fixture(scope="module")
def directory():
    """使用继承父目录权限的独立目录，以兼容 Windows 的受限进程。"""
    folder = Path(tempfile.gettempdir()) / ("inkdraft-test-" + uuid.uuid4().hex)
    folder.mkdir(mode=0o755)
    try:
        yield folder
    finally:
        for file in folder.iterdir():
            file.unlink()
        folder.rmdir()


def test_catalog_and_doctor(directory):
    assert [r["id"] for r in fonts.OPEN_FONT_CATALOG] == [
        "maoken", "yisuhuasha", "yshiwritten", "yisulouhen", "jason8p", "jason2max",
        "jason9p", "yozai", "longcang", "zhiyongdatong", "slidexiaxing", "liujianmaocao",
        "zhimangxing", "baocanmou", "lxgwwenkaigb", "chenyuluoyan", "reenie", "gochi",
    ]
    for row in fonts.list_catalog_with_status(directory):
        assert re.fullmatch("[a-f0-9]{64}", row["sha256"])
        assert row["license"] == "SIL OFL 1.1" and row["bytes"] > 0
        assert row["url"].startswith(("https://github.com/", "https://raw.githubusercontent.com/"))
        assert row["display_name"] and row["style_tag"]
        assert set(row["default_profile"]) == {"internal_em", "tilt_deg", "pen_em", "reference_height_em"}
    from handwritten_lab.math_weight import dependency

    dependencies = fonts.doctor_fonts(directory)["dependencies"]
    try:
        dependency()
        optional_available = True
    except (ImportError, ValueError):
        optional_available = False
    assert dependencies.pop("pyclipper") == optional_available
    assert all(dependencies.values())


@pytest.mark.parametrize("name", ["a.exe", "../a.ttf", r"..\a.otf", "/a.ttf", "C:a.ttf", "nul.ttf", "a.ttf:x.otf"])
def test_unsafe_font_name(directory, name):
    with pytest.raises(ValueError, match="文件名"):
        fonts.upload_user_font(name, b"abc", directory)
    with pytest.raises(ValueError):
        fonts.delete_user_font(name, directory)


def _tiny_font(family="Studio Test"):
    """构造仅含一个三角形的合法测试字源。"""
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "a"])
    fb.setupCharacterMap({97: "a"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((400, 700))
    pen.lineTo((600, 0))
    pen.closePath()
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "a": pen.glyph()})
    fb.setupHorizontalMetrics({g: (650, 0) for g in (".notdef", "a")})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable(dict(familyName=family, styleName="Regular"))
    fb.setupOS2()
    fb.setupPost()
    stream = io.BytesIO()
    fb.save(stream)
    return stream.getvalue()


def test_custom_install_and_corruption(directory):
    info = fonts.upload_user_font("测试.otf", _tiny_font(), directory)
    assert info["family"] == "Studio Test" and info["source"] == "custom" and not info["verified_hash"]
    with pytest.raises(ValueError, match="损坏"):
        fonts.upload_user_font("测试.otf", b"corrupt", directory)
    assert info in fonts.list_installed_fonts(directory)
    [health] = fonts.doctor_fonts(directory, info["id"], "a字")["fonts"]
    assert health["sha256"] == info["sha256"] and health["missing_chars"] == ["字"]
    assert health["chinese"]["total"] == 120 and health["ascii"]["total"] == 62
    assert fonts.delete_user_font(info["id"], directory)
    assert not fonts.delete_user_font(info["id"], directory)


def test_corrupt_download_preserves_installed_file(directory, monkeypatch):
    entry = fonts.OPEN_FONT_CATALOG[-1]
    path = directory / entry["filename"]
    original = _tiny_font()
    path.write_bytes(original)

    class Response(io.BytesIO):
        def geturl(self):
            return entry["url"]

    class Opener:
        def open(self, url, timeout):
            assert url == entry["url"] and timeout == 60
            return Response(b"x" * entry["bytes"])

    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(directory))
    monkeypatch.setattr(fonts, "build_opener", lambda handler: Opener())
    try:
        with pytest.raises(ValueError, match="冲突"):
            fonts.download_catalog_font("gochi", directory)
        assert path.read_bytes() == original
        assert not fonts.doctor_fonts(directory, "gochi")["fonts"][0]["healthy"]
        path.unlink()
        with pytest.raises(ValueError, match="SHA-256"):
            fonts.download_catalog_font("gochi", directory)
        assert not path.exists()
        path.write_bytes(b"")
        assert next(row for row in fonts.list_catalog_with_status(directory) if row["id"] == "gochi")["filename_conflict"]
        assert not fonts.doctor_fonts(directory, "gochi")["fonts"][0]["healthy"]
    finally:
        path.unlink()


@pytest.mark.parametrize("url", ["http://github.com/font", "https://github.com.example/font"])
def test_redirect_origin(url):
    with pytest.raises(ValueError, match="HTTPS"):
        fonts._CatalogRedirect().redirect_request(None, None, 302, "", {}, url)


def test_official_release_asset_redirect():
    url = "https://release-assets.githubusercontent.com/github-production-release-asset/font.ttf"
    req = Request(fonts.OPEN_FONT_CATALOG[0]["url"])
    redirected = fonts._CatalogRedirect().redirect_request(req, None, 302, "", {}, url)
    assert redirected.full_url == url


@pytest.mark.parametrize("same_digest", [False, True])
def test_catalog_download_rechecks_concurrent_upload(directory, monkeypatch, same_digest):
    official = _tiny_font("Catalog Triangle")
    entry = dict(fonts.OPEN_FONT_CATALOG[-1], id="triangle", filename="catalog-race.ttf",
                 bytes=len(official), sha256=hashlib.sha256(official).hexdigest())
    monkeypatch.setattr(fonts, "OPEN_FONT_CATALOG", [entry])
    monkeypatch.setitem(fonts._BY_ID, entry["id"], entry)
    monkeypatch.setitem(fonts._BY_HASH, entry["sha256"], entry)
    monkeypatch.delenv("INKDRAFT_OFL_MIRROR_DIRS", raising=False)
    reading, finish = Event(), Event()

    class Response(io.BytesIO):
        def geturl(self):
            return entry["url"]

        def read(self, size):
            reading.set()
            assert finish.wait(5)
            return super().read(size)

    class Opener:
        def open(self, url, timeout):
            return Response(official)

    monkeypatch.setattr(fonts, "build_opener", lambda handler: Opener())
    path = directory / entry["filename"]
    data = official if same_digest else _tiny_font("User Triangle")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            download = pool.submit(fonts.download_catalog_font, entry["id"], directory)
            try:
                assert reading.wait(5)
                winner = fonts.upload_user_font(path.name, data, directory)
                stamp = fonts._stamp(path)
            finally:
                finish.set()
            if same_digest:
                assert download.result(timeout=5) == winner
            else:
                with pytest.raises(ValueError, match="同名.*冲突"):
                    download.result(timeout=5)
        assert path.read_bytes() == data and fonts._stamp(path) == stamp
        catalog = fonts.list_catalog_with_status(directory)[0]
        assert catalog["installed"] is same_digest and catalog["filename_conflict"] is not same_digest
        diagnosis = fonts.doctor_fonts(directory, entry["id"])["fonts"][0]
        assert diagnosis["healthy"] is same_digest
        if not same_digest:
            assert "摘要不符" in diagnosis["error"]
        assert fonts.doctor_fonts(directory, path.name)["fonts"][0]["healthy"]
    finally:
        path.unlink(missing_ok=True)


@pytest.mark.parametrize("diagnose", [False, True])
def test_font_snapshot_is_readable_during_delete(directory, monkeypatch, diagnose):
    filename = "snapshot.ttf"
    (directory / filename).write_bytes(_tiny_font())
    parsing, resume = Event(), Event()
    inspect = fonts._inspect

    def inspect_snapshot(data):
        parsing.set()
        assert resume.wait(5)
        return inspect(data)

    monkeypatch.setattr(fonts, "_inspect", inspect_snapshot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if diagnose:
            reader = pool.submit(fonts.doctor_fonts, directory, filename)
        else:
            reader = pool.submit(fonts.list_installed_fonts, directory)
        try:
            assert parsing.wait(5)
            assert pool.submit(fonts.delete_user_font, filename, directory).result(timeout=3)
        finally:
            resume.set()
        result = reader.result(timeout=5)
        rows = result["fonts"] if diagnose else result
        assert any(row["filename"] == filename and row["family"] == "Studio Test" for row in rows)


def test_sample_template():
    pack = build_sample_pack()
    cfg, raw = pack["template"], pack["pdf_bytes"]
    assert hashlib.sha256(raw).hexdigest() == cfg["source_sha256"]
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        assert len(doc) == 2
        text = "".join(page.get_text() for page in doc)
        assert all(phrase in text for phrase in ("单摆周期与重力加速度测定", "实验台号", "实测数据区请手填"))
        assert all(tuple(p.rect)[2:] == pytest.approx((595.276, 841.89), abs=.01) for p in doc)
    assert not any(word in text + str(pack["contents"]) for word in ("大学", "学院", "提交人"))
    assert render.validate_template_config(cfg, raw)["valid"]
    cfg["regions"].clear()
    assert len(build_sample_pack()["template"]["regions"]) == 3


@pytest.fixture(scope="module")
def ink(directory):
    body_entry = fonts.OPEN_FONT_CATALOG[0]
    math_entry = next(r for r in fonts.OPEN_FONT_CATALOG if r["id"] == "chenyuluoyan")
    mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    for entry in (body_entry, math_entry):
        candidate = mirror / entry["filename"]
        if not candidate.is_file() or hashlib.sha256(candidate.read_bytes()).hexdigest() != entry["sha256"]:
            pytest.skip(f"本机没有已核验的 {entry['family']} 镜像")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
        body_info = fonts.download_catalog_font("maoken", directory)
        math_info = fonts.download_catalog_font("chenyuluoyan", directory)
    assert body_info["verified_hash"] and (directory / body_info["filename"]).stat().st_size == body_entry["bytes"]
    assert math_info["verified_hash"] and (directory / math_info["filename"]).stat().st_size == math_entry["bytes"]
    provider = fonts.load_studio_ink("maoken", "chenyuluoyan", directory)
    assert fonts.load_studio_ink("maoken", "chenyuluoyan", directory) is provider
    return provider


def test_sample_render_and_exports(ink):
    pack = build_sample_pack()
    args = pack["pdf_bytes"], pack["template"], pack["contents"], ink, {}
    report = render.preflight_document(*args)
    assert report["ok"] and not report["missing_unique"]
    assert all(r["line_count"] and r["ink_bounds_pt"] and r["status"] == "OK" for r in report["regions"])
    output, audit = render.render_document_pdf(*args, allow_preview_fallback=False)
    assert audit["preflight"] == report and audit["outside_region_max_delta"] <= 3
    with pymupdf.open(stream=args[0]) as src, pymupdf.open(stream=output) as out:
        for p, q in zip(src, out):
            assert p.get_text() == q.get_text() and p.rect == q.rect
            assert len(q.get_drawings()) > len(p.get_drawings())
            assert all(src.xref_stream(x) == out.xref_stream(x) for x in p.get_contents())
        for region in pack["template"]["protected_regions"]:
            page, rect = region["page"] - 1, region["rect"]
            assert src[page].get_pixmap(clip=rect).samples == out[page].get_pixmap(clip=rect).samples
    with zipfile.ZipFile(io.BytesIO(render.export_pdf_pages_png_zip(output, 72))) as archive:
        assert archive.namelist() == ["page_01.png", "page_02.png"]
        assert archive.read("page_02.png") == render.render_pdf_page_png(output, 2, 72)
        assert archive.read("page_01.png").startswith(b"\x89PNG")
    with pytest.raises(ValueError, match="页码"):
        render.render_pdf_page_png(output, 0)


def test_web_symbols_reach_both_renderers(ink):
    formula = (r"$\therefore\because\implies\iff\emptyset\perp\angle\triangle"
               r"\land\lor\neg\parallel\longrightarrow\longleftarrow\cdots∗∼$")
    assert render.preflight_document(*_one(formula, ink), {})["ok"]
    assert freeform.preflight_freeform(formula, ink, {})["ok"]
    assert freeform.preflight_freeform("$\U0010fffd$", ink, {})["missing_unique"] == ["\U0010fffd"]


def _has_verified_local_mirror(row: dict) -> bool:
    assets = Path(__file__).resolve().parents[1] / "assets"
    for candidate in assets.glob("*/" + row["filename"]):
        if candidate.is_file() and candidate.stat().st_size == row["bytes"]:
            if hashlib.sha256(candidate.read_bytes()).hexdigest() == row["sha256"]:
                return True
    return False


_LOCAL_CATALOG_MIRRORS = [row["id"] for row in fonts.OPEN_FONT_CATALOG if _has_verified_local_mirror(row)]


@pytest.mark.parametrize("font_id", _LOCAL_CATALOG_MIRRORS or ["maoken"])
def test_web_symbols_with_only_one_catalog_font(directory, monkeypatch, font_id):
    row = next(row for row in fonts.OPEN_FONT_CATALOG if row["id"] == font_id)
    assets = Path(__file__).resolve().parents[1] / "assets"
    mirror = next((p.parent for p in assets.glob("*/" + row["filename"])), None)
    if mirror is None:
        pytest.skip("本机缺少该目录字体镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
    folder = directory / "single"
    try:
        fonts.download_catalog_font(font_id, folder)
        ink = fonts.load_studio_ink(font_id, None, folder)
        formula = r"$\therefore\because\implies\iff\varnothing\perp\angle\triangle\land\lor\neg\parallel←→⋯∗∼$"
        assert not render.preflight_document(*_one(formula, ink), {})["missing_unique"]
        assert not freeform.preflight_freeform(formula, ink, {})["missing_unique"]
    finally:
        fonts.delete_user_font(font_id, folder)
        folder.rmdir()


def test_sample_with_separate_math_font(directory, monkeypatch):
    mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    entries = [row for row in fonts.OPEN_FONT_CATALOG if row["id"] in {"maoken", "chenyuluoyan"}]
    if not all((mirror / row["filename"]).is_file() and
               hashlib.sha256((mirror / row["filename"]).read_bytes()).hexdigest() == row["sha256"]
               for row in entries):
        pytest.skip("本机没有已核验的猫啃与辰宇镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
    for row in entries:
        fonts.download_catalog_font(row["id"], directory)
    ink = fonts.load_studio_ink("maoken", "chenyuluoyan", directory)
    assert ink.math_ink.profile["source_id"] == "chen-legible"
    records = ink.run("17−", 12, 10, math_mode=True).records
    assert [r["outline_edit"]["operation"] for r in records[:2]] == ["stem-only-upright", "flat-extended-top"]
    assert records[-1]["source"] == "shared-pen"
    pack = build_sample_pack()
    _, audit = render.render_document_pdf(pack["pdf_bytes"], pack["template"], pack["contents"], ink, {},
                                         allow_preview_fallback=False)
    assert audit["preflight"]["ok"] and audit["outside_region_max_delta"] == 0


def _one(text, ink, *, rect=(24, 22, 275, 215), kind="text"):
    with pymupdf.open() as doc:
        doc.new_page(width=300, height=240)
        pdf = doc.tobytes(no_new_id=True)
    return pdf, dict(page_count=1, regions=[dict(id="r", page=1, rect=list(rect), kind=kind, size_pt=12)]), {"r": text}, ink


@pytest.fixture(scope="module")
def tiny_ink(directory):
    fonts.upload_user_font("triangle.ttf", _tiny_font(), directory)
    return fonts.load_studio_ink("triangle.ttf", None, directory)


@pytest.mark.parametrize(("source", "line"), [
    (" \n", 1), ("# 姓名", 1), ("##", 1), ("a\n$a", 2), ("a\n$$a", 2),
    (r"\boxed{a{b}", 1), (r"\boxed{\underline{a}}", 1),
    ("a\n" + "a" * (freeform.MAX_LINE_CHARS + 1), 2),
    ("\n".join(["## a"] * (freeform.MAX_PROBLEMS + 1)), freeform.MAX_PROBLEMS + 1),
])
def test_freeform_compile_boundaries(source, line):
    with pytest.raises(freeform.FreeformCompileError) as caught:
        freeform.compile_freeform_markdown(source)
    assert caught.value.line == line


def test_freeform_delimiters_annotations_and_positions():
    source = "a\\$1\n" + r"\boxed{a{b}\$\}}" + "\n$$a$$ b\n$$\na\n$$ c"
    [problem] = freeform.compile_freeform_markdown(source)["problems"]
    blocks = problem["blocks"]
    assert [b["kind"] for b in blocks] == ["rich", "rich", "math", "rich", "math", "rich"]
    assert blocks[0]["segments"][0]["text"] == "a$1"
    assert blocks[1]["segments"] == [dict(kind="text", text="a{b}$}", mark="circle")]
    assert blocks[-1]["segments"][0]["text"].strip() == "c"
    with pytest.raises(freeform.FreeformCompileError) as caught:
        freeform.compile_freeform_markdown("$$\na+\n \\unknown\n$$")
    assert (caught.value.line, caught.value.column) == (3, 2)


def test_freeform_pagination_budget_and_strict_clipping(tiny_ink, monkeypatch):
    wrapped = ("a " * 600 + "\n") * 4
    report = freeform.preflight_freeform(wrapped, tiny_ink, {}, {"leading_pt": 42})
    assert report["ok"] and report["page_count"] >= 2
    monkeypatch.setattr(freeform, "MAX_PAGES", 1)
    with pytest.raises(ValueError, match="超过 1 页"):
        freeform.render_freeform_pdf(wrapped, tiny_ink, {}, {"leading_pt": 42})
    monkeypatch.undo()
    with pytest.raises(freeform.FreeformRenderError) as caught:
        freeform.render_freeform_pdf("$$" + "a" * 200 + "$$", tiny_ink, {}, allow_preview_fallback=False)
    assert caught.value.preflight["issues"][0]["status"] == "CLIPPED"
    with pytest.raises(ValueError, match="身份栏超过"):
        freeform.preflight_freeform("# " + "a" * 200 + "\na", tiny_ink, {})


def test_freeform_dense_math_does_not_retain_request_state(tiny_ink, monkeypatch):
    original = tiny_ink.profile, tiny_ink.math_ink.profile
    monkeypatch.setattr(tiny_ink, "_fraction_rule_trace", ["prior"], raising=False)
    original_box = freeform.math_box

    def render_then_interrupt(node, ink, *args, **kwargs):
        original_box(node, ink, *args, **kwargs)
        assert ink._fraction_rule_trace and ink._fraction_rule_trace != ["prior"]
        raise RuntimeError("interrupted")

    monkeypatch.setattr(freeform, "math_box", render_then_interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        freeform.preflight_freeform(r"$\frac{a}{a}$", tiny_ink, {})
    assert tiny_ink.profile is original[0] and tiny_ink.math_ink.profile is original[1]
    assert tiny_ink._fraction_rule_trace == ["prior"]
    assert not hasattr(tiny_ink, "_math_optics_trace")


@pytest.mark.parametrize("changes", [
    {"dpi": 0}, {"dpi": True}, {"page_index": 0}, {"width_px": 0},
    {"width_px": paper._MAX_REALISM_PIXELS + 1}, {"leading_pt": float("inf")},
    {"header_height_pt": float("nan")}, {"top_margin_pt": -1e30},
])
def test_paper_rejects_invalid_geometry_before_allocation(changes):
    with pytest.raises(ValueError):
        paper.generate_paper_background(**({"width_px": 10, "height_px": 10, "paper": "lined-paper"} | changes))


def test_paper_white_black_page_numbers_and_raster_budgets(monkeypatch):
    with pymupdf.open() as doc:
        doc.new_page(width=72, height=72)
        page = doc.new_page(width=72, height=72)
        page.draw_rect(page.rect, color=None, fill=(0, 0, 0))
        pdf = doc.tobytes()
    args = dict(paper="white-paper", imaging="desk-photo", dpi=72)
    white = paper.render_realism_page_rgb(pdf, 1, **args)
    black = paper.render_realism_page_rgb(pdf, 2, **args)
    assert white.shape == black.shape == (72, 72, 3)
    assert white.dtype == black.dtype == np.uint8 and white.mean() > 200 and black.mean() < 30
    assert np.array_equal(white, paper.render_realism_page_rgb(pdf, 1, **args))
    for page in (0, -1, 3, True):
        with pytest.raises(ValueError, match="页码"):
            paper.render_realism_page_rgb(pdf, page, **args)
    monkeypatch.setattr(paper, "_MAX_REALISM_PIXELS", 72 * 72 - 1)
    with pytest.raises(ValueError, match="单页"):
        paper.render_realism_page_rgb(pdf, 1, **args)
    monkeypatch.setattr(paper, "_MAX_ZIP_PIXELS", 2 * 72 * 72 - 1)
    for export in (paper.render_realism_pdf, paper.export_realism_png_zip):
        with pytest.raises(ValueError, match="总像素预算"):
            export(pdf, **args)


@pytest.mark.parametrize("opaque,field_bottom,blocked", [(True, 155, True), (False, 155, False), (True, 125, False)])
def test_widget_visibility_of_region_ink(tiny_ink, opaque, field_bottom, blocked):
    pdf, cfg, contents, _ = _one("a\na", tiny_ink, rect=(30, 113, 230, 195))
    cfg["regions"].extend([dict(id="visible", page=1, rect=[35, 170, 180, 220]),
                           dict(id="blank", page=1, rect=[30, 113, 230, 195])])
    contents.update(visible="a", blank="")
    with pymupdf.open(stream=pdf) as doc:
        page = doc[0]
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "Answer"
        widget.rect = pymupdf.Rect(20, 100, 250, field_bottom)
        widget.fill_color = (1, 1, 1) if opaque else None
        page.add_widget(widget)
        pdf = doc.tobytes()

    args = pdf, cfg, contents, tiny_ink, {}
    output, audit = render.render_document_pdf(*args)
    assert audit["preview"] is blocked
    assert audit["occluded_regions"] == (["r"] if blocked else [])
    inside = audit["pages"][0]["inside_max_delta"]
    assert set(inside) == {"r", "visible"} and inside["visible"] > 0
    assert (inside["r"] == 0) is blocked
    with pymupdf.open(stream=pdf) as src, pymupdf.open(stream=output) as out:
        clip = pymupdf.Rect(28, 105, 180, 152)
        def pixels(doc, annots):
            return doc[0].get_pixmap(clip=clip, annots=annots).samples
        assert pixels(src, False) != pixels(out, False)  # 控件下方确有新笔迹。
        assert (pixels(src, True) == pixels(out, True)) is blocked
    if blocked:
        with pytest.raises(render.RenderError, match="r.*不透明表单域.*遮挡") as caught:
            render.render_document_pdf(*args, allow_preview_fallback=False)
        assert caught.value.preflight == audit["preflight"]
        assert caught.value.preflight["error_count"] == 1
        assert [r["status"] for r in caught.value.preflight["regions"]] == ["OCCLUDED", "OK", "OK"]
    else:
        _, strict = render.render_document_pdf(*args, allow_preview_fallback=False)
        assert strict["preflight"]["ok"]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_userunit_rotated_offset_boxes_place_ink_inside_region(tiny_ink, rotation):
    rect = pymupdf.Rect(35.25, 65.5, 165.75, 111.5)
    pdf, cfg, content, _ = _one("aaa", tiny_ink, rect=rect)
    with pymupdf.open(stream=pdf) as doc:
        page = doc[0]
        page.draw_line((10, 120), (270, 120))
        doc.xref_set_key(page.xref, "MediaBox", "[17 29 317 269]")
        doc.xref_set_key(page.xref, "CropBox", "[32 42 300 250]")
        doc.xref_set_key(page.xref, "UserUnit", "2")
        page.set_rotation(rotation)
        pdf = doc.tobytes()
    output, _ = render.render_document_pdf(pdf, cfg, content, tiny_ink, {}, allow_preview_fallback=False)
    zoom = pymupdf.Matrix(2, 2)
    with pymupdf.open(stream=pdf) as src, pymupdf.open(stream=output) as out:
        assert src[0].rect == out[0].rect and out[0].rotation == rotation
        before, after = (d[0].get_pixmap(matrix=zoom) for d in (src, out))
        old, new = (np.asarray(p.samples_mv).reshape(p.height, p.width, 3) for p in (before, after))
        delta = np.subtract(old, new, dtype=np.int16)
        x0, y0, x1, y1 = (rect * zoom).irect
        assert np.count_nonzero(delta[y0:y1, x0:x1, 0] > 64) > 20
        delta[y0:y1, x0:x1] = 0
        assert np.abs(delta).max() <= 3


def test_rhythm_and_strikes(ink):
    args = _one("一二三四五六七八九十。\n记录小球的周期，每组测量三次。", ink)
    plain, base = render.render_document_pdf(*args, {})
    for style in ("diagonal", "double_line"):
        opts = dict(seed=9, strikethrough=dict(enabled=True, style=style, rate=.12, max_per_region=2))
        first, audit = render.render_document_pdf(*args, opts, allow_preview_fallback=False)
        assert 1 <= audit["preflight"]["regions"][0]["strikethrough_count"] <= 2
        assert render.render_document_pdf(*args, opts)[0] == first != plain
        assert first != render.render_document_pdf(*args, dict(opts, seed=10))[0]
        assert audit["outside_region_max_delta"] == 0
    opts = dict(naturalness=0, strikethrough=dict(enabled=True))
    zero, audit = render.render_document_pdf(*args, opts)
    assert audit["preflight"]["regions"][0]["strikethrough_count"] == 0
    assert zero == render.render_document_pdf(*args, dict(opts, seed=12, rhythm=dict(enabled=False)))[0]
    assert not base["preflight"]["regions"][0]["strikethrough_count"]
    assert plain != render.render_document_pdf(*args, dict(rhythm=dict(enabled=False)))[0]
    rare = dict(seed=9, strikethrough=dict(enabled=True, rate=1e-9, max_per_region=2))
    assert sum(r["strikethrough_count"] for r in render.preflight_document(*args, rare)["regions"]) == 0


@pytest.mark.parametrize("body_only", [True, False])
def test_layout_reuses_raw_cache_and_isolates_traces(tiny_ink, monkeypatch, body_only):
    if body_only:
        monkeypatch.setattr(tiny_ink, "math_ink", None)
    args = _one(r"a $\frac{a}{a}$", tiny_ink)
    first = render.preflight_document(*args, {})
    before = tiny_ink.raw.cache_info()
    assert render.preflight_document(*args, {}) == first and first["ok"]
    after = tiny_ink.raw.cache_info()
    assert after.misses == before.misses and after.hits > before.hits
    assert "_fraction_rule_trace" not in vars(tiny_ink)
    if body_only:
        assert tiny_ink.math_ink is None


def test_audit_rasterizes_only_overlaid_page_in_strips(tiny_ink, monkeypatch):
    pdf, cfg, contents, _ = _one("a", tiny_ink)
    with pymupdf.open(stream=pdf) as doc:
        doc.new_page().insert_text((40, 100), "Untouched page")
        pdf = doc.tobytes(deflate=True)
    cfg["page_count"] = 2
    pages, clips = [], []
    displaylist, pixmap = pymupdf.Page.get_displaylist, pymupdf.DisplayList.get_pixmap

    def track_page(page, *args, **kwargs):
        pages.append(page.number)
        return displaylist(page, *args, **kwargs)

    def track_strip(display, *, clip, **kwargs):
        clips.append(clip)
        return pixmap(display, clip=clip, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_displaylist", track_page)
    monkeypatch.setattr(pymupdf.DisplayList, "get_pixmap", track_strip)
    output, audit = render.render_document_pdf(pdf, cfg, contents, tiny_ink, {})
    assert pages == [0, 0] and len(clips) >= 4 and all(c.height < 240 for c in clips)
    assert audit["pages"][1]["original_content_streams_preserved"]
    with pymupdf.open(stream=pdf) as src, pymupdf.open(stream=output) as out:
        [xref] = src[1].get_contents()
        assert out[1].get_contents() == [xref] and src.xref_stream_raw(xref) == out.xref_stream_raw(xref)


def test_invalid_region_and_protection(ink):
    pdf, cfg, content, _ = _one("记录", ink)
    cfg["protected_regions"] = [dict(id="guard", page=1, rect=[40, 40, 80, 70])]
    report = render.preflight_document(pdf, cfg, content, ink, {})
    assert report["regions"][0]["status"] == "INTERSECTS_PROTECTED"
    assert render.render_document_pdf(pdf, cfg, content, ink, {})[0] == pdf
    cfg["protected_regions"][0]["id"] = "r"
    assert not render.validate_template_config(cfg, pdf)["ok"]
    cfg["regions"][0]["rect"][0] = -1
    cfg.pop("protected_regions")
    assert render.preflight_document(pdf, cfg, content, ink, {})["regions"][0]["status"] == "INVALID_REGION"


def test_preview_reports_all_regions_and_clips_ink(ink):
    pdf, cfg, content, _ = _one(r"$$\frac{123456789}{x}$$", ink, rect=(22, 22, 42, 70))
    cfg["regions"] += [dict(id="missing", page=1, rect=[45, 90, 175, 186]),
                       dict(id="bad", page=1, rect=[30, 90, 42, 120])]
    content.update(missing="这个字\U0010fffd", bad="$x^2^3$")
    out, audit = render.render_document_pdf(pdf, cfg, content, ink, {})
    report = audit["preflight"]
    assert [r["status"] for r in report["regions"]] == ["OVERFLOW", "MISSING_GLYPHS", "LATEX_ERROR"]
    assert report["regions"][0]["overflow_pt"]["right"] > 0
    assert report["missing_unique"] == ["\U0010fffd"]
    assert report["regions"][2]["latex_errors"][0]["column"] == 5
    assert report["error_count"] == 3 and not report["ok"] and out != pdf
    assert audit["outside_region_max_delta"] == 0 and audit["preview"]
    with pytest.raises(render.RenderError) as caught:
        render.render_document_pdf(pdf, cfg, content, ink, {}, allow_preview_fallback=False)
    assert caught.value.preflight == report


@pytest.mark.parametrize("options", [
    dict(seed=True), dict(preset="other"), dict(ink_color="other"), dict(naturalness=float("nan")),
    dict(rhythm=dict(lean_corr=.981)), dict(rhythm=dict(letter_spacing_em=-.161)),
    dict(strikethrough=dict(max_per_region=True)), dict(strikethrough=dict(rate=.251)),
    dict(naturalness=2.01), dict(strikethrough=dict(max_per_region=9)),
    dict(strikethrough=dict(enabled=1)),
])
def test_invalid_render_options(ink, options):
    with pytest.raises(ValueError):
        render.preflight_document(*_one("字", ink), options)


def test_rotated_crop_alignment(ink):
    pdf, cfg, content, _ = _one("左上角", ink, rect=(30, 22, 150, 80))
    with pymupdf.open(stream=pdf) as doc:
        doc[0].set_cropbox(pymupdf.Rect(15, 13, 290, 230))
        doc[0].set_rotation(90)
        pdf = doc.tobytes()
    out, audit = render.render_document_pdf(pdf, cfg, content, ink, {"preset": "print", "ink_color": "ink-navy"})
    assert audit["outside_region_max_delta"] == 0
    with pymupdf.open(stream=out) as doc:
        samples = np.frombuffer(doc[0].get_pixmap().samples, np.uint8).reshape(-1, 3)
        assert np.any((samples[:, 0] < 50) & (samples[:, 2] > samples[:, 0]))
