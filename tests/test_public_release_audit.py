"""验证公开清单、独立字体文件排除、失败回滚和隔离后的真实工作室接口。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import zipfile
import zipimport
from pathlib import Path
from uuid import uuid4

import pytest

from scripts import build_public_release as release


ROOT = Path(__file__).resolve().parents[1]
SCREENSHOTS = {
    "before-after-comparison.png", "freeform-homework-comparison.png", "studio-designer.png",
    "studio-handwriting-preview.png", "studio-preview-split.png",
}
ENGINE = set("""
    __init__ __main__ coverage engine glyph_edits large_operators math_nodes math_optics math_punctuation
    math_strokes math_weight matrix_layout matrix_rhythm native_absolute native_hat native_root pen_bracket
    pen_effects region_layout semantic_spacing source_audit style_loader template
""".split())
CORE_MODULES = set("""
    __init__ ai_normalizer byok_client cli contracts coverage engine font_onboard font_registry freeform_renderer glyph_edits
    glyph_patch hand_chart large_operators latex_parser legacy_cli math_extensions math_nodes math_optics math_punctuation math_strokes
    math_weight matrix_layout matrix_rhythm native_absolute native_hat native_root overlay packet_consumer
    paper_geometry paper_library paper_realism paper_scan pen_bracket pen_effects project_store prompt_renderer region_layout rhythm_renderer sample_pack schemas
    semantic_spacing source_audit strikethrough style_loader table_layout template workspace_store
