"""AssignmentPacket v1.0 安全消费、直接输入渲染与路径隔离校验。"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from . import font_registry, freeform_renderer, overlay, paper_realism, project_store, rhythm_renderer
from .contracts import ContractValidationError, validate_schema
from .schemas import FreeformLayoutOptions, PaperRealismOptions, RenderOptions
from .workspace_store import WorkspaceStore


class UsageError(ValueError):
    """CLI 参数或输入用法错误，对应退出码 2。"""

    def __init__(self, message: str, remediation: str = "请使用 --help 查看正确参数用法"):
        self.remediation = remediation
        super().__init__(message)


class PacketNotReadyError(ValueError):
    """AssignmentPacket 未就绪或未经人工确认，对应退出码 7。"""

    def __init__(self, message: str, remediation: str = "请先完成答题并由人工确认（stage='solved' 且 review.human_confirmed=true）"):
        self.remediation = remediation
        super().__init__(message)


class MissingDependencyError(RuntimeError):
    """缺少运行所需字体或外部组件，对应退出码 8。"""

    def __init__(self, message: str, remediation: str = "请安装可用手写字体或通过 --fonts-dir / --style 指定字体"):
        self.remediation = remediation
        super().__init__(message)


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _safe_packet_path(packet_dir: Path, rel_path: str) -> Path:
    """校验包内相对路径安全，严防路径穿越、`.` 段、绝对路径或符号链接逃逸。"""
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or "\\" in rel_path
        or ":" in rel_path
        or rel_path.startswith("/")
    ):
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"非法包内相对路径：{rel_path!r}",
            "请确保所有素材路径为 packet 目录内的安全 POSIX 相对路径",
        )
    raw_segments = rel_path.split("/")
    if any(part in ("", ".", "..") for part in raw_segments):
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"路径包含非法段：{rel_path!r}",
            "请移除路径中的 '..'、'.' 或空路径段",
        )
    if _is_link_or_junction(packet_dir):
        raise ContractValidationError(
            "assignment-packet.schema.json",
            "拒绝使用符号链接或目录联接作为 packet 根目录",
            "请传入真实的 packet 目录",
        )
    parts = PurePosixPath(rel_path).parts
    if not parts:
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"非法包内相对路径：{rel_path!r}",
            "请确保所有素材路径指向具体文件",
        )
    base_resolved = packet_dir.resolve()
    cur = packet_dir
    for part in parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            raise ContractValidationError(
                "assignment-packet.schema.json",
                f"拒绝跨越符号链接或目录联接：{rel_path}",
                "请将素材真实复制到 packet 目录内",
            )
    resolved = cur.resolve()
    if not resolved.is_relative_to(base_resolved):
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"路径越界逃逸出 packet 目录：{rel_path}",
            "请确保所有素材位于 packet 目录内部",
        )
    return resolved


def safe_write_bytes(
    out_path: Path,
    data: bytes,
    *,
    protected_inputs: Sequence[Path | None] = (),
) -> Path:
    """安全写出文件：拦截符号链接/目录联接、现有目录以及与输入文件同路径的自覆盖。"""
    if out_path.exists() and out_path.is_dir():
        raise UsageError(f"输出路径是已存在的目录：{out_path}", "请指定具体的文件路径作为 --out")
    for ancestor in (out_path, *out_path.parents):
        if _is_link_or_junction(ancestor):
            raise UsageError(f"拒绝写入符号链接或目录联接路径：{out_path}", "请指定普通本地文件路径")

    resolved_out = out_path.resolve()
    for src in protected_inputs:
        if src is not None and src.resolve() == resolved_out:
            raise UsageError(
                f"输出路径不能与输入文件相同：{out_path}",
                "请为 --out 指定与输入文件不同的新路径",
            )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".inkdraft-out-", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if _is_link_or_junction(out_path):
            raise UsageError(f"拒绝写入符号链接或目录联接路径：{out_path}", "请指定普通本地文件路径")
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path.resolve()


def resolve_fonts(
    fonts_dir: Path | None,
    body_font: str | None,
    math_font: str | None,
) -> tuple[Path, str, str | None]:
    """解析并校验字体目录与正文/数学字风。"""
    directory = font_registry.get_fonts_dir(fonts_dir)
    installed = font_registry.list_installed_fonts(directory)
    if body_font is None:
        if not installed:
            raise MissingDependencyError(
                f"字体目录 {directory.name}/ 中未找到可用 .ttf/.otf 字体",
                "请先安装开源字体到 fonts/ 或通过 --fonts-dir 与 --style 指定可用字体",
            )
        by_id = {item["id"]: item for item in installed}
        by_filename = {item["filename"]: item for item in installed}
        picked: str | None = None
        for row in font_registry.OPEN_FONT_CATALOG:
            if row["role"] != "zh":
                continue
            matched = by_id.get(row["id"]) or by_filename.get(row["filename"])
            if matched is not None:
                picked = matched["id"]
                break
        if picked is None:
            full_zh = next(
                (item["id"] for item in installed if item.get("recommended_for_body") and item.get("cjk_coverage", 0) >= 0.9),
                None,
            )
            any_zh = next((item["id"] for item in installed if item.get("recommended_for_body")), None)
            picked = full_zh or any_zh or installed[0]["id"]
        body_font = picked

    if math_font is None:
        by_id = {item["id"]: item for item in installed}
        by_filename = {item["filename"]: item for item in installed}
        chen = by_id.get("chenyuluoyan") or by_filename.get("ChenYuluoyan-2.0-Thin.ttf")
        if chen is not None and body_font not in ("chenyuluoyan", "ChenYuluoyan-2.0-Thin.ttf", chen["id"]):
            math_font = chen["id"]

    return directory, body_font, math_font


def _load_render_ink(directory: Path, body: str, math: str | None, options: dict[str, Any]) -> Any:
    """加载本次渲染的字形，并沿用 CLI 字体错误的退出码。"""
    try:
        return font_registry.load_studio_ink(body, math, directory, glyph_style=options["glyph_style"])
    except FileNotFoundError as exc:
        raise MissingDependencyError(str(exc)) from exc


def _selected_packet_qids(packet: dict[str, Any]) -> set[str]:
    return set((packet.get("range_filter") or {}).get("selected_qids", []))


def _packet_answers(packet: dict[str, Any]) -> list[dict[str, str]]:
    questions = packet["questions"]
    range_filter = packet.get("range_filter")
    selected_qids = _selected_packet_qids(packet)
    if range_filter is not None and not selected_qids and range_filter.get("mode") != "all":
        raise ContractValidationError(
            "assignment-packet.schema.json",
            "局部选题必须提供非空的 range_filter.selected_qids",
            "请列出需要渲染的题号，或明确指定 mode='all'",
        )
    unknown_qids = selected_qids - {question["qid"] for question in questions}
    if unknown_qids:
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"range_filter.selected_qids 包含不存在的题号：{', '.join(sorted(unknown_qids))}",
            "请核对所选题号",
        )

    structured = any(
        {"standard_solution", "final_answer", "detailed_explanation"} & question.keys()
        for question in questions
    )
    field = "standard_solution" if structured else "answer_markdown"
    answers = []
    missing_qids = []
    for question in questions:
        qid = question["qid"]
        if selected_qids and qid not in selected_qids:
            continue
        answer = (question.get(field) or "").strip()
        if answer:
            answers.append({"qid": qid, "answer_markdown": answer})
        else:
            missing_qids.append(qid)
    if missing_qids and (structured or range_filter is not None):
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"所选题目缺少非空的 {field}：{', '.join(missing_qids)}",
            "请补齐所选题目的独立作答并重新确认",
        )
    return answers


def _packet_markdown(packet: dict[str, Any], answers: list[dict[str, str]]) -> str:
    if answers:
        return "\n\n".join(f"## {item['qid']}\n{item['answer_markdown']}" for item in answers) + "\n"
    sol = packet.get("solution_markdown")
    if isinstance(sol, str) and sol.strip():
        return sol.strip() + "\n"
    raise ContractValidationError(
        "assignment-packet.schema.json",
        "已解答作业包缺少可渲染的 solution_markdown 或题目答案",
        "请补充 solution_markdown 或至少一题的 standard_solution 或 answer_markdown",
    )


def _summarize_overflow(preflight: dict[str, Any]) -> dict[str, Any]:
    issues = preflight.get("issues", [])
    if not issues and "regions" in preflight:
        issues = [
            {
                "id": reg.get("id"),
                "page": reg.get("page"),
                "status": reg.get("status"),
                "overflow_pt": reg.get("overflow_pt"),
            }
            for reg in preflight.get("regions", [])
            if reg.get("status") != "OK"
        ]
    overflow_warnings = list(preflight.get("overflow_warnings") or [
        item for item in issues if item.get("status") in ("OVERFLOW", "CLIPPED", "AUTO_SCALED", "PAGE_CONTINUATION")
    ])
    return {
        "ok": bool(preflight.get("ok", False)),
        "error_count": int(preflight.get("error_count", 0)),
        "warning_count": int(preflight.get("warning_count", 0)),
        "missing_unique": list(preflight.get("missing_unique", [])),
        "issues": issues,
        "overflow_warnings": overflow_warnings,
    }


def _finish_render(
    out_path: Path,
    pdf_bytes: bytes,
    summary: dict[str, Any],
    *,
    protected_inputs: Sequence[Path | None],
    project_id: str | None,
    data_dir: Path | None,
    options: dict[str, Any],
    realism: dict[str, Any],
    layout: FreeformLayoutOptions,
    markdown: str | None = None,
    asset_path: Path | None = None,
    asset_bytes: bytes | None = None,
    template: dict[str, Any] | None = None,
    contents: dict[str, str] | None = None,
) -> dict[str, Any]:
    """写出 PDF，按需将实际使用的内容、样式和底图写入共享工程库。"""
    payload = None
    doc = None
    if project_id is not None:
        project_store.validate_project_id(project_id)
        filename = f"{project_id}.inkdraft.json"
        protected_inputs = (*protected_inputs, project_store.get_projects_dir(data_dir) / filename)
        payload = dict(project_id=project_id, title=project_id, options=options,
                       body_font_id=summary["body_font"], math_font_id=summary["math_font"] or None)
        if template is None:
            payload.update(mode="freeform", freeform=dict(markdown=markdown, layout=layout.model_dump(), realism=realism))
        else:
            assert asset_path is not None and asset_bytes is not None
            store = WorkspaceStore()
            add_document = store.add_pdf if asset_path.suffix.lower() == ".pdf" else store.add_image
            doc = add_document(asset_path.name, asset_bytes)
            # 补齐 Studio 编辑器需要的框区默认值，并绑定可恢复的底图摘要。
            regions = []
            for row in template["regions"]:
                size = row.get("size_pt", 14)
                regions.append(dict(kind="text", size_pt=size, leading_pt=rhythm_renderer.default_leading_pt(size)) | row)
            template = dict(protected_regions=[]) | template | dict(regions=regions, source_sha256=doc.source_sha256)
            checked = rhythm_renderer.validate_template_config(template, doc.pdf_bytes)
            if not checked["valid"]:
                raise UsageError("工程模板校验失败：" + "；".join(row["message"] for row in checked["errors"]))
            ref = dict(filename=doc.filename, source_kind=doc.source_kind, source_sha256=doc.source_sha256,
                       page_count=doc.page_count, pages=doc.pages)
            payload.update(mode="template", template=dict(doc=ref, template=template, contents=contents, realism=realism))
        payload = project_store.validate_project_payload(payload)

    summary["out_path"] = str(safe_write_bytes(out_path, pdf_bytes, protected_inputs=protected_inputs))
    if payload is not None:
        if doc is not None:
            payload["template"]["asset"] = project_store.save_project_asset(doc, data_dir).model_dump()
        saved = project_store.save_project(payload, data_dir)
        summary.update(project_id=saved["project_id"], project_path=f"projects/{filename}")
    return summary


def _render_freeform_bytes(
    markdown: str,
    ink: Any,
    opts: dict[str, Any],
    *,
    layout: dict[str, Any],
    paper: str = "none",
    imaging: str = "none",
    data_dir: Path | str | None = None,
    custom_paper_id: str | None = None,
    allow_draft: bool = True,
) -> tuple[bytes, int, dict[str, Any]]:
    """用同一份版式完成正文渲染与纸张合成。"""
    realism = PaperRealismOptions(paper=paper, imaging=imaging, custom_paper_id=custom_paper_id).model_dump()
    pdf_bytes, result = freeform_renderer.render_freeform_pdf(
        markdown,
        ink,
        opts,
        layout,
        allow_preview_fallback=allow_draft,
        data_dir=data_dir,
    )
    if realism["paper"] != "none" or realism["imaging"] != "none":
        eff_layout = result["audit"].get("layout", layout)
        header = result["audit"].get("header", "")
        header_h = (
            eff_layout["header_height_pt"]
            if header and eff_layout.get("header_placement", "above") == "above"
            else 0.0
        )
        pdf_bytes = paper_realism.render_realism_pdf(
            pdf_bytes,
            custom_paper_id=realism.get("custom_paper_id"),
            data_dir=data_dir,
            first_page_margin_top_pt=eff_layout.get("first_page_margin_top_pt"),
            snap_first_line_pt=paper_realism.compute_snap_first_line_pt(eff_layout, header, 2),
            first_page_snap_first_line_pt=paper_realism.compute_snap_first_line_pt(eff_layout, header, 1),
            paper=realism["paper"],
            imaging=realism["imaging"],
            leading_pt=eff_layout["leading_pt"],
            top_margin_pt=eff_layout["margin_top_pt"],
            header_height_pt=header_h,
            left_margin_pt=eff_layout["margin_x_pt"],
            seed=opts["seed"],
        )
    preflight = result["preflight"]
    return pdf_bytes, int(preflight["page_count"]), _summarize_overflow(preflight)


def _extract_content_map(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise UsageError("模板输入 JSON 必须为对象")
    if "blocks" in payload and isinstance(payload["blocks"], dict):
        out: dict[str, str] = {}
        for key, block in payload["blocks"].items():
            if isinstance(block, dict):
                out[key] = str(block.get("raw_text") or block.get("text") or block.get("math") or "")
            else:
                out[key] = str(block)
        return out
    return {str(k): str(v) for k, v in payload.items()}


def render_assignment_packet(
    packet_dir: Path,
    out_path: Path,
    *,
    template_path: Path | None = None,
    fonts_dir: Path | None = None,
    body_font: str | None = None,
    math_font: str | None = None,
    preset: str = "print",
    ink_color: str = "ink-black",
    seed: int = 20261202,
    paper: str = "none",
    imaging: str = "none",
    custom_paper_id: str | None = None,
    allow_draft: bool = True,
    render_options: dict[str, Any] | None = None,
    layout: FreeformLayoutOptions | None = None,
    project_id: str | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """严格校验并渲染 AssignmentPacket v1.0 目录，输出 PDF 与预检摘要。"""
    if not packet_dir.is_dir() or _is_link_or_junction(packet_dir):
        raise UsageError(f"AssignmentPacket 目录不存在或为非法链接：{packet_dir}")

    packet_file = _safe_packet_path(packet_dir, "packet.json")
    if not packet_file.is_file():
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"缺少 packet.json：{packet_file}",
            "请确认传入目录包含合法的 packet.json",
        )
    try:
        packet = json.loads(packet_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractValidationError(
            "assignment-packet.schema.json",
            f"packet.json 解析失败：{exc}",
            "请修正 packet.json 为合法 UTF-8 JSON",
        ) from exc

    validate_schema(packet, "assignment-packet.schema.json")

    protected_inputs: list[Path | None] = [packet_file, template_path]
    for question in packet.get("questions", []):
        for rel in question.get("assets", []):
            protected_inputs.append(_safe_packet_path(packet_dir, rel))
        for fig in question.get("figures", []):
            protected_inputs.append(_safe_packet_path(packet_dir, fig["path"]))

    hint = packet["render_hint"]
    if hint.get("template_asset"):
        protected_inputs.append(_safe_packet_path(packet_dir, hint["template_asset"]))

    # 安全门禁：未求解或未经过人工确认的作业包严禁手写渲染
    if packet["stage"] != "solved" or packet["review"].get("human_confirmed") is not True:
        raise PacketNotReadyError(
            f"作业包 {packet['packet_id']} 尚未就绪（stage={packet['stage']}, "
            f"human_confirmed={packet['review'].get('human_confirmed')}）",
            "仅允许渲染 stage='solved' 且 review.human_confirmed=true 的作业包，请先完成核对确认",
        )

    answered_questions = _packet_answers(packet)
    selected_qids = _selected_packet_qids(packet)
    markdown = _packet_markdown(packet, answered_questions)

    directory, resolved_body, resolved_math = resolve_fonts(fonts_dir, body_font, math_font)
    opts = RenderOptions.model_validate({"preset": preset, "ink_color": ink_color, "seed": seed} | (render_options or {})).model_dump()
    layout = layout or FreeformLayoutOptions()
    realism = PaperRealismOptions(paper=paper, imaging=imaging, custom_paper_id=custom_paper_id).model_dump()
    ink = _load_render_ink(directory, resolved_body, resolved_math, opts)

    mode = hint["mode"]
    project_context: dict[str, Any] = {}
    if mode == "freeform":
        pdf_bytes, page_count, overflow_check = _render_freeform_bytes(
            markdown,
            ink,
            opts,
            layout=layout.model_dump(),
            data_dir=data_dir,
            **realism,
            allow_draft=allow_draft,
        )
        project_context = dict(markdown=markdown)
    else:
        asset_rel = hint.get("template_asset")
        if not asset_rel:
            raise ContractValidationError(
                "assignment-packet.schema.json",
                "template_overlay 模式缺少 render_hint.template_asset",
                "请补充 template_asset 相对路径",
            )
        asset_path = _safe_packet_path(packet_dir, asset_rel)
        if not asset_path.is_file():
            raise ContractValidationError(
                "assignment-packet.schema.json",
                f"模板底图文件不存在：{asset_rel}",
                "请将模板文件放入 packet 目录内的对应相对路径",
            )
        resolved_tpl = template_path if template_path is not None else _safe_packet_path(packet_dir, "template.json")
        protected_inputs.append(resolved_tpl)
        suffix = asset_path.suffix.lower()
        protected_inputs.append(asset_path)
        supported_img = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
        if suffix not in (".pdf", *supported_img):
            raise UsageError(
                f"template_overlay 模式不支持的底图格式：{suffix}",
                "请使用 .pdf、.png 或 .jpg/.jpeg 格式作为 template_asset",
            )

        asset_bytes = asset_path.read_bytes()
        if not answered_questions:
            answered_questions = [{"qid": "solution", "answer_markdown": markdown.strip()}]

        placements = []
        if resolved_tpl.is_file():
            template_cfg = json.loads(resolved_tpl.read_text(encoding="utf-8-sig"))
            if not isinstance(template_cfg, dict) or type(template_cfg.get("page_count")) is not int or template_cfg["page_count"] < 1:
                raise UsageError("模板 JSON 缺少有效的正整数 page_count 字段")
            if suffix == ".pdf":
                content_map = {item["qid"]: item["answer_markdown"] for item in answered_questions}
                if selected_qids:
                    # PDF 预检要求每个模板区有文本条目，空字符串表示留白。
                    content_map = {reg["id"]: "" for reg in template_cfg.get("regions", [])} | content_map
                pdf_bytes, result = rhythm_renderer.render_document_pdf(
                    asset_bytes,
                    template_cfg,
                    content_map,
                    ink,
                    opts,
                    allow_preview_fallback=allow_draft,
                    data_dir=data_dir,
                )
                if paper != "none" or imaging != "none":
                    pdf_bytes = paper_realism.apply_template_realism_pdf(
                        pdf_bytes,
                        paper=paper,
                        imaging=imaging,
                        seed=opts["seed"],
                    )
                page_count = int(template_cfg["page_count"])
                overflow_check = _summarize_overflow(result["preflight"])
            else:
                regions = template_cfg.get("regions") or []
                if not regions:
                    raise UsageError("模板 JSON 缺少 regions 区域定义")
                ans_by_id = {item["qid"]: item["answer_markdown"] for item in answered_questions}
                question_ids = {q["qid"] for q in packet["questions"]}
                region_ids = {str(reg.get("id") or f"region_{idx + 1}") for idx, reg in enumerate(regions)}
                unmatched = (answer for qid, answer in ans_by_id.items() if qid not in region_ids)
                for idx, reg in enumerate(regions):
                    rid = str(reg.get("id") or f"region_{idx + 1}")
                    ans = ans_by_id.get(rid)
                    if ans is None:
                        if selected_qids:
                            if rid not in question_ids:
                                ans = next(unmatched, None)
                        elif idx < len(answered_questions):
                            ans = answered_questions[idx]["answer_markdown"]
                    if not ans:
                        continue
                    entry = dict(reg, problem_id=rid, answer_markdown=ans)
                    placements.append(entry)
                ov_res = overlay.overlay_on_image(
                    asset_bytes,
                    placements,
                    ink,
                    opts,
                    paper=paper,
                    imaging=imaging,
                )
                pdf_bytes = ov_res["pdf_bytes"]
                page_count = 1
                overflow_check = _summarize_overflow(ov_res["preflight"])
        else:
            # 无显式模板 JSON：自动探测底图/PDF 中的空白作答区域并贴答
            detected = overlay.detect_blank_regions(asset_bytes, is_pdf=(suffix == ".pdf"))
            regions = detected["detected_regions"]
            if not regions:
                raise UsageError(
                    "未能在模板底图中自动探测到空白作答区，请通过 --template 提供框区坐标",
                    "可使用模板模式自动探框或手动指定 template.json",
                )
            if len(answered_questions) > len(regions) and regions:
                # 若题目数多于探测框数，前 N-1 框一一对应，末框合并余下答案
                for idx in range(len(regions) - 1):
                    reg = dict(regions[idx])
                    reg["problem_id"] = answered_questions[idx]["qid"]
                    reg["answer_markdown"] = answered_questions[idx]["answer_markdown"]
                    placements.append(reg)
                merged_ans = "\n\n".join(
                    f"## {q['qid']}\n{q['answer_markdown']}" for q in answered_questions[len(regions) - 1:]
                )
                last_reg = dict(regions[-1])
                last_reg["problem_id"] = answered_questions[len(regions) - 1]["qid"]
                last_reg["answer_markdown"] = merged_ans
                placements.append(last_reg)
            else:
                for reg, q in zip(regions, answered_questions):
                    entry = dict(reg)
                    entry["problem_id"] = q["qid"]
                    entry["answer_markdown"] = q["answer_markdown"]
                    placements.append(entry)

            if suffix == ".pdf":
                ov_res = overlay.overlay_on_pdf(
                    asset_bytes,
                    placements,
                    ink,
                    opts,
                    paper=paper,
                    imaging=imaging,
                )
                page_count = int(ov_res["preflight"]["page_count"])
            else:
                ov_res = overlay.overlay_on_image(
                    asset_bytes,
                    placements,
                    ink,
                    opts,
                    paper=paper,
                    imaging=imaging,
                )
                page_count = 1
            pdf_bytes = ov_res["pdf_bytes"]
            overflow_check = _summarize_overflow(ov_res["preflight"])

        if project_id is not None:
            if not resolved_tpl.is_file() or suffix != ".pdf":
                # 贴答审计记录实际使用的点坐标，原图框可能以像素为单位输入。
                records = ov_res["audit"]["placements"]
                overlay_regions = [
                    dict(id=row["id"], page=row.get("page", 1), rect=row["rect_pt"],
                         kind=entry.get("kind", "text"), size_pt=entry.get("size_pt") or 14)
                    for row, entry in zip(records, placements, strict=True)
                ]
                if resolved_tpl.is_file():
                    # 显式模板还保留空框与保护区，便于重新打开后继续填答。
                    by_id = {row["id"]: row for row in overlay_regions}
                    overlay_regions = [row | by_id.get(row.get("id"), {}) for row in template_cfg["regions"]]
                template_cfg = (template_cfg if resolved_tpl.is_file() else {}) | dict(page_count=page_count, regions=overlay_regions)
                content_map = {row["problem_id"]: row["answer_markdown"] for row in placements}
                if selected_qids:
                    content_map = {reg["id"]: "" for reg in overlay_regions} | content_map
            project_context = dict(asset_path=asset_path, asset_bytes=asset_bytes, template=template_cfg, contents=content_map)

    summary = {
        "mode": mode,
        "packet_id": packet["packet_id"],
        "paper": hint["paper"],
        "page_count": page_count,
        "body_font": resolved_body,
        "math_font": resolved_math,
        "overflow_check": overflow_check,
    }
    return _finish_render(out_path, pdf_bytes, summary, protected_inputs=protected_inputs,
                          project_id=project_id, data_dir=data_dir, options=opts, realism=realism,
                          layout=layout, **project_context)


def render_direct_input(
    input_path: Path,
    out_path: Path,
    *,
    template_path: Path | None = None,
    pdf_path: Path | None = None,
    fonts_dir: Path | None = None,
    body_font: str | None = None,
    math_font: str | None = None,
    preset: str = "print",
    ink_color: str = "ink-black",
    seed: int = 20261202,
    paper: str = "none",
    imaging: str = "none",
    custom_paper_id: str | None = None,
    allow_draft: bool = True,
    render_options: dict[str, Any] | None = None,
    layout: FreeformLayoutOptions | None = None,
    project_id: str | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """直接渲染内容 JSON 或 Markdown 文件为手写 PDF。"""
    if not input_path.is_file():
        raise UsageError(f"输入文件不存在：{input_path}")

    directory, resolved_body, resolved_math = resolve_fonts(fonts_dir, body_font, math_font)
    opts = RenderOptions.model_validate({"preset": preset, "ink_color": ink_color, "seed": seed} | (render_options or {})).model_dump()
    layout = layout or FreeformLayoutOptions()
    realism = PaperRealismOptions(paper=paper, imaging=imaging, custom_paper_id=custom_paper_id).model_dump()
    ink = _load_render_ink(directory, resolved_body, resolved_math, opts)

    raw_text = input_path.read_text(encoding="utf-8-sig")
    protected_inputs = (input_path, template_path, pdf_path)
    payload = None
    if input_path.suffix.lower() in (".md", ".markdown", ".txt"):
        markdown = raw_text
    else:
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise UsageError(f"输入 JSON 解析失败：{exc}") from exc
        markdown = payload.get("markdown") if isinstance(payload, dict) else None

    if isinstance(payload, dict) and payload.get("schema") == "coursekit/assignment-packet":
        raise UsageError(
            "AssignmentPacket 数据包必须使用 --packet <packet_dir> 渲染，禁止通过 --input 绕过门禁",
            "请改用 `inkdraft render --packet <packet_dir> --out <pdf_path>`",
        )

    project_context: dict[str, Any]
    if template_path is not None or pdf_path is not None:
        if pdf_path is None or not pdf_path.is_file():
            raise UsageError("模板渲染需要通过 --pdf 提供有效的 PDF 或原图底图")
        asset_bytes = pdf_path.read_bytes()
        is_pdf = pdf_path.suffix.lower() == ".pdf"
        doc = None if is_pdf and template_path is not None else (
            WorkspaceStore().add_pdf(pdf_path.name, asset_bytes) if is_pdf
            else WorkspaceStore().add_image(pdf_path.name, asset_bytes)
        )
        if template_path is not None:
            if not template_path.is_file():
                raise UsageError(f"模板文件不存在：{template_path}")
            template_cfg = json.loads(template_path.read_text(encoding="utf-8-sig"))
        else:
            assert doc is not None
            regions = []
            for page in range(1, doc.page_count + 1):
                detected = overlay.detect_blank_regions(asset_bytes, is_pdf=is_pdf, page=page)["detected_regions"]
                for row in detected:
                    if page > 1:
                        row["id"] = f"p{page}_{row['id']}"
                regions.extend(detected)
            if not regions:
                raise UsageError("底图中未探测到空白作答区，请使用 --template 提供框区")
            template_cfg = dict(page_count=doc.page_count, regions=regions)
        if not isinstance(template_cfg, dict) or type(template_cfg.get("page_count")) is not int or template_cfg["page_count"] < 1:
            raise UsageError("模板 JSON 缺少有效的正整数 page_count 字段")
        content_map = _extract_content_map(payload) if payload is not None else {}
        regions = template_cfg.get("regions") or []
        markdown_input = isinstance(markdown, str) and (payload is None or set(payload) == {"markdown"})
        if markdown_input:
            if not regions:
                raise UsageError("模板没有可填写 Markdown 的框区")
            content_map = {regions[0]["id"]: markdown}
        elif template_path is None:
            # 自动编号与输入键不同时，按输入顺序将答案分配给探测框。
            if not content_map.keys() <= {row["id"] for row in regions}:
                if len(content_map) > len(regions):
                    raise UsageError("探测到的框区少于待填写答案，请使用 --template 提供框区")
                content_map = {row["id"]: text for row, text in zip(regions, content_map.values())}
        pdf_bytes, result = rhythm_renderer.render_document_pdf(
            doc.pdf_bytes if doc is not None else asset_bytes,
            template_cfg,
            content_map,
            ink,
            opts,
            allow_preview_fallback=allow_draft,
            data_dir=data_dir,
        )
        if paper != "none" or imaging != "none":
            pdf_bytes = paper_realism.apply_template_realism_pdf(
                pdf_bytes,
                paper=paper,
                imaging=imaging,
                seed=opts["seed"],
            )
        mode = "template_overlay"
        page_count = int(template_cfg["page_count"])
        overflow_check = _summarize_overflow(result["preflight"])
        project_context = dict(asset_path=pdf_path, asset_bytes=asset_bytes, template=template_cfg, contents=content_map)
    elif isinstance(markdown, str):
        pdf_bytes, page_count, overflow_check = _render_freeform_bytes(
            markdown,
            ink,
            opts,
            layout=layout.model_dump(),
            data_dir=data_dir,
            **realism,
            allow_draft=allow_draft,
        )
        mode = "freeform"
        project_context = dict(markdown=markdown)
    else:
        raise UsageError("无法识别输入 JSON 格式：请提供含 markdown 字段的 JSON，或通过 --pdf 提供底图")

    summary = dict(mode=mode, page_count=page_count, body_font=resolved_body, math_font=resolved_math,
                   overflow_check=overflow_check)
    return _finish_render(out_path, pdf_bytes, summary, protected_inputs=protected_inputs,
                          project_id=project_id, data_dir=data_dir, options=opts, realism=realism,
                          layout=layout, **project_context)
