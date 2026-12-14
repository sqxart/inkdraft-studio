"""InkDraft Studio 统一命令行入口（严格遵守 coursekit/cli-envelope v1.0 与退出码 0~9）。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4

from . import font_onboard, font_registry, paper_realism, project_store
from .contracts import ContractValidationError, build_cli_envelope
from .engine import native_math_sources
from .freeform_renderer import FreeformCompileError, FreeformRenderError
from .latex_parser import LatexParseError
from .packet_consumer import (
    MissingDependencyError,
    PacketNotReadyError,
    UsageError,
    render_assignment_packet,
    render_direct_input,
    safe_write_bytes,
)
from .prompt_renderer import render_prompt_envelope_md
from .rhythm_renderer import RenderError


class _HelpInEnvelope(Exception):
    """在 --json 模式下拦截 -h/--help，改以信封格式返回帮助摘要。"""

    def __init__(self, help_text: str) -> None:
        self.help_text = help_text
        super().__init__(help_text)


class _EnvelopeArgumentParser(argparse.ArgumentParser):
    """在 --json 模式下将参数校验失败与帮助文本转为结构化结果，避免写污染文本到 stdout/stderr。"""

    def __init__(self, *args: Any, json_mode: bool = False, **kwargs: Any) -> None:
        self._json_mode = json_mode
        super().__init__(*args, **kwargs)

    def print_help(self, file: Any = None) -> None:
        if self._json_mode:
            raise _HelpInEnvelope(self.format_help())
        super().print_help(file)

    def error(self, message: str) -> NoReturn:
        if self._json_mode:
            raise UsageError(message)
        super().error(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        if self._json_mode and status != 0:
            raise UsageError(message or "命令行参数无效")
        super().exit(status, message)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _emit_json(envelope: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False, allow_nan=False) + "\n")
    sys.stdout.flush()


def _build_parser(json_mode: bool) -> _EnvelopeArgumentParser:
    common = _EnvelopeArgumentParser(add_help=False, json_mode=json_mode)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 coursekit/cli-envelope v1.0 JSON 输出")

    parser = _EnvelopeArgumentParser(
        prog="inkdraft",
        description="InkDraft Studio 统一 CLI：支持 AssignmentPacket 渲染、手写稿渲染、字风查询与 PromptEnvelope 渲染",
        parents=[common],
        json_mode=json_mode,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. styles
    p_styles = sub.add_parser("styles", parents=[common], json_mode=json_mode, help="列出可用公开字风与纸张样式")
    p_styles.add_argument("--fonts-dir", type=Path, help="指定字体目录")
    p_styles.add_argument("--data-dir", type=Path, help="覆盖用户数据目录")

    # 2. render
    p_render = sub.add_parser("render", parents=[common], json_mode=json_mode, help="渲染 AssignmentPacket 或手写稿为 PDF")
    src_group = p_render.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--packet", type=Path, help="AssignmentPacket v1.0 目录路径")
    src_group.add_argument("--input", type=Path, help="直接输入内容 JSON 或 Markdown 文件路径")
    p_render.add_argument("--out", type=Path, required=True, help="输出 PDF 文件路径")
    p_render.add_argument("--template", type=Path, help="可选区域模板 JSON 路径")
    p_render.add_argument("--pdf", type=Path, help="搭配 --input 使用的 PDF 或原图底图")
    p_render.add_argument("--style", dest="body_font", help="正文字风 ID 或已安装字体文件名")
    p_render.add_argument("--math-style", dest="math_font", help="数学字风 ID 或已安装字体文件名")
    p_render.add_argument("--fonts-dir", type=Path, help="指定字体目录")
    p_render.add_argument("--data-dir", type=Path, help="覆盖用户数据目录")
    p_render.add_argument("--preset", default="print", help="screen、print 或共享风格预设的名称或 ID")
    p_render.add_argument("--ink-color", choices=("ink-black", "ink-blue-black", "ink-navy"))
    p_render.add_argument("--seed", type=int, help="确定性随机种子")
    p_render.add_argument("--paper", choices=paper_realism.PAPER_PRESETS, help="纸底纹理预设")
    p_render.add_argument("--imaging", choices=paper_realism.IMAGING_PRESETS, help="成像预设")
    p_render.add_argument("--glyph-patch", dest="glyph_patch_id", help="可选个人笔迹补丁 ID")
    p_render.add_argument("--save-project", nargs="?", const="", metavar="ID", help="将本次渲染保存为 Studio 工程，可指定工程 ID")
    p_render.add_argument("--strict", action="store_true", help="严格预检模式（越界或草稿不通过时拒绝渲染）")

    # 3. prompt-render
    p_prompt = sub.add_parser("prompt-render", parents=[common], json_mode=json_mode, help="渲染 PromptEnvelope v1.0 为 Markdown")
    p_prompt.add_argument("--envelope", type=Path, required=True, help="PromptEnvelope v1.0 JSON 文件路径")
    p_prompt.add_argument("--out", type=Path, help="可选 Markdown 输出路径")

    # 4. font-audit
    p_font_audit = sub.add_parser("font-audit", parents=[common], json_mode=json_mode, help="检测自定义字体覆盖率并标定排版参数")
    p_font_audit.add_argument("--font", type=Path, required=True, help="本地字体文件路径（.ttf/.otf/.woff/.woff2）")
    p_font_audit.add_argument("--pack-id", help="可选自定义字风包 ID（生成公开标定配置）")
    p_font_audit.add_argument("--label", help="可选自定义显示名称")
    p_font_audit.add_argument("--out", type=Path, help="可选审计报告 JSON 输出路径")

    return parser


def _handle_styles(args: argparse.Namespace) -> dict[str, Any]:
    directory = font_registry.get_fonts_dir(args.fonts_dir, data_dir=args.data_dir)
    return {
        "fonts_dir": str(directory),
        "installed": font_registry.list_installed_fonts(directory),
        "catalog": font_registry.list_catalog_with_status(directory),
        "native_math_sources": native_math_sources(),
        "paper_presets": list(paper_realism.PAPER_PRESETS),
        "imaging_presets": list(paper_realism.IMAGING_PRESETS),
    }


def _handle_render(args: argparse.Namespace) -> dict[str, Any]:
    """合并共享预设和显式命令行选项，再调用对应的渲染入口。"""
    name = args.preset.strip()
    shared = None
    if name not in {"screen", "print"}:
        rows = project_store.list_style_presets(args.data_dir)
        shared = next((row for row in rows if row.id == name), None)
        if shared is None:
            shared = next((row for row in rows if row.name == name), None)
        if shared is None:
            raise UsageError(f"找不到渲染预设：{name!r}，请使用 screen、print 或已保存的风格预设名称或 ID")

    project_id = args.save_project
    if project_id == "":
        project_id = f"render-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    if project_id is not None:
        project_store.validate_project_id(project_id)

    options = shared.options.model_dump() if shared else {"preset": name}
    for key in ("ink_color", "seed", "glyph_patch_id"):
        if getattr(args, key) is not None:
            options[key] = getattr(args, key)
    realism = shared.realism if shared else None
    # 空字符串表示数学沿用正文字体，None 则继续使用 CLI 的自动选字风规则。
    fonts_dir = (font_registry.get_fonts_dir(args.fonts_dir, data_dir=args.data_dir)
                 if args.data_dir is not None else args.fonts_dir)
    kwargs = dict(
        template_path=args.template,
        fonts_dir=fonts_dir,
        body_font=args.body_font if args.body_font is not None else ((shared.body_font_id or None) if shared else None),
        math_font=args.math_font if args.math_font is not None else (shared.math_font_id if shared else None),
        render_options=options,
        layout=shared.layout if shared else None,
        paper=args.paper if args.paper is not None else (realism.paper if realism else "none"),
        imaging=args.imaging if args.imaging is not None else (realism.imaging if realism else "none"),
        allow_draft=not args.strict,
        project_id=project_id,
        data_dir=args.data_dir,
    )
    if args.packet is not None:
        return render_assignment_packet(args.packet, args.out, **kwargs)
    return render_direct_input(args.input, args.out, pdf_path=args.pdf, **kwargs)


def _handle_prompt_render(args: argparse.Namespace) -> dict[str, Any]:
    if not args.envelope.is_file():
        raise UsageError(f"PromptEnvelope 文件不存在：{args.envelope}")
    try:
        envelope = json.loads(args.envelope.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractValidationError(
            "prompt-envelope.schema.json",
            f"PromptEnvelope JSON 解析失败：{exc}",
            "请确认输入文件为合法 UTF-8 JSON",
        ) from exc

    markdown = render_prompt_envelope_md(envelope, validate=True)
    out_path_str: str | None = None
    if args.out is not None:
        saved = safe_write_bytes(args.out, markdown.encode("utf-8"), protected_inputs=(args.envelope,))
        out_path_str = str(saved)

    return {
        "envelope_id": envelope["envelope_id"],
        "out_path": out_path_str,
        "markdown": markdown,
        "char_count": len(markdown),
    }


def _handle_font_audit(args: argparse.Namespace) -> dict[str, Any]:
    if not args.font.is_file() or args.font.is_symlink():
        raise UsageError(f"字体文件不存在或为非法链接：{args.font}", "请传入有效的本地 .ttf/.otf/.woff/.woff2 文件")
    report = font_onboard.inspect_font_file(args.font)
    result: dict[str, Any] = {"report": report}
    if args.pack_id:
        result["public_profile"] = font_onboard.build_public_font_profile(report, args.pack_id, label=args.label)
    if args.out is not None:
        payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        saved = safe_write_bytes(args.out, payload.encode("utf-8"), protected_inputs=(args.font,))
        result["out_path"] = str(saved)
    return result


def main(argv: list[str] | None = None) -> int:
    """InkDraft CLI 主入口，确保 stdout UTF-8 无 BOM 并严格遵守退出码 0~9。"""
    _configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in raw_argv

    try:
        parser = _build_parser(json_mode=json_mode)
        args = parser.parse_args(raw_argv)
        json_mode = bool(getattr(args, "json", json_mode))

        if args.command == "styles":
            data = _handle_styles(args)
        elif args.command == "render":
            data = _handle_render(args)
        elif args.command == "prompt-render":
            data = _handle_prompt_render(args)
        elif args.command == "font-audit":
            data = _handle_font_audit(args)
        else:
            raise UsageError(f"未知子命令：{args.command}")

        if json_mode:
            _emit_json(build_cli_envelope(0, data=data))
        elif args.command == "prompt-render" and args.out is None:
            sys.stdout.write(data["markdown"])
        else:
            sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return 0

    except _HelpInEnvelope as exc:
        _emit_json(build_cli_envelope(0, data={"help": exc.help_text}))
        return 0
    except UsageError as exc:
        code, remediation, msg = 2, exc.remediation, str(exc)
    except ContractValidationError as exc:
        code, remediation, msg = 6, exc.remediation, exc.message
    except PacketNotReadyError as exc:
        code, remediation, msg = 7, exc.remediation, str(exc)
    except MissingDependencyError as exc:
        code, remediation, msg = 8, exc.remediation, str(exc)
    except (RenderError, FreeformRenderError, FreeformCompileError, LatexParseError, ValueError) as exc:
        code, remediation, msg = 2, "请检查待渲染内容、公式语法或参数范围后重试", str(exc)
    except Exception as exc:  # noqa: BLE001
        code, remediation, msg = 1, "发生未预期内部错误，请检查 stderr 日志", f"{type(exc).__name__}: {exc}"

    if json_mode:
        try:
            envelope = build_cli_envelope(code, data=None, message=msg, remediation=remediation)
        except Exception:  # noqa: BLE001
            envelope = {
                "schema": "coursekit/cli-envelope",
                "schema_version": "1.0",
                "status": "error",
                "exit_code": 1,
                "data": None,
                "error": {
                    "type": "INTERNAL",
                    "message": str(msg) or "CLI 信封构造失败",
                    "remediation": "请检查 contracts/schemas/cli-envelope.schema.json 是否完整",
                },
            }
            code = 1
        _emit_json(envelope)
    else:
        sys.stderr.write(f"[ERR:{code}] {msg}\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