""".split())
BACKEND = {"__init__.py", "ai_normalizer.py", "app.py", "strikethrough.py", "font_registry.py", "freeform_renderer.py", "latex_parser.py",
           "paper_library.py", "paper_realism.py", "rhythm_renderer.py", "sample_pack.py", "schemas.py", "workspace_store.py"}
FRONTEND_PACKAGES = {"react", "react-dom", "scheduler", "lucide-react"}
TERMS_FILE = "maintainer_redflag_terms.json"


@pytest.fixture(scope="module")
def workspace():
    path = Path(tempfile.gettempdir()).resolve() / ("inkdraft-audit-" + uuid4().hex)
    path.mkdir(mode=0o755 if os.name == "nt" else 0o700)
    try:
        yield path
    finally:
        shutil.rmtree(path)


@pytest.fixture(scope="module")
def public(workspace):
    destination = workspace / "delivery" / "inkdraft-studio"
    release.build_public_release(destination, require_frontend_dist=True, overwrite=True)
    return destination


@pytest.mark.parametrize("private_local", [False, True], ids=["tracked-files", "private-local-file"])
def test_frozen_baseline(private_local):
    path = ROOT / "docs/FROZEN_BASELINE_SHA256.json"
    if not path.exists() and not (ROOT / "docs/README_PUBLIC.md").exists() and (ROOT / "THIRD_PARTY_NOTICES.md").is_file():
        pytest.skip("公开源码包没有维护仓的冻结基线")
    baseline = json.loads(path.read_text(encoding="utf-8"))
    assert baseline["file_count"] == len(baseline["files"]) == 81
    files = {name: digest for name, digest in baseline["files"].items()
             if name.startswith("local/") == private_local}
    linked = (ROOT / ".git").is_file()
    checkout = linked or os.environ.get("GITHUB_ACTIONS") == "true"
    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args])

    if linked:
        first = git("worktree", "list", "--porcelain", "-z").split(b"\0", 1)[0].decode("utf-8")
        primary = Path(first.removeprefix("worktree "))
        for name, digest in files.items():
            assert hashlib.sha256((primary / name).read_bytes()).hexdigest() == digest, name

    mismatches = []
    for name, digest in files.items():
        file = ROOT / name
        if private_local and checkout and not file.exists() and not git("ls-tree", "HEAD", "--", name):
            if linked:  # 上面已对共享维护仓的私有原件完成逐字节核验。
                continue
            pytest.skip(f"CI 检出不含未跟踪的维护仓私有文件 {name}")
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() == digest:
            continue
        # Git 可将维护仓的 CRLF 文本检出为 LF。仅接受 Git 的实际检出字节，且还原行尾后须匹配冻结摘要。
        if checkout and git("cat-file", "--filters", f"HEAD:{name}") == data:
            lf = data.replace(b"\r\n", b"\n")
            if digest in (hashlib.sha256(lf).hexdigest(), hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()):
                continue
        mismatches.append(name)
    assert not mismatches, mismatches


def test_real_release(public):
    audit = release.scan_public_tree(public)
    parent = public.parent
    manifest = json.loads((parent / "release-manifest.json").read_text(encoding="utf-8"))
    assert (parent / "PUBLISH_GUIDE.md").is_file()
    assert audit["ok"] and audit["violations"] == []
    assert manifest["files"] == audit["files"]
    assert manifest["file_count"] == len(audit["files"])
    if (ROOT / ".git").exists() and shutil.which("git"):
        expected_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        assert manifest["git_commit"] == expected_commit
        assert manifest["git_ref"] and manifest["git_ref"] != "unknown"
        assert isinstance(manifest["git_dirty"], bool)
    else:
        assert all(manifest[field] == "unknown" for field in ("git_commit", "git_ref", "git_dirty"))
    archive = parent / (public.name + ".zip")
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == manifest["archive_sha256"]
    with zipfile.ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {public.name + "/" + path for path in audit["files"]}
        assert all(Path(name).name != TERMS_FILE for name in bundle.namelist())
        for path, digest in audit["files"].items():
            assert hashlib.sha256(bundle.read(public.name + "/" + path)).hexdigest() == digest
    assert not list(public.rglob(TERMS_FILE))
    assert {p.name for p in (public / "inkdraft_core").iterdir()} == (
        {m + ".py" for m in CORE_MODULES} | {"native_math_defaults.json", "pen_paths_public.json"}
    )
    assert {p.name for p in (public / "handwritten_lab").iterdir()} == {m + ".py" for m in ENGINE}
    assert {p.name for p in (public / "studio_app/backend").iterdir()} == BACKEND
    assert (public / "LICENSE").is_file() and (public / "pyproject.toml").is_file()
    assert (public / "licenses/fonts/OFL.txt").is_file()
    assert (public / "studio_app/desktop_shell.py").is_file()
    assert (public / "skills/inkdraft/SKILL.md").is_file()
    assert (public / "contracts/contracts.lock.json").is_file()
    assert (public / "tests/golden/manifest.json").is_file()
    assert (public / "tests/test_paper_library.py").is_file()
    assert (public / "tests/test_paper_scan.py").is_file()
    assert not any(Path(name).suffix.lower() in {".ttf", ".otf", ".woff", ".woff2", ".ttc"} for name in audit["files"])
    assert (public / "studio_app/frontend/dist/index.html").is_file()
    assert SCREENSHOTS == {path.name for path in (public / "docs/screenshots").iterdir()}
    assert {p.name for p in (public / "examples").iterdir()} == {
        "sample_pendulum_lab_report.pdf", "template.json", "content_studio.json", "README.md"}
    defaults = (public / "inkdraft_core/native_math_defaults.json").read_text(encoding="utf-8")
    assert "-local" not in defaults
    data = json.loads(defaults)
    assert set(data) == {"version", "sources"}
    assert {row["id"] for row in data["sources"]} == {
        "chen-native", "chen-legible-curved", "chen-legible", "maoken-native", "reenie-archived"}
    for row in data["sources"]:
        assert set(row) == {"id", "label", "status", "sha256", "font_path", "shared_symbols", "profile"}
        profile = row["profile"]
        fields = {"internal_em", "tilt_deg", "pen_em", "reference_height_em", "rule_em", "rule_min_pt"}
        if row["id"].startswith("chen-legible"):
            fields.add("glyph_edits")
            edits = profile["glyph_edits"]
            assert set(edits) == {"1", "7"}
            assert set(edits["1"]) == {"id", "operation"}
            geometry = {"extension_factor"} if row["id"].endswith("curved") else {"bar_thickness_font_units", "left_extension_font_units"}
            assert set(edits["7"]) == {"id", "operation"} | geometry
        if row["id"] == "reenie-archived":
            fields.add("glyph_scale")
            assert set(profile["glyph_scale"]) == {"f"}
        assert set(profile) == fields
    assert {p.relative_to(public / "licenses/frontend").as_posix() for p in (public / "licenses/frontend").rglob("*")
            if p.is_file()} == {name + "/LICENSE" for name in FRONTEND_PACKAGES}
    for name in FRONTEND_PACKAGES:
        source = ROOT / "studio_app/frontend/node_modules" / name / "LICENSE"
        if not source.is_file():
            source = ROOT / "licenses/frontend" / name / "LICENSE"
        license_text = (public / "licenses/frontend" / name / "LICENSE").read_bytes()
        assert b"copyright" in license_text.lower() and license_text == source.read_bytes()
    sample = public / release.SAMPLE_PDF
    template = json.loads((sample.parent / "template.json").read_text(encoding="utf-8"))
    assert template["source_sha256"] == hashlib.sha256(sample.read_bytes()).hexdigest()


def test_private_terms_absent_from_zip_code(public):
    terms_file = ROOT / "scripts" / TERMS_FILE
    if not terms_file.is_file():
        pytest.skip("维护仓额外词表仅在源仓核验")
    assert release.scan_public_tree(public, extra_terms_file=terms_file)["violations"] == []
    words = json.loads(terms_file.read_text(encoding="utf-8"))
    archive = public.with_suffix(".zip")
    loader = zipimport.zipimporter(str(archive / public.name / "scripts"))
    code = loader.get_code("build_public_release")
    module = types.ModuleType("archived_builder")
    module.__file__ = loader.get_filename("build_public_release")
    exec(code, vars(module))

    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, bytes):
            yield value.decode("utf-8", errors="ignore")
        elif isinstance(value, types.CodeType):
            yield from strings(value.co_consts)
        elif isinstance(value, re.Pattern):
            yield from strings(value.pattern)
        elif isinstance(value, dict):
            yield from strings(tuple(value.items()))
        elif isinstance(value, (tuple, list, set, frozenset)):
            for child in value:
                yield from strings(child)

    # 编译常量包含 Python 折叠后的拼接字符串。检查模块运行后生成的容器与表达式。
    values = [code, module._restricted_terms(None), *(v for k, v in vars(module).items() if not k.startswith("__"))]
    assert all(word.casefold() not in text.casefold() for text in strings(values) for word in words)


def test_offline_isolated_studio(public, workspace):
    # 隔离启动时仅补回已安装的第三方包目录，明确断言每个项目模块都来自交付目录。
    libraries = [p for p in sys.path if Path(p).name in {"site-packages", "dist-packages"}]
    probe = r'''
import contextlib, importlib, io, json, runpy, socket, sys, zipfile
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(root), *json.loads(sys.argv[2])]
connect = socket.socket.connect
def offline(sock, address):
    if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):
        raise AssertionError("离线烟测触发了外部网络连接")
    return connect(sock, address)
socket.socket.connect = offline
from fastapi.testclient import TestClient
import pymupdf, reportlab
from fontTools.ttLib import TTFont
from scripts.build_public_release import validate_frontend_dist
for name in ("inkdraft_core.engine", "inkdraft_core.cli", "inkdraft_core.packet_consumer",
             "inkdraft_core.hand_chart", "inkdraft_core.glyph_patch",
             "handwritten_lab.engine", "handwritten_lab.math_optics", "handwritten_lab.math_nodes",
             "studio_app.backend.ai_normalizer", "studio_app.backend.strikethrough",
             "studio_app.backend.freeform_renderer", "studio_app.backend.paper_realism",
             "studio_app.backend.paper_library",
             "studio_app.backend.app"):
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve().is_relative_to(root)
assert importlib.import_module("studio_app.backend.paper_library") is importlib.import_module("inkdraft_core.paper_library")
with TestClient(module.app) as client:
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["has_frontend_dist"] is True
    home = client.get("/")
    assert home.status_code == 200 and home.content == (root / "studio_app/frontend/dist/index.html").read_bytes()
    assets = validate_frontend_dist(root / "studio_app/frontend/dist")
    media = set()
    for url in assets:
        response = client.get(url)
        assert response.status_code == 200 and response.content, url
        media.add(response.headers["content-type"].split(";")[0])
    assert "text/css" in media and media & {"text/javascript", "application/javascript"}
    sample = client.post("/api/sample/load")
    assert sample.status_code == 200 and sample.json()["page_count"] == 2
    formula = client.post("/api/latex/validate", json={"raw_text": r"\frac{x}{2}", "region_kind": "math"})
    assert formula.status_code == 200 and formula.json()["valid"]
    fonts = client.get("/api/fonts")
    assert fonts.status_code == 200 and len(fonts.json()["catalog"]) == 18 and not fonts.json()["installed"]
    font = (Path(reportlab.__file__).parent / "fonts/Vera.ttf").read_bytes()
    upload = client.post("/api/fonts/upload?filename=check.ttf", content=font,
                         headers={"content-type": "application/octet-stream"})
    assert upload.status_code == 200, upload.text
    contents = dict(r_purpose="Period", r_formula=r"\frac{a}{2}", r_procedure="Record T.")
    doc = sample.json()
    payload = dict(doc_id=doc["doc_id"], template=doc["template"], contents=contents, body_font_id=upload.json()["id"])
    preflight = client.post("/api/preflight", json=payload)
    assert preflight.status_code == 200 and preflight.json()["ok"], preflight.text
    render = client.post("/api/render", json=payload)
    assert render.status_code == 200 and render.json()["audit"]["outside_region_max_delta"] <= 3, render.text
    preview = client.get("/api/renders/" + render.json()["render_id"] + "/pages/1.png")
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    pdf_response = client.post("/api/export/pdf", json=payload)
    assert pdf_response.status_code == 200
    with pymupdf.open(stream=pdf_response.content, filetype="pdf") as rendered:
        assert len(rendered) == 2
        assert all(page.get_drawings() for page in rendered)
    pages = client.post("/api/export/png-zip?dpi=96", json=payload)
    assert pages.status_code == 200
    with zipfile.ZipFile(io.BytesIO(pages.content)) as bundle:
        assert len(bundle.namelist()) == 2 and all(bundle.read(n).startswith(b"\x89PNG") for n in bundle.namelist())

    # Build a temporary upload from the installed PDF library. Its CJK font maps
    # the circumflex only at U+005E; the sample's hat uses the same outline at U+0302.
    sample = client.get("/api/freeform/sample")
    assert sample.status_code == 200 and sample.json()["markdown"]
    assert sample.json()["ai_prompt_template"]
    norm = client.post("/api/freeform/normalize", json={"raw_text": "**abc**"})
    assert norm.is_success and norm.json()["markdown"] == "abc"
    buffer = io.BytesIO()
    with TTFont(io.BytesIO(pymupdf.Font("cjk").buffer)) as face:
        for table in face["cmap"].tables:
            if table.isUnicode() and 94 in table.cmap:
                table.cmap.setdefault(0x0302, table.cmap[94])
        face.save(buffer)
    upload = client.post("/api/fonts/upload?filename=sample-cjk.ttf", content=buffer.getvalue(),
                         headers={"content-type": "application/octet-stream"})
    assert upload.status_code == 200, upload.text
    homework = dict(markdown=sample.json()["markdown"], body_font_id=upload.json()["id"], allow_draft=False,
                    realism={"paper": "lined-paper", "imaging": "clean-scan"})
    preview = client.post("/api/freeform/render", json=homework)
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert result["preflight"]["ok"] and result["audit"]["problem_count"] == 3
    export = client.post("/api/freeform/export/pdf?dpi=96", json={**homework, "layer": "realism"})
    assert export.status_code == 200, export.text
    with pymupdf.open(stream=export.content, filetype="pdf") as rendered:
        assert len(rendered) == result["page_count"] >= 1
        assert all(page.get_images() for page in rendered)
    assert client.delete("/api/fonts/sample-cjk.ttf").status_code == 200
def cli(*args, status=0, error=None):
    sys.argv = ["handwritten_lab", *map(str, args)]
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        try:
            runpy.run_module("handwritten_lab", run_name="__main__")
        except SystemExit as exc:
            assert exc.code == status, (exc.code, output.getvalue(), errors.getvalue())
    if error:
        assert error in errors.getvalue(), errors.getvalue()
    return json.loads(output.getvalue()) if output.getvalue() else None
assert [f["id"] for f in cli("styles")["installed"]] == ["check.ttf"]
examples = root / "examples"
content = Path.cwd() / "cli-content.json"
content.write_text(json.dumps(contents), encoding="utf-8")
options = ["--style", "check.ttf", "--content", content, "--config", examples / "template.json"]
assert cli("check", *options)["missing_unique_count"] == 0
template_pdf = examples / "sample_pendulum_lab_report.pdf"
options += ["--template", template_pdf]
assert cli("check-layout", *options)["ok"]
original = template_pdf.read_bytes()
cli("render", *options, "--output", template_pdf, status=2, error="原始 PDF")
assert template_pdf.read_bytes() == original
pdf = Path.cwd() / "result.pdf"
assert cli("render", *options, "--output", pdf)["outside_region_max_delta"] == 0
assert pdf.read_bytes().startswith(b"%PDF-")
previous = pdf.read_bytes()
cli("render", *options, "--output", pdf, status=2, error="已存在")
assert pdf.read_bytes() == previous
config = Path.cwd() / "colliding-regions.json"
config.write_text(json.dumps({"regions": [{"id":"q/0","kind":"math"}]}), encoding="utf-8")
content.write_text(json.dumps({"q": "龘", "q/0": "x"}), encoding="utf-8")
collision = cli("check", "--style", "check.ttf", "--config", config, "--content", content, status=2)
assert collision["missing_text"] == "龘" and len(collision["blocks"]) == 2
'''
    result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", probe,
                             str(public), json.dumps(libraries)], cwd=workspace, timeout=60,
                            env={**os.environ, "INKDRAFT_FONTS_DIR": str(workspace / "empty-fonts")},
                            capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def extra_terms(workspace):
    path = workspace / "fixture-terms.json"
    path.write_text(json.dumps(["FixtureAccount912", "虚构课号甲乙", "FixtureTypeface"]), encoding="utf-8")
    return path


@pytest.mark.parametrize(("relative", "payload"), [
    ("unlisted.TTF", b"font"),
    ("private_" + "tools/x.py", b"pass"),
    ("trace.txt", ("C:" + "\\Users\\" + "builder\\temp").encode()),
    ("note.md", b"FixtureAccount912"),
    ("font-name.txt", "FIXTUREtypeface".encode("utf-16")),
    ("examples/extra.pdf", b"%PDF-1.7"),
    ("legacy_" + "c045.py", b"pass"),
    ("backend.py", ("from private_" + "tools import example").encode()),
    ("docs/class.json", json.dumps({"class": "虚构课号甲乙"}).encode()),
    ("nested/" + TERMS_FILE, b"[]"),
    ("nested/MODEL.OnNx", b"model"),
    ("nested/.env", b"X=1"),
    ("renamed.bin", b"wOF2" + bytes(20)),
    ("renamed.txt", b"OTTO" + bytes(20)),
    ("renamed.dat", b"\x00\x01\x00\x00" + bytes(20)),
])
def test_injected_red_flag(workspace, extra_terms, relative, payload):
    tree = workspace / uuid4().hex
    path = tree / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    with pytest.raises(release.RedFlagAuditError):
        release.scan_public_tree(tree, extra_terms_file=extra_terms)


def test_failure_preserves_every_delivery(public, workspace, extra_terms):
    parent = public.parent
    names = (public.name + ".zip", "release-manifest.json", "PUBLISH_GUIDE.md")
    previous = {name: (parent / name).read_bytes() for name in names}
    with pytest.raises(FileExistsError):
        release.build_public_release(public)
    shots = workspace / "injected-screenshots"
    shutil.copytree(ROOT / "docs/screenshots", shots)
    from PIL import Image, PngImagePlugin

    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "FixtureAccount912")
    with Image.open(ROOT / "docs/screenshots/studio-designer.png") as shot:
        shot.save(shots / "studio-designer.png", pnginfo=metadata)
    for target in (public, workspace / "new" / "release"):
        with pytest.raises(release.RedFlagAuditError):
            release.build_public_release(target, overwrite=True, screenshots_dir=shots, extra_terms_file=extra_terms)
    assert {p.name for p in (workspace / "new").iterdir()} == {".inkdraft-release.lock"}
    assert {name: (parent / name).read_bytes() for name in names} == previous
    assert release.scan_public_tree(public)["files"] == json.loads(previous[names[1]])["files"]


def test_replace_failure_restores_previous_files(workspace, monkeypatch):
    parent = workspace / "replace"
    target = parent / "studio"
    target.mkdir(parents=True)
    (target / "old.txt").write_bytes(b"old")
    sidecars = ("studio.zip", "release-manifest.json", "PUBLISH_GUIDE.md")
    for name in sidecars:
        (parent / name).write_bytes(name.encode())
    replace = Path.replace

    def interrupted(source, dest):
        if source.name == sidecars[1] and source.parent.name.startswith(".inkdraft-"):
            raise PermissionError("测试目标被占用")
        return replace(source, dest)

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(PermissionError):
        release.build_public_release(target, overwrite=True)
    assert [p.name for p in target.iterdir()] == ["old.txt"]
    assert (target / "old.txt").read_bytes() == b"old"
    assert all((parent / name).read_bytes() == name.encode() for name in sidecars)


def test_release_lock_recovers_after_process_exit(workspace):
    parent = workspace / "locked"
    parent.mkdir()
    script = ("from pathlib import Path\nimport sys\nfrom scripts import build_public_release as release\n"
              "with release._release_lock(Path(sys.argv[1])):\n"
              "    print('locked', flush=True)\n    sys.stdin.read(1)\n")
    process = subprocess.Popen([sys.executable, "-B", "-c", script, str(parent)], cwd=ROOT,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert process.stdout.readline().strip() == b"locked"
        with pytest.raises(BlockingIOError):
            release.build_public_release(parent / "studio")
    finally:
        process.kill()
        process.communicate(timeout=10)
    assert release.build_public_release(parent / "studio")["file_count"]


def test_rebuild_copies_only_approved_fields_and_files(public, workspace, monkeypatch):
    source = workspace / "extended-source"
    shutil.copytree(public, source)
    monkeypatch.setattr(release, "ROOT", source)
    for folder in ("inkdraft_core", "handwritten_lab", "studio_app/backend", "docs/screenshots"):
        ext = ".png" if folder.endswith("screenshots") else ".py"
        (source / folder / ("future" + ext)).write_bytes(b"unapproved fixture")
    name = "inkdraft_core/native_math_defaults.json"
    original = json.loads((source / name).read_text(encoding="utf-8"))
    extended = json.loads(json.dumps(original))
    def add_fields(obj):
        if isinstance(obj, dict):
            for value in obj.values():
                add_fields(value)
            obj["unapproved"] = "fixture"
        elif isinstance(obj, list):
            for value in obj:
                add_fields(value)
    add_fields(extended)
    (source / name).write_text(json.dumps(extended), encoding="utf-8")
    target = workspace / "allowlist" / "studio"
    release.build_public_release(target, require_frontend_dist=True)
    assert not list(target.rglob("future.*"))
    assert json.loads((target / name).read_text(encoding="utf-8")) == original


def test_frontend_entry_checks_all_local_assets(workspace):
    dist = workspace / "entry"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<link href="//example.invalid/external"><link href="data:,">'
        '<SCRIPT defer SRC="/assets/app.js?v=1"></SCRIPT><link href="./assets/ui%20one.css#theme">', encoding="utf-8")
    (assets / "app.js").write_bytes(b"export {}")
    css = assets / "ui one.css"
    with pytest.raises(ValueError, match="ui%20one.css"):
        release.validate_frontend_dist(dist)
    css.touch()
    with pytest.raises(ValueError, match="ui%20one.css"):
        release.validate_frontend_dist(dist)
    css.write_bytes(b"body{}")
    assert release.validate_frontend_dist(dist) == ["/assets/app.js?v=1", "./assets/ui%20one.css#theme"]
    (assets / "app.js").unlink()
    with pytest.raises(ValueError, match="app.js"):
        release.validate_frontend_dist(dist)


def test_rebuild_from_public_checkout(public, workspace, monkeypatch):
    monkeypatch.setattr(release, "ROOT", public)
    dist = public / "studio_app/frontend/dist"
    parked = workspace / "frontend-dist"
    dist.rename(parked)
    try:
        target = workspace / "rebuilt" / "studio"
        with pytest.raises(FileNotFoundError, match="dist"):
            release.build_public_release(target, require_frontend_dist=True)
        release.build_public_release(target)
        assert not (target / "studio_app/frontend/dist").exists()
    finally:
        parked.rename(dist)


def test_public_packaging_and_docs(public):
    ignore = (public / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert [line for line in ignore if "fonts/" in line] == ["fonts/*", "!fonts/README.md"]
    for rel_str in (*release.GITHUB_FILES, *release.COMMUNITY_DOCS):
        rel = Path(rel_str)
        assert (ROOT / rel).is_file() and (public / rel).read_bytes() == (ROOT / rel).read_bytes()
    for name in release.PACKAGING:
        rel = Path("studio_app/packaging") / name
        assert (ROOT / rel).is_file() and (public / rel).read_bytes() == (ROOT / rel).read_bytes()
    for name in ("README", "THIRD_PARTY_NOTICES"):
        original = ROOT / "docs" / f"{name}_PUBLIC.md"
        if not original.exists():
            original = ROOT / f"{name}.md"
        assert original.read_bytes() == (public / f"{name}.md").read_bytes()
    readme = (public / "README.md").read_text(encoding="utf-8")
    paths = re.findall(r"!\[[^\]]*\]\((docs/screenshots/[^)]+\.png)\)", readme)
    assert {Path(p).name for p in paths} == SCREENSHOTS
    assert all((ROOT / path).is_file() and (public / path).is_file() for path in paths)


def test_repo_agpl_license_and_privacy_baseline():
    """校验当前工作树完整 AGPL-3.0 LICENSE、第三方许可声明与零私用残留。"""
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in license_text
    assert "Version 3, 19 November 2007" in license_text

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "AGPL-3.0" in notices and "PyMuPDF" in notices
    assert "SIL Open Font License 1.1" in notices
    assert "inkdraft_core/font_registry.py" in notices

    terms = release._restricted_terms(None)
    scan_roots = [
        ROOT / "inkdraft_core",
        ROOT / "handwritten_lab",
        ROOT / "contracts",
        ROOT / "docs",
        ROOT / "examples",
        ROOT / "skills",
        ROOT / "tests" / "golden",
    ]
    for folder in scan_roots:
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(ROOT).as_posix()
            release._check_entry(path, path.relative_to(ROOT), terms)
            release._check_contents(path, rel, path.read_bytes(), terms)
    for rel_file in (
        "LICENSE",
        "pyproject.toml",
        "requirements.txt",
        "README.md",
        "THIRD_PARTY_NOTICES.md",
        "fonts/README.md",
        *release.COMMUNITY_DOCS,
        *release.GITHUB_FILES,
    ):
        path = ROOT / rel_file
        release._check_contents(path, rel_file, path.read_bytes(), terms)

    # A-2 移植去私化专项扫描：严禁移植模块残留私用字风名、路径或标定字段
    private_leak_markers = (
        "Xinye-Nian",
        "CoupleOANote",
        "font_trials_",
        "local/custom_fonts",
        "private-handwritten-reference",
        "private-image-overlay",
        "private-pdf-overlay",
        "private_math_calibration",
        "瑞美加",
        "德彪",
    )
    for py_path in sorted((ROOT / "inkdraft_core").glob("*.py")) + sorted((ROOT / "studio_app/backend").glob("*.py")):
        txt = py_path.read_text(encoding="utf-8")
        for marker in private_leak_markers:
            assert marker not in txt, f"{py_path.name} 残留私用标记: {marker}"
