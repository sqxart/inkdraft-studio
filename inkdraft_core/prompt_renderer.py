"""PromptEnvelope v1.0 确定性 Markdown 渲染器。"""

from __future__ import annotations

from typing import Any

from .contracts import validate_schema


def render_prompt_envelope_md(envelope: dict[str, Any], *, validate: bool = True) -> str:
    """按 coursekit-contracts 确定性模板规则将 PromptEnvelope v1.0 渲染为 Markdown（LF 换行）。"""
    if validate:
        validate_schema(envelope, "prompt-envelope.schema.json")

    task = envelope["task"]
    constraints = envelope["constraints"]
    fmt = task["output_contract"]

    fmt_line = f"- 输出格式：{fmt['format']}"
    if fmt.get("max_chars") is not None:
        fmt_line += f"（字数上限：{fmt['max_chars']}）"
    if fmt.get("json_schema_ref"):
        fmt_line += f"（Schema：{fmt['json_schema_ref']}）"

    lines = [
        f"# 任务指令（{task['kind']}）",
        "",
        task["instruction_markdown"],
        "",
        "## 硬性约束",
        f"- 输出语言：{constraints['language']}",
        f"- 必须引用来源定位：{'是' if constraints['cite_sources'] else '否'}",
        "- 严禁编造未给出依据的仿真模拟题：是",
        fmt_line,
        "",
        f"## 权威上下文参考（{len(envelope['context'])} 条）",
    ]
    for idx, item in enumerate(envelope["context"], start=1):
        meta = [f"来源可信度：{item['trust']}"]
        loc = item["locator"]
        if loc.get("page") is not None:
            meta.append(f"页码：p.{loc['page']}")
        if loc.get("timestamp_ms") is not None:
            meta.append(f"时间戳：{loc['timestamp_ms']}ms")
        if loc.get("anchor"):
            meta.append(f"定位：{loc['anchor']}")
        if item.get("truncated"):
            meta.append("已截断：是")
        lines.append(f"### [{idx}] {item['title']}（{'｜'.join(meta)}）")
        lines.append(item["content_markdown"])

    if envelope["assets"]:
        lines.append("")
        lines.append("## 附带图片与素材清单（请一并上传）")
        for asset in envelope["assets"]:
            lines.append(f"- {asset['rel_path']}（{asset['media_type']}）")

    return "\n".join(lines) + "\n"
