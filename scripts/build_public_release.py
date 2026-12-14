"""按公开清单组装源码，在同一文件系统内审计并替换交付物。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
from html.parser import HTMLParser
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
MODULES = frozenset("""
    __init__ __main__ coverage engine glyph_edits large_operators math_nodes math_optics
    math_punctuation math_strokes math_weight matrix_layout matrix_rhythm native_absolute
    native_hat native_root pen_bracket pen_effects region_layout semantic_spacing
    source_audit style_loader template
""".split())
CORE_ONLY_MODULES = frozenset("""
    ai_normalizer byok_client cli contracts font_onboard font_registry freeform_renderer glyph_patch hand_chart
    latex_parser legacy_cli math_extensions overlay packet_consumer paper_geometry paper_library paper_realism
    paper_scan project_store prompt_renderer rhythm_renderer sample_pack schemas strikethrough table_layout
    workspace_store
""".split())
CORE_MODULES = (MODULES - {"__main__"}) | CORE_ONLY_MODULES
BACKEND_FILES = ("__init__.py", "ai_normalizer.py", "app.py", "strikethrough.py", "font_registry.py", "freeform_renderer.py", "latex_parser.py",
                 "paper_library.py", "paper_realism.py", "rhythm_renderer.py", "sample_pack.py", "schemas.py", "workspace_store.py")
SCREENSHOTS = ("before-after-comparison.png", "freeform-homework-comparison.png", "studio-designer.png",
               "studio-handwriting-preview.png", "studio-preview-split.png")
FRONTEND_PACKAGES = ("react", "react-dom", "scheduler", "lucide-react")
MATH_SOURCES = {
    "chen-native": ("辰宇落雁体原生英数", "native"),
    "chen-legible-curved": ("辰宇落雁体数字修订（弯头）", "variant"),
    "chen-legible": ("辰宇落雁体数字修订（平顶）", "variant"),
    "maoken-native": ("猫啃硬笔楷书原生英数", "native"),
    "reenie-archived": ("Reenie Beanie 历史参数", "archived"),
}
PACKAGING = ("start_studio.bat", "build_windows_exe.ps1", "inkdraft_studio.spec")
GITHUB_FILES = (
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
    ".github/ISSUE_TEMPLATE/bug_report.md",
    ".github/ISSUE_TEMPLATE/feature_request.md",
    ".github/ISSUE_TEMPLATE/config.yml",
)
COMMUNITY_DOCS = ("CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md")
TESTS = (
    "test_studio_api_and_render.py",
    "test_studio_latex_parser.py",
    "test_latex_extensions_and_pagination.py",
    "test_overlay_and_font_onboard.py",
    "test_public_release_audit.py",
    "test_contracts.py",
    "test_packet_structured.py",
    "test_cli.py",
    "test_golden_regression.py",
    "test_default_font_selection.py",
    "test_project_store.py",
    "test_paper_api.py",
    "test_paper_geometry.py",
    "test_paper_library.py",
    "test_paper_scan.py",
    "test_custom_paper_render.py",
    "test_line_snap_layout.py",
    "test_byok_and_prompt.py",
    "test_agent_skill_a3.py",
    "test_desktop_shell.py",
    "test_hand_chart.py",
    "test_glyph_patch.py",
)
SAMPLE_PDF = "examples/sample_pendulum_lab_report.pdf"
PRIVATE_DIR = "private_" + "tools"
OLD_MODULE = "legacy_" + "c045"
TERMS_FILENAME = "maintainer_redflag_terms.json"
# 排除网址和相对路径，只匹配盘符根目录或个人主目录。
MACHINE_PATH = re.compile(r"(?<![\w])[a-z]:[\\/]|(?<![\w/])/(?:home|Users)/[^/\s]+", re.I)
FORBIDDEN_NAMES = {
    "local", "outputs", PRIVATE_DIR, "node_modules", ".git", ".env", "profiles.json",
    "math_profiles.json", "__pycache__", ".pytest_cache", ".venv", TERMS_FILENAME,
}
BINARY_SUFFIXES = set(".ttf .otf .woff .woff2 .ttc .otc .pfb .pfa .npz .pt .pth .ckpt .onnx".split())
ARCHIVE_SUFFIXES = set(".zip .7z .rar .tar .tgz .whl .pyc".split())
FONT_HEADERS = (b"\x00\x01\x00\x00", b"OTTO", b"ttcf", b"wOFF", b"wOF2")
IGNORE = """fonts/*
!fonts/README.md
studio_app/frontend/node_modules/
studio_app/frontend/dist/
public_release/
dist/
build/
__pycache__/
.venv/
.pytest_cache/
"""


class RedFlagAuditError(ValueError):
    """公开树中出现禁止分发的内容。"""


def _restricted_terms(extra_terms_file: Path | None) -> re.Pattern:
    terms = [PRIVATE_DIR, OLD_MODULE]
    default = ROOT / "scripts" / TERMS_FILENAME
    paths = [default] if default.exists() else []
    if extra_terms_file is not None:
        paths.append(Path(extra_terms_file))
    for path in paths:
        extra = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(extra, list) or not all(isinstance(term, str) and term.strip() for term in extra):
            raise ValueError("附加词表须为非空字符串组成的 JSON 数组")
        terms.extend(extra)
    return re.compile("|".join(map(re.escape, dict.fromkeys(terms))), re.IGNORECASE)


def _check_text(value: str, label: str, terms: re.Pattern) -> None:
    if terms.search(value) or MACHINE_PATH.search(value):
        raise RedFlagAuditError(f"{label} 含有受限名称或机器路径")


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _check_entry(path: Path, relative: Path, terms: re.Pattern) -> None:
    name = relative.as_posix()
    _check_text(name, name, terms)
    if _linked(path):
        raise RedFlagAuditError(f"{name} 是链接或目录联接")
    if path.name.casefold() in FORBIDDEN_NAMES or path.name.casefold().startswith(".env."):
        raise RedFlagAuditError(f"{name} 属于禁止分发的路径")
    suffix = path.suffix.lower()
    if suffix in BINARY_SUFFIXES | ARCHIVE_SUFFIXES or (suffix == ".pdf" and name != SAMPLE_PDF):
        raise RedFlagAuditError(f"{name} 的文件类型未获分发许可")


def _check_contents(path: Path, name: str, data: bytes, terms: re.Pattern) -> None:
    if data.startswith(FONT_HEADERS):
        raise RedFlagAuditError(f"{name} 含有字体二进制")
    if data.startswith(b"PK\x03\x04"):
        raise RedFlagAuditError(f"{name} 含有未展开审计的压缩包")
    if data.startswith(b"%PDF-") and name != SAMPLE_PDF:
        raise RedFlagAuditError(f"{name} 含有未列入清单的 PDF")
    if name == SAMPLE_PDF:
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.embfile_count() or any(doc.extract_font(font[0])[-1] for page in doc for font in page.get_fonts()):
                raise RedFlagAuditError(f"{name} 内嵌了附件或字体")
            _check_text("\n".join(page.get_text() for page in doc), name, terms)
            _check_text(str(doc.metadata), name, terms)
    elif path.suffix.lower() == ".png":
        from PIL import Image

        if not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
            raise RedFlagAuditError(f"{name} 的 PNG 结束块缺失或含有附加内容")
        with Image.open(path) as picture:
            if picture.format != "PNG":
                raise RedFlagAuditError(f"{name} 不是 PNG 图片")
            _check_text(str(picture.text), name, terms)
            _check_text(str(dict(picture.getexif())), name, terms)
        # 压缩的像素流不是文本，元数据已在解压后检查。
        return
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        content = data.decode("utf-16")
    elif b"\0" in data[:128] and path.suffix.lower() != ".pdf":
        content = data.decode("utf-16-le", errors="ignore") + "\n" + data.decode("utf-16-be", errors="ignore")
    else:
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            content = data.decode("gb18030", errors="replace")
    _check_text(content, name, terms)
    if path.suffix.lower() == ".json":
        # 解析 JSON 后再检查一遍，覆盖 Unicode 转义等合法表示。
        _check_text(json.dumps(json.loads(content.lstrip("\ufeff")), ensure_ascii=False), name, terms)


def scan_public_tree(target_dir: Path, *, extra_terms_file: Path | None = None) -> dict:
    """检查相对路径、文件实体、图片元数据和示例 PDF，返回逐文件 SHA-256。"""
    return _scan_tree(target_dir, _restricted_terms(extra_terms_file))


def _scan_tree(target_dir: Path, terms: re.Pattern) -> dict:
    root = Path(target_dir)
    if _linked(root) or not root.is_dir():
        raise RedFlagAuditError("扫描目标必须是实体目录")
    files = {}

    def visit(directory: Path) -> None:
        for path in sorted(directory.iterdir()):
            relative = path.relative_to(root)
            name = relative.as_posix()
            _check_entry(path, relative, terms)
            if path.is_dir():
                visit(path)
            elif path.is_file():
                data = path.read_bytes()
                try:
                    _check_contents(path, name, data, terms)
                except (OSError, ValueError, RuntimeError) as exc:
                    if isinstance(exc, RedFlagAuditError):
                        raise
                    raise RedFlagAuditError(f"{name} 无法按声明的格式审计") from exc
                files[name] = hashlib.sha256(data).hexdigest()
            else:
                raise RedFlagAuditError(f"{name} 不是普通文件")

    visit(root)
    return {"ok": True, "violations": [], "file_count": len(files), "files": files}


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _write_json(path: Path, value: object) -> None:
    _write_text(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def _regular(path: Path) -> Path:
    if path.resolve() != path.absolute() or not path.is_file():
        raise RedFlagAuditError(f"清单文件缺失或指向链接：{path.name}")
    return path


def _copy(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_regular(source), dest)


def _copy_frontend_dir(source: Path, dest: Path) -> None:
    if _linked(source):
        raise RedFlagAuditError(f"前端目录含有链接：{source.name}")
    for path in source.iterdir():
        if path.name.startswith(".") or path.name in {"node_modules", "__pycache__"}:
            continue
        if path.is_dir():
            _copy_frontend_dir(path, dest / path.name)
        else:
            _copy(path, dest / path.name)


class _EntryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = []

    def handle_starttag(self, tag, attrs):
        attr = {"script": "src", "link": "href"}.get(tag)
        if attr and (url := dict(attrs).get(attr)):
            parts = urlsplit(url.strip())
            if not parts.scheme and not parts.netloc and parts.path:
                self.assets.append((tag, url, unquote(parts.path)))


def validate_frontend_dist(dist: Path) -> list[str]:
    """核对主页声明的站内资源，并返回可从主页请求的 URL。"""
    dist = Path(dist).absolute()
    parser = _EntryParser()
    parser.feed(_regular(dist / "index.html").read_text(encoding="utf-8-sig"))
    parser.close()
    if not any(tag == "script" for tag, _, _ in parser.assets):
        raise ValueError("dist/index.html 缺少本地入口脚本")
    for _, url, path in parser.assets:
        asset = dist / path.lstrip("/")
        if not asset.resolve().is_relative_to(dist) or not asset.is_file() or not _regular(asset).stat().st_size:
            raise ValueError(f"dist/index.html 引用了无效或空的本地文件：{url}")
    return [url for _, url, _ in parser.assets]


def copy_frontend_licenses(source: Path, dest: Path) -> None:
    # 工作树可共用已安装的依赖目录。独立公开树可直接复用归档的许可正文。
    modules = (source / "studio_app/frontend/node_modules").resolve()
    for package in FRONTEND_PACKAGES:
        relative = Path("licenses/frontend") / package / "LICENSE"
        upstream = modules / package / "LICENSE"
        license_file = upstream if upstream.is_file() else source / relative
        if not license_file.is_file() or not license_file.stat().st_size:
            raise FileNotFoundError(f"缺少 {package} 的 LICENSE，请先在前端目录运行 npm ci")
        _copy(license_file, dest / relative)


# 公开命令行直接使用工作室的字体目录、内容格式和渲染器。
PUBLIC_CLI = '''"""在命令行列出字风、检查内容和区域，或生成填写后的 PDF。"""

import argparse
import json
from pathlib import Path

from handwritten_lab.coverage import inspect_content
from handwritten_lab.engine import native_math_sources
from studio_app.backend import font_registry as fonts
from studio_app.backend import rhythm_renderer as renderer
from studio_app.backend.latex_parser import compile_region_content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fonts-dir", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("styles")
    for name in ("check", "check-layout", "render"):
        command = commands.add_parser(name)
        command.add_argument("--style", required=True, help="正文字体 ID 或已安装文件名")
        command.add_argument("--math-style", help="数学字体 ID 或已安装文件名")
        command.add_argument("--content", type=Path, required=True)
        command.add_argument("--config", type=Path, required=name != "check")
        if name != "check":
            command.add_argument("--template", type=Path, required=True)
            command.add_argument("--preset", choices=("screen", "print"), default="print")
            command.add_argument("--seed", type=int, default=20261202)
        if name == "render":
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    if args.command == "render":
        if args.output.resolve() == args.template.resolve():
            parser.error("输出路径与原始 PDF 相同，请选择新文件")
        if args.output.exists():
            parser.error("输出文件已存在，请选择新文件")
    directory = fonts.get_fonts_dir(args.fonts_dir)
    if args.command == "styles":
        report = dict(installed=fonts.list_installed_fonts(directory),
                      catalog=fonts.list_catalog_with_status(directory), native_math_sources=native_math_sources())
    else:
        ink = fonts.load_studio_ink(args.style, args.math_style, directory)
        contents = json.loads(args.content.read_text(encoding="utf-8"))
        config = json.loads(args.config.read_text(encoding="utf-8")) if args.config else {}
        if args.command == "check":
            kinds = {r["id"]: r.get("kind", "text") for r in config.get("regions", [])}
            blocks, labels = [], []
            for key, text in contents.items():
                compiled = compile_region_content(text, kinds.get(key, "text"))
                if "math" in compiled:
                    blocks.append({"math": compiled["math"]})
                    labels.append(key)
                else:
                    for i, segment in enumerate(compiled["segments"]):
                        if segment["kind"] != "newline":
                            blocks.append({k: segment[k] for k in ("text", "math") if k in segment})
                            labels.append(f"{key}/{i}")
            report = inspect_content({"blocks": dict(enumerate(blocks))}, ink)
            for row in report["blocks"]:
                row["id"] = labels[row["id"]]
        else:
            inputs = args.template.read_bytes(), config, contents, ink, dict(seed=args.seed, preset=args.preset)
            if args.command == "check-layout":
                report = renderer.preflight_document(*inputs)
            else:
                try:
                    pdf, report = renderer.render_document_pdf(*inputs, allow_preview_fallback=args.preview)
                except renderer.RenderError as exc:
                    print(json.dumps(exc.preflight, ensure_ascii=False, indent=2))
                    return 2
                try:
                    with args.output.open("xb") as output:
                        output.write(pdf)
                except FileExistsError:
                    parser.error("输出文件已存在，请选择新文件")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report.get("missing_unique_count") or report.get("ok") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _scalar_fields(data: dict, keys: str) -> dict:
    result = {key: data[key] for key in keys.split()}
    if any(not isinstance(value, (str, int, float)) for value in result.values()):
        raise ValueError("数学字源字段含有未列入清单的结构")
    return result


def _public_math_defaults(defaults: dict) -> dict:
    sources = [row for row in defaults["sources"] if row["id"] in MATH_SOURCES]
    if sorted(row["id"] for row in sources) != sorted(MATH_SOURCES):
        raise ValueError("公开数学字源清单不完整或含有重复项")
    result = []
    for row in sources:
        key = row["id"]
        profile = row["profile"]
        public = _scalar_fields(profile, "internal_em tilt_deg pen_em reference_height_em rule_em rule_min_pt")
        if key in ("chen-legible", "chen-legible-curved"):
            edits = profile["glyph_edits"]
            seven = "extension_factor" if key == "chen-legible-curved" else "bar_thickness_font_units left_extension_font_units"
            public["glyph_edits"] = {"1": _scalar_fields(edits["1"], "id operation"),
                                     "7": _scalar_fields(edits["7"], "id operation " + seven)}
        if key == "reenie-archived":
            public["glyph_scale"] = _scalar_fields(profile["glyph_scale"], "f")
        symbols = row["shared_symbols"]
        if not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols):
            raise ValueError("数学字源的 shared_symbols 须为字符列表")
        label, status = MATH_SOURCES[key]
        result.append(dict(_scalar_fields(row, "id sha256"), label=label, status=status,
                           font_path="fonts/" + Path(row["font_path"]).name, shared_symbols=symbols, profile=public))
    return {**_scalar_fields(defaults, "version"), "sources": result}


def _assemble(tree: Path, require_dist: bool, screenshots: Path) -> None:
    core = ROOT / "inkdraft_core"
    for stem in sorted(CORE_MODULES):
        path = _regular(core / (stem + ".py"))
        _copy(path, tree / "inkdraft_core" / path.name)
    _copy(core / "pen_paths_public.json", tree / "inkdraft_core" / "pen_paths_public.json")
    defaults = json.loads(_regular(core / "native_math_defaults.json").read_text(encoding="utf-8"))
    _write_json(tree / "inkdraft_core/native_math_defaults.json", _public_math_defaults(defaults))

    lab = ROOT / "handwritten_lab"
    for stem in sorted(MODULES):
        path = _regular(lab / (stem + ".py"))
        _copy(path, tree / "handwritten_lab" / path.name)

    contracts = ROOT / "contracts"
    _copy(contracts / "contracts.lock.json", tree / "contracts" / "contracts.lock.json")
    for sub in ("schemas", "fixtures"):
        for item in sorted((contracts / sub).rglob("*")):
            if item.is_file():
                _copy(item, tree / "contracts" / item.relative_to(contracts))

    for name in ("__init__.py", "__main__.py", "launcher.py", "desktop_shell.py", "requirements-studio.txt"):
        _copy(ROOT / "studio_app" / name, tree / "studio_app" / name)
    for name in BACKEND_FILES:
        _copy(ROOT / "studio_app/backend" / name, tree / "studio_app/backend" / name)
    for name in PACKAGING:
        path = Path("studio_app/packaging") / name
        _copy(ROOT / path, tree / path)
    frontend = Path("studio_app/frontend")
    for name in ("index.html", "package.json", "package-lock.json", "tsconfig.json", "vite.config.ts"):
        _copy(ROOT / frontend / name, tree / frontend / name)
    for name in ("src", "public"):
        if name == "src" or (ROOT / frontend / name).exists():
            _copy_frontend_dir(ROOT / frontend / name, tree / frontend / name)
    if (ROOT / frontend / "dist").exists():
        _copy_frontend_dir(ROOT / frontend / "dist", tree / frontend / "dist")
        validate_frontend_dist(tree / frontend / "dist")
    elif require_dist:
        raise FileNotFoundError("缺少 studio_app/frontend/dist/index.html，请先编译前端")
    copy_frontend_licenses(ROOT, tree)

    maintenance = (ROOT / "docs/FROZEN_BASELINE_SHA256.json").is_file() or (lab / (OLD_MODULE + ".py")).exists()
    for name in ("README", "THIRD_PARTY_NOTICES"):
        # 公开仓库的根文档即为下次构建的来源。维护仓须使用专用公开文档。
        source = ROOT / "docs" / f"{name}_PUBLIC.md" if maintenance else ROOT / f"{name}.md"
        _copy(source, tree / f"{name}.md")
    for name in (
        "LICENSE",
        "pyproject.toml",
        "requirements.txt",
        *COMMUNITY_DOCS,
        "fonts/README.md",
        "licenses/fonts/OFL.txt",
        "skills/inkdraft/SKILL.md",
        *GITHUB_FILES,
        "scripts/build_public_release.py",
    ):
        _copy(ROOT / name, tree / name)
    _write_text(tree / ".gitignore", IGNORE)
    for name in TESTS:
        path = Path("tests") / name
        _copy(ROOT / path, tree / path)
    golden_dir = ROOT / "tests" / "golden"
    if golden_dir.is_dir():
        for item in sorted(golden_dir.iterdir()):
            if item.is_file():
                _copy(item, tree / "tests" / "golden" / item.name)
    if not screenshots.is_dir() or _linked(screenshots):
        raise ValueError("截图目录缺失或指向链接")
    for name in SCREENSHOTS:
        _copy(screenshots / name, tree / "docs/screenshots" / name)

    from inkdraft_core.sample_pack import build_sample_pack

    sample = build_sample_pack()
    examples = tree / "examples"
    examples.mkdir()
    (tree / SAMPLE_PDF).write_bytes(sample["pdf_bytes"])
    _write_json(examples / "template.json", sample["template"])
    _write_json(examples / "content_studio.json", sample["contents"])
    _write_text(examples / "README.md", """# 单摆示例 / Pendulum example

工作室中的“载入 3 秒示例”会同时打开这两页 PDF、三个填写框及正文。
单独上传 PDF 时，使用“导入模板”载入 `template.json`。`content_studio.json` 按区域 ID 保存可编辑文本。
姓名栏和数据表留给实际记录。字体管理器可检查你选择的字体能否覆盖这些文字和公式。

Choose **载入 3 秒示例** to load the two pages, regions and text together. To reuse the
geometry, upload the PDF and import `template.json`. The content file maps region IDs
to editable text. The header and measurement table are protected.
""")


def _guide(name: str) -> str:
    return f"""# 手动发布 InkDraft Studio

导出器只在本地生成文件，绝不自动推送，也不会创建远程仓库。

1. 在本目录核对 `release-manifest.json` 的 `archive_sha256`。PowerShell 可运行
   `Get-FileHash -Algorithm SHA256 "{name}.zip"`。进入 `{name}`，用
   `python -B scripts/build_public_release.py --scan-only .` 复查，再启动示例检查截图与界面。
2. 核对第三方通知、PyMuPDF 的许可选择和项目自身源码授权。由维护者在 GitHub 网页手动新建空仓库。
3. 在**导出目录**中打开终端，依次运行 `git init -b main`、`git add .`、
   `git status --short`、`git diff --cached --stat`，核对待发布的文件后执行
   `git commit -m "Initial public release"`。前端构建产物随源码 ZIP 提供，CI 会从锁文件重新编译。
4. 将 `git remote add origin <仓库地址>` 中的占位符换成新仓库地址。
   维护者确认提交后手动运行 `git push -u origin main`。需要版本草稿时，再手动创建并推送 `v*` 标签。
5. 在 Actions 核对两个 ZIP 和草稿附件。由维护者在 Releases 页面决定发布。
"""


@contextmanager
def _staging(parent: Path):
    stage = parent / (".inkdraft-" + uuid4().hex)
    # Windows 继承目标父目录的 ACL，避免受限进程无法进入自己创建的暂存区。
    stage.mkdir(mode=0o755 if sys.platform == "win32" else 0o700)
    keep_backup = False
    try:
        yield stage
    except BaseException:
        previous = stage / ".previous"
        if previous.is_dir() and any(previous.iterdir()):
            keep_backup = True
            raise RuntimeError(f"回滚未完成，已保留 {stage.name}/.previous 中的上一版文件")
        raise
    finally:
        if not keep_backup:
            shutil.rmtree(stage)


def _install(staged: list[tuple[Path, Path]], backup: Path, overwrite: bool) -> None:
    saved, installed = [], []
    try:
        for new, dest in staged:
            if _linked(dest) or (dest.exists() and dest.is_dir() != new.is_dir()):
                raise ValueError(f"交付目标类型不符：{dest.name}")
            if dest.exists():
                if not overwrite:
                    raise FileExistsError(f"{dest.name} 已存在，需要 --overwrite")
                previous = backup / dest.name
                dest.replace(previous)
                saved.append((previous, dest))
            new.replace(dest)
            installed.append((dest, new))
    except BaseException:
        for dest, new in reversed(installed):
            dest.replace(new)
        for previous, dest in reversed(saved):
            previous.replace(dest)
        raise


@contextmanager
def _release_lock(parent: Path):
    # 保留同一个锁文件，避免解锁后删除文件时与下一位构建者竞争。关闭句柄即释放锁。
    with (parent / ".inkdraft-release.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise BlockingIOError("另一进程正在构建此发布目录") from exc
        yield


def _git_source() -> dict[str, str | bool]:
    def git(*args: str) -> str | None:
        try:
            return subprocess.check_output(
                ["git", "-C", str(ROOT), *args], stderr=subprocess.DEVNULL, encoding="utf-8",
            ).strip()
        except (OSError, subprocess.CalledProcessError, UnicodeError):
            return None

    if not (ROOT / ".git").exists():
        return dict(git_commit="unknown", git_ref="unknown", git_dirty="unknown")
    commit = git("rev-parse", "HEAD") or "unknown"
    ci_ref = None
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_SHA") == commit:
        ci_ref = os.environ.get("GITHUB_REF")
    ref = ci_ref or git("symbolic-ref", "--quiet", "HEAD") or git("describe", "--tags", "--exact-match") or commit
    status = git("status", "--porcelain")
    return dict(git_commit=commit, git_ref=ref, git_dirty="unknown" if status is None else bool(status))


def build_public_release(output_dir: Path, *, require_frontend_dist: bool = False, overwrite: bool = False,
                         screenshots_dir: Path | None = None, extra_terms_file: Path | None = None) -> dict:
    """构建公开目录、源码 ZIP、摘要清单与手动发布指南。"""
    requested = Path(output_dir).absolute()
    target = requested.resolve()
    if target != requested or ROOT.is_relative_to(target) or (target / ".git").exists():
        raise ValueError("交付目标不能是链接、源仓库或其上级目录")
    protected = FORBIDDEN_NAMES | {"assets", "inkdraft_core", "handwritten_lab", "contracts", "fonts", "docs", "studio_app", "skills", ".github", "scripts", "tests"}
    if target.is_relative_to(ROOT) and target.relative_to(ROOT).parts[0].casefold() in protected:
        raise ValueError("交付目标与源码或保留目录重叠")
    name = target.name
    terms = _restricted_terms(extra_terms_file)
    _check_text(name, "交付目录名", terms)
    if name.casefold() in {"release-manifest.json", "publish_guide.md", ".inkdraft-release.lock"}:
        raise ValueError("交付目录名与配套文件重名")
    names = (name, name + ".zip", "release-manifest.json", "PUBLISH_GUIDE.md")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    with _release_lock(parent):
        if not overwrite and any((parent / n).exists() for n in names):
            raise FileExistsError("交付目标已存在，需要 --overwrite")
        source = _git_source()
        _check_text(str(source["git_ref"]), "Git 来源引用", terms)
        with _staging(parent) as stage:
            tree = stage / name
            _assemble(tree, require_frontend_dist, Path(screenshots_dir or ROOT / "docs/screenshots").absolute())
            audit = _scan_tree(tree, terms)
            guide = _guide(name)
            _check_text(guide, "发布指南", terms)
            archive = stage / names[1]
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for relative in audit["files"]:
                    bundle.write(tree / relative, f"{name}/{relative}")
            with archive.open("rb") as stream:
                archive_hash = hashlib.file_digest(stream, "sha256").hexdigest()
            manifest = dict(directory=name, archive=archive.name, archive_sha256=archive_hash,
                            file_count=audit["file_count"], files=audit["files"], **source)
            _write_json(stage / names[2], manifest)
            _write_text(stage / names[3], guide)
            backup = stage / ".previous"
            backup.mkdir()
            _install([(stage / n, parent / n) for n in names], backup, overwrite)
            return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--scan-only", type=Path, help="只读检查已解压的公开树")
    mode.add_argument("--check-frontend-dist", type=Path, help="核对网页入口引用的本地资源")
    parser.add_argument("--extra-terms-file", type=Path, help="附加审计词表（JSON 字符串数组）")
    parser.add_argument("--require-frontend-dist", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--screenshots-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.check_frontend_dist:
            assets = validate_frontend_dist(args.check_frontend_dist)
            print(f"已核对 {len(assets)} 个本地入口资源。")
        elif args.scan_only:
            report = scan_public_tree(args.scan_only, extra_terms_file=args.extra_terms_file)
            print(f"审计通过，{report['file_count']} 个文件。")
        else:
            report = build_public_release(args.output, require_frontend_dist=args.require_frontend_dist,
                                          overwrite=args.overwrite, screenshots_dir=args.screenshots_dir,
                                          extra_terms_file=args.extra_terms_file)
            print(f"{report['archive']}  ·  {report['file_count']} 个文件  ·  SHA-256 {report['archive_sha256']}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"构建或核查失败：{exc}\n")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    main()
