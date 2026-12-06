"""双轨 AI：PromptEnvelope v1.0 构造、回复解析与可选 BYOK（keyring 加密存储）。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
import keyring
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import __version__
from .ai_normalizer import MAX_CONTENT_CHARS, normalize_ai_markdown
from .contracts import validate_schema
from .project_store import _is_link_or_junction, get_user_data_dir
from .prompt_renderer import render_prompt_envelope_md

KEYRING_SERVICE = "InkDraftStudio"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

_SECRET_PATTERN = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{12,}|Bearer\s+[A-Za-z0-9._-]{8,})"
)
_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")

_TASK_INSTRUCTIONS: dict[str, str] = {
    "formula_normalize": (
        "请将参考内容整理为 InkDraft Studio 可直接渲染的规范 Markdown + LaTeX（保留原题号与数学含义，不增删步骤，不编造题目）。\n"
        "格式要求：\n"
        "1. 每题以 `## 第N题` 开头，正文简洁，一行一步；\n"
        "2. 行内公式统一用 `$...$`，独立公式统一用 `$$...$$`，不要使用 `\\(...\\)` 或 `\\[...\\]`；\n"
        "3. 去除代码围栏、`**加粗**`、`---` 分割线、多余引用符号 `>`，并将普通 `a/b` 或 `√x` 规范为 `\\frac{a}{b}`、`\\sqrt{x}`；\n"
        "4. 直接输出整理后的 Markdown + LaTeX 正文，不要附加解释性前后缀。"
    ),
    "condense_overflow": (
        "当前手写作业内容在固定纸张/框区内发生超页或溢出。请在不改变题号、关键公式与最终结论的前提下精简文字表达，压缩冗余过渡语：\n"
        "1. 保留所有核心计算式、中间关键等式与最终结论；\n"
        "2. 删除重复复述题干的客套句，将多句合并为紧凑的单行推导；\n"
        "3. 保持 `## 第N题`、`$...$`、`$$...$$` 与 Markdown 三线表语法，禁止添加代码围栏与加粗标记；\n"
        "4. 直接输出精简后的 Markdown + LaTeX 正文。"
    ),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mask_secret(text: str, secret: str | None = None) -> str:
    """脱敏日志或错误消息中的 API Key，防止密钥意外暴露。"""
    cleaned = text
    if secret and len(secret) >= 4:
        cleaned = cleaned.replace(secret, "***")
    return _SECRET_PATTERN.sub("***", cleaned)


def validate_byok_base_url(url: str) -> str:
    """校验 BYOK 接口地址，仅允许 HTTPS 或本机回环地址。"""
    raw = url.strip()
    parsed = urlsplit(raw)
    if not parsed.scheme or not parsed.hostname:
        raise ValueError("BYOK Base URL 必须为合法的完整 URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("BYOK Base URL 不得包含用户名或密码")
    host = parsed.hostname.lower()
    if parsed.scheme == "https":
        return raw.rstrip("/")
    if parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return raw.rstrip("/")
    raise ValueError("BYOK Base URL 仅允许 https:// 或本机 http://127.0.0.1 / localhost")


class ByokConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: Literal["openai_compatible", "gemini"] = "openai_compatible"
    base_url: str = DEFAULT_OPENAI_BASE_URL
    model: str = Field(default="gpt-4o-mini", min_length=1, max_length=120)
    timeout_s: float = Field(default=60.0, ge=5.0, le=300.0)

    @model_validator(mode="after")
    def _validate_url(self) -> "ByokConfig":
        self.base_url = validate_byok_base_url(self.base_url)
        self.model = self.model.strip()
        if not self.model or ".." in self.model or not _SAFE_MODEL_RE.fullmatch(self.model):
            raise ValueError("BYOK 模型名称包含非法字符或路径片段")
        return self


def _config_path(data_dir: Path | str | None = None) -> Path:
    path = get_user_data_dir(data_dir) / "byok_config.json"
    if _is_link_or_junction(path):
        raise ValueError("BYOK 配置文件不能是符号链接或目录联接")
    return path


def _keyring_account(provider: str) -> str:
    return f"byok_api_key:{provider}"


def set_byok_api_key(provider: str, api_key: str) -> None:
    """将 BYOK API Key 仅保存至系统安全密钥环（keyring），严禁写入磁盘 JSON。"""
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API Key 不能为空")
    keyring.set_password(KEYRING_SERVICE, _keyring_account(provider), cleaned)


def get_byok_api_key(provider: str) -> str | None:
    """从系统安全密钥环读取 BYOK API Key。"""
    value = keyring.get_password(KEYRING_SERVICE, _keyring_account(provider))
    return value.strip() if isinstance(value, str) and value.strip() else None


def delete_byok_api_key(provider: str) -> bool:
    """从系统安全密钥环删除指定通道的 API Key。"""
    try:
        keyring.delete_password(KEYRING_SERVICE, _keyring_account(provider))
        return True
    except keyring.errors.PasswordDeleteError:
        return False
    except Exception:
        return False


def load_byok_config(data_dir: Path | str | None = None) -> dict[str, Any]:
    """读取非敏感 BYOK 配置，并附带脱敏的密钥存在状态（绝不返回明文 Key）。"""
    path = _config_path(data_dir)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cfg = ByokConfig.model_validate(raw)
        except (OSError, ValueError):
            cfg = ByokConfig()
    else:
        cfg = ByokConfig()
    data = cfg.model_dump()
    data["has_api_key"] = get_byok_api_key(cfg.provider) is not None
    return data


def save_byok_config(
    payload: dict[str, Any],
    *,
    api_key: str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """保存非敏感 BYOK 配置到本地 JSON，并将可选 api_key 单独写入系统 keyring。"""
    if not isinstance(payload, dict):
        raise ValueError("BYOK 配置必须是 JSON 对象")
    sanitized = {k: v for k, v in payload.items() if k not in ("api_key", "has_api_key")}
    cfg = ByokConfig.model_validate(sanitized)
    if api_key is not None and api_key.strip():
        set_byok_api_key(cfg.provider, api_key)

    path = _config_path(data_dir)
    serialized = json.dumps(cfg.model_dump(), ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(serialized.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)

    out = cfg.model_dump()
    out["has_api_key"] = get_byok_api_key(cfg.provider) is not None
    return out


def build_prompt_envelope(
    task_kind: Literal["formula_normalize", "condense_overflow"],
    source_text: str,
    *,
    overflow_summary: str | None = None,
    max_chars: int | None = None,
    delivery_mode: Literal["clipboard", "byok"] = "clipboard",
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """构造严格符合 `prompt-envelope.schema.json` 的 v1.0 上下文信封（永不含 API Key）。"""
    if task_kind not in _TASK_INSTRUCTIONS:
        raise ValueError(f"不支持的任务类型：{task_kind}")
    text = source_text.strip()
    if not text:
        raise ValueError("待处理的正文或公式内容不能为空")
    if len(text) > MAX_CONTENT_CHARS:
        raise ValueError(f"输入长度不得超过 {MAX_CONTENT_CHARS} 个字符")

    if delivery_mode == "clipboard":
        delivery = {"mode": "clipboard", "provider": None, "model": None}
    else:
        if not provider or not model:
            raise ValueError("BYOK 模式必须指定 provider 与 model")
        delivery = {"mode": "byok", "provider": str(provider), "model": str(model)}

    context_items: list[dict[str, Any]] = [
        {
            "ref_id": "ctx-source-1",
            "title": "待规范化公式与正文" if task_kind == "formula_normalize" else "当前待精简作业内容",
            "trust": "custom",
            "locator": {"page": None, "timestamp_ms": None, "anchor": None},
            "content_markdown": text,
            "truncated": False,
        }
    ]
    if overflow_summary and overflow_summary.strip():
        context_items.append(
            {
                "ref_id": "ctx-overflow-diag",
                "title": "预检超页与溢出诊断",
                "trust": "custom",
                "locator": {"page": None, "timestamp_ms": None, "anchor": None},
                "content_markdown": overflow_summary.strip(),
                "truncated": False,
            }
        )

    char_limit = max_chars if (isinstance(max_chars, int) and max_chars >= 1) else None
    envelope: dict[str, Any] = {
        "schema": "coursekit/prompt-envelope",
        "schema_version": "1.0",
        "envelope_id": f"env-{uuid4().hex[:16]}",
        "created_at": _now_iso(),
        "producer": {"name": "inkdraft", "version": __version__},
        "task": {
            "kind": task_kind,
            "instruction_markdown": _TASK_INSTRUCTIONS[task_kind],
            "output_contract": {
                "format": "markdown",
                "json_schema_ref": None,
                "max_chars": char_limit,
            },
        },
        "context": context_items,
        "assets": [],
        "constraints": {
            "language": "zh-CN",
            "cite_sources": False,
            "forbid_fabricated_questions": True,
        },
        "budget": {
            "est_tokens": max(1, len(text) // 2),
            "truncation_policy": "none",
        },
        "delivery": delivery,
        "privacy": {
            "redaction_profile": "v1",
            "contains_personal_data": False,
        },
    }
    validate_schema(envelope, "prompt-envelope.schema.json")
    return envelope


def render_task_prompt(
    task_kind: Literal["formula_normalize", "condense_overflow"],
    source_text: str,
    *,
    overflow_summary: str | None = None,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """生成剪贴板一等公民工作流所需的 PromptEnvelope JSON 与确定性 Markdown 文本。"""
    envelope = build_prompt_envelope(
        task_kind,
        source_text,
        overflow_summary=overflow_summary,
        max_chars=max_chars,
        delivery_mode="clipboard",
    )
    prompt_markdown = render_prompt_envelope_md(envelope, validate=True)
    return {
        "envelope": envelope,
        "prompt_markdown": prompt_markdown,
    }


def parse_ai_reply(
    raw_reply: str,
    *,
    auto_convert_plain_math: bool = True,
) -> dict[str, Any]:
    """自动解析从外部网页 AI 贴回或 BYOK 返回的文本并清洗为规范 Markdown + LaTeX。"""
    if not isinstance(raw_reply, str) or not raw_reply.strip():
        raise ValueError("AI 回复内容不能为空")
    text = raw_reply.strip()
    # 剥离常见外层代码围栏，同时保留内部内容
    fence = re.fullmatch(r"```(?:markdown|md|latex|tex|text)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", text, re.I | re.S)
    if fence:
        text = fence.group(1).strip()
    return normalize_ai_markdown(text, auto_convert_plain_math=auto_convert_plain_math)


def _extract_openai_text(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices, list):
        raise ValueError("OpenAI 兼容接口返回缺少 choices")
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = [str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("text")]
        joined = "".join(parts).strip()
        if joined:
            return joined
    raise ValueError("OpenAI 兼容接口未返回有效文本内容")


def _extract_gemini_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates or not isinstance(candidates, list):
        raise ValueError("Gemini 接口返回缺少 candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if isinstance(parts, list):
        joined = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("text")).strip()
        if joined:
            return joined
    raise ValueError("Gemini 接口未返回有效文本内容")


def run_byok_task(
    task_kind: Literal["formula_normalize", "condense_overflow"],
    source_text: str,
    *,
    overflow_summary: str | None = None,
    max_chars: int | None = None,
    auto_convert_plain_math: bool = True,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """使用系统 keyring 中加密保存的 API Key 执行可选 BYOK 调用并自动解析结果。"""
    cfg_dict = load_byok_config(data_dir)
    if not cfg_dict["enabled"]:
        raise ValueError("BYOK 外挂尚未启用，请先在设置中启用或使用复制 PromptEnvelope 工作流")
    provider = cfg_dict["provider"]
    api_key = get_byok_api_key(provider)
    if not api_key:
        raise ValueError(f"未在系统安全密钥环中找到 {provider} 的 API Key，请先配置保存")

    envelope = build_prompt_envelope(
        task_kind,
        source_text,
        overflow_summary=overflow_summary,
        max_chars=max_chars,
        delivery_mode="byok",
        provider=provider,
        model=cfg_dict["model"],
    )
    prompt_markdown = render_prompt_envelope_md(envelope, validate=True)

    base_url = validate_byok_base_url(cfg_dict["base_url"])
    model = cfg_dict["model"]
    timeout_s = float(cfg_dict.get("timeout_s", 60.0))

    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
            if provider == "openai_compatible":
                endpoint = f"{base_url}/chat/completions"
                resp = client.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt_markdown}],
                        "temperature": 0.2,
                    },
                )
            else:
                safe_model = quote(model, safe="._-")
                endpoint = f"{base_url}/models/{safe_model}:generateContent"
                resp = client.post(
                    endpoint,
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "contents": [{"parts": [{"text": prompt_markdown}]}],
                    },
                )
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPStatusError as exc:
        detail = mask_secret(exc.response.text[:300] if exc.response is not None else str(exc), api_key)
        raise ValueError(f"BYOK 上游接口返回状态码 {exc.response.status_code}：{detail}") from exc
    except httpx.HTTPError as exc:
        raise ValueError(f"BYOK 网络请求失败：{mask_secret(str(exc), api_key)}") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"BYOK 响应解析失败：{mask_secret(str(exc), api_key)}") from exc

    raw_reply = _extract_openai_text(payload) if provider == "openai_compatible" else _extract_gemini_text(payload)
    parsed = parse_ai_reply(raw_reply, auto_convert_plain_math=auto_convert_plain_math)
    return {
        "envelope": envelope,
        "prompt_markdown": prompt_markdown,
        "raw_reply": raw_reply,
        "parsed": parsed,
    }
