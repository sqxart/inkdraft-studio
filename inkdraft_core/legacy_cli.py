"""在命令行列出字风、检查内容和区域，或生成填写后的 PDF。"""

import argparse
import json
from pathlib import Path

from .coverage import inspect_content
from .engine import native_math_sources
from . import font_registry as fonts
from . import rhythm_renderer as renderer
from .latex_parser import compile_region_content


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
