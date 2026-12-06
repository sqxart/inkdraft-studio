# -*- mode: python ; coding: utf-8 -*-
"""在审计后的公开源码目录中生成 Windows 单目录（--onedir, --noupx, pywebview）便携版。"""

import importlib.metadata as metadata
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules


root = Path(SPECPATH).resolve().parents[1]
sys.path.insert(0, str(root))
from scripts.build_public_release import build_public_release, copy_frontend_licenses, validate_frontend_dist

# 直接从维护仓调用规格文件时也先生成公开副本，避免将本地字源配置打入程序。
if (root / "docs/FROZEN_BASELINE_SHA256.json").is_file():
    root = Path(workpath).resolve() / "public-source/inkdraft-studio"
    build_public_release(root, require_frontend_dist=True, overwrite=True)
    sys.path.insert(0, str(root))
validate_frontend_dist(root / "studio_app/frontend/dist")

# console=False 入口最前几行必须将 None 的 stdout/stderr 重定向至用户目录日志，防止崩溃。
entry = Path(workpath) / "start_inkdraft.py"
entry.parent.mkdir(parents=True, exist_ok=True)
entry.write_text(
    """import os
import sys
from pathlib import Path

if sys.stdout is None or sys.stderr is None:
    _base = Path(
        os.environ.get("INKDRAFT_DATA_DIR")
        or (Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "InkDraft")
    )
    _logs = _base / "logs"
    _logs.mkdir(parents=True, exist_ok=True)
    _stream = (_logs / "app.log").open("a", encoding="utf-8", errors="replace", buffering=1)
    if sys.stdout is None:
        sys.stdout = _stream
    if sys.stderr is None:
        sys.stderr = _stream

from studio_app.desktop_shell import main

if __name__ == "__main__":
    raise SystemExit(main())
""",
    encoding="utf-8",
)

resources = [
    ("inkdraft_core/pen_paths_public.json", "inkdraft_core"),
    ("inkdraft_core/native_math_defaults.json", "inkdraft_core"),
    ("contracts", "contracts"),
    ("studio_app/frontend/dist", "studio_app/frontend/dist"),
    ("fonts/README.md", "fonts"),
    ("skills/inkdraft/SKILL.md", "skills/inkdraft"),
]

extra_datas = [(str(root / source), dest) for source, dest in resources]
extra_binaries = []
extra_hidden = (
    collect_submodules("fontTools.ttLib.tables")
    + collect_submodules("keyring.backends")
    + collect_submodules("clr_loader")
    + ["httpx", "httpcore", "h11", "anyio", "uvicorn", "fastapi", "starlette", "pydantic"]
)

for pkg in (
    "pymupdf",
    "webview",
    "pythonnet",
    "rfc3987_syntax",
    "lark",
    "jsonschema",
    "jsonschema_specifications",
):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    extra_datas.extend(pkg_datas)
    extra_binaries.extend(pkg_bins)
    extra_hidden.extend(pkg_hidden)

a = Analysis(
    [str(entry)],
    pathex=[str(root)],
    datas=extra_datas,
    binaries=extra_binaries,
    hiddenimports=sorted(set(extra_hidden)),
    excludes=[
        "private_" + "tools",
        "handwritten_lab.legacy_" + "c045",
        "pytest",
        "tkinter",
        "IPython",
        "matplotlib",
        "scipy",
        "pandas",
        "torch",
        "notebook",
    ],
)

# 部分第三方钩子会额外收集示例字体、测试数据和手册。只保留运行所需资源。
excluded_suffixes = set(".ttf .otf .woff .woff2 .ttc .otc .pfb .pfa .npz .pt .pth .ckpt .onnx .pdf".split())
a.datas = [row for row in a.datas if Path(row[0]).suffix.lower() not in excluded_suffixes]

# 将本次实际收集的发行包版本和上游许可随便携版交付，包括当前环境的可选模块。
top_modules = {name.split(".")[0] for name, _, _ in (*a.pure, *a.binaries)}
owners = metadata.packages_distributions()
distributions = sorted({dist for mod in top_modules for dist in owners.get(mod, ())}, key=str.lower)
inventory = ["# Python components", "", "| Package | Version | Distribution |", "| --- | --- | --- |"]
for name in distributions:
    dist = metadata.distribution(name)
    inventory.append(f"| {name} | {dist.version} | [PyPI](https://pypi.org/project/{name}/{dist.version}/) |")
    for resource in dist.files or ():
        if not resource.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
            continue
        if resource.suffix.lower() not in ("", ".md", ".rst", ".txt") or ".." in resource.parts:
            continue
        source = Path(dist.locate_file(resource))
        if source.is_file():
            a.datas.append((f"licenses/{name}/{resource.as_posix()}", str(source), "DATA"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    a.datas.append(("licenses/Python/LICENSE.txt", str(python_license), "DATA"))
inventory_path = entry.with_name("PYTHON_COMPONENTS.md")
inventory_path.write_text("\n".join(inventory) + "\n", encoding="utf-8")
a.datas.append(("licenses/PYTHON_COMPONENTS.md", str(inventory_path), "DATA"))

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="InkDraftStudio",
    console=False,
    debug=False,
    strip=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="InkDraftStudio")
copy_frontend_licenses(root, Path(DISTPATH) / "InkDraftStudio")
