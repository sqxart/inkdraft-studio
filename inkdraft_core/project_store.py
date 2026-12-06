"""管理 `.inkdraft.json` v1.0 工程持久化、安全校验与用户数据目录。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .ai_normalizer import MAX_CONTENT_CHARS
from .rhythm_renderer import validate_template_config
from .schemas import (
    Contents,
    FreeformLayoutOptions,
    FreeformTweaks,
    PaperRealismOptions,
    RenderOptions,
    StylePreset,
    Template,
)
from .workspace_store import MAX_PDF_BYTES, StoredDocument

PROJECT_SCHEMA = "inkdraft/project"
PROJECT_SCHEMA_VERSION = "1.0"
MAX_PROJECT_BYTES = 2 * 1024 * 1024

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RESERVED_WIN_NAMES = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_SECRET_KEYS = re.compile(r"(?:api[_-]?key|secret|password|token|authorization|credential)", re.I)
_SECRET_VALUE_RE = re.compile(r"^(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def get_user_data_dir(override: Path | str | None = None) -> Path:
    """返回本地用户数据目录（桌面冻结态默认 `%LOCALAPPDATA%\\InkDraft`）。"""
    env_dir = os.environ.get("INKDRAFT_DATA_DIR")
    if override is not None:
        base = Path(override)
    elif env_dir:
        base = Path(env_dir)
    elif os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local") / "InkDraft"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / "InkDraft"
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def get_projects_dir(data_dir: Path | str | None = None) -> Path:
    """返回 `.inkdraft.json` 工程存储目录并确保存在。"""
    projects = get_user_data_dir(data_dir) / "projects"
    if _is_link_or_junction(projects):
        raise ValueError("工程存储目录不能是符号链接或目录联接")
    projects.mkdir(parents=True, exist_ok=True)
    return projects.resolve()


def _check_no_secrets(value: Any, path: str = "<root>") -> None:
    """递归拒绝工程 JSON 中的明文密钥、口令或疑似 Token。"""
    if isinstance(value, dict):
        for k, v in value.items():
            key_str = str(k)
            if _FORBIDDEN_SECRET_KEYS.search(key_str):
                raise ValueError(f"工程文件禁止包含敏感字段：{path}.{key_str}")
            _check_no_secrets(v, f"{path}.{key_str}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _check_no_secrets(item, f"{path}[{idx}]")
    elif isinstance(value, str) and _SECRET_VALUE_RE.match(value.strip()):
        raise ValueError(f"工程文件检测到疑似明文密钥值：{path}")


class ProjectPageInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1, le=500, strict=True)
    width_pt: float = Field(gt=0, le=10000)
    height_pt: float = Field(gt=0, le=10000)


class ProjectDocumentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str | None = Field(default=None, max_length=128)
    filename: str = Field(min_length=1, max_length=255)
    source_sha256: str
    source_kind: Literal["pdf", "image"] = "pdf"
    page_count: int = Field(ge=1, le=500, strict=True)
    pages: list[ProjectPageInfo] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_sha(self) -> "ProjectDocumentRef":
        if not _SHA256_RE.fullmatch(self.source_sha256.lower()):
            raise ValueError("doc.source_sha256 必须是 64 位十六进制 SHA-256")
        self.source_sha256 = self.source_sha256.lower()
        return self


class ProjectAsset(BaseModel):
    """记录原始底图的内容摘要与显示文件名。"""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    filename: str = Field(min_length=1, max_length=255)
    source_kind: Literal["pdf", "image"]
    ext: Literal[".pdf", ".png", ".jpg", ".webp", ".bmp"]

    @model_validator(mode="after")
    def _validate_asset(self) -> "ProjectAsset":
        """确保文件名仅用于显示，且附件类型与扩展名相符。"""
        if (PureWindowsPath(self.filename).name != self.filename
                or self.filename in {".", ".."} or any(ord(c) < 32 for c in self.filename)):
            raise ValueError("底图附件文件名必须是不带路径的名称")
        if (self.ext == ".pdf") != (self.source_kind == "pdf"):
            raise ValueError("底图附件类型与扩展名不符")
        return self


class TemplateProjectState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc: ProjectDocumentRef
    asset: ProjectAsset | None = None
    template: Template
    contents: Contents = Field(default_factory=dict)
    realism: PaperRealismOptions = Field(
        default_factory=lambda: PaperRealismOptions(paper="none", imaging="none")
    )

    @model_validator(mode="after")
    def _validate_template_geometry(self) -> "TemplateProjectState":
        checked = validate_template_config(self.template)
        if not checked["valid"]:
            raise ValueError("模板几何校验失败：" + "；".join(row["message"] for row in checked["errors"]))
        return self


class FreeformProjectState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(default="", max_length=MAX_CONTENT_CHARS)
    layout: FreeformLayoutOptions = Field(default_factory=FreeformLayoutOptions)
    realism: PaperRealismOptions = Field(default_factory=PaperRealismOptions)
    tweaks: FreeformTweaks = Field(default_factory=dict)
    view: Literal["realism", "vector", "compare"] = "realism"


class InkDraftProject(BaseModel):
    """`.inkdraft.json` v1.0 完整工程 Schema（同时承载自由整页与模板状态）。"""

    model_config = ConfigDict(extra="forbid")

    schema_name: Literal["inkdraft/project"] = Field(default=PROJECT_SCHEMA, alias="schema")
    schema_version: Literal["1.0"] = PROJECT_SCHEMA_VERSION
    project_id: str = Field(default_factory=lambda: f"proj-{uuid4().hex[:12]}")
    title: str = Field(default="未命名作业", min_length=1, max_length=120)
    mode: Literal["freeform", "template"] = "freeform"
    created_at: str = Field(default_factory=_now_iso)
    updated_at: str = Field(default_factory=_now_iso)
    body_font_id: str = Field(default="", max_length=255)
    math_font_id: str | None = Field(default=None, max_length=255)
    options: RenderOptions = Field(default_factory=RenderOptions)
    freeform: FreeformProjectState | None = None
    template: TemplateProjectState | None = None

    @model_validator(mode="after")
    def _validate_mode_payload(self) -> "InkDraftProject":
        validate_project_id(self.project_id)
        if self.mode == "freeform" and self.freeform is None:
            self.freeform = FreeformProjectState()
        if self.mode == "template" and self.template is None:
            raise ValueError("template 模式工程必须包含 template 字段")
        return self


def validate_project_id(project_id: str) -> str:
    """校验工程编号，阻断路径穿越、控制字符及 Windows 保留设备名。"""
    if (
        not isinstance(project_id, str)
        or not _PROJECT_ID_RE.fullmatch(project_id)
        or ".." in project_id
        or _RESERVED_WIN_NAMES.match(project_id)
    ):
        raise ValueError("project_id 仅允许 1~64 位字母、数字、点、下划线与短横线")
    return project_id


def _project_file_path(projects_dir: Path, project_id: str) -> Path:
    validate_project_id(project_id)
    path = projects_dir / f"{project_id}.inkdraft.json"
    if _is_link_or_junction(path) or path.resolve().parent != projects_dir:
        raise ValueError("工程文件路径非法")
    return path


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """完整写入同目录临时文件，再原子替换目标。"""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(data)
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


def _atomic_write_json(path: Path, payload: Any) -> None:
    """以统一的 UTF-8 格式保存受大小限制的本地 JSON。"""
    data = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_PROJECT_BYTES:
        raise ValueError("本地 JSON 文件超过 2 MiB 大小限制")
    _atomic_write_bytes(path, data)


def _asset_path(asset: ProjectAsset, data_dir: Path | str | None) -> Path:
    """仅使用通过校验的摘要和扩展名定位附件。"""
    directory = get_projects_dir(data_dir) / "assets"
    path = directory / (asset.sha256 + asset.ext)
    if _is_link_or_junction(directory) or _is_link_or_junction(path):
        raise ValueError("底图附件路径不能是符号链接或目录联接")
    return path


def save_project_asset(doc: StoredDocument, data_dir: Path | str | None = None) -> ProjectAsset:
    """按原文件字节摘要保存并复用 PDF 或原图附件。"""
    raw = doc.original_image_bytes if doc.source_kind == "image" else doc.pdf_bytes
    if raw is None:
        raise ValueError("工作区未保留原始底图")
    if doc.source_kind == "pdf":
        ext = ".pdf"
    else:
        # 按解码器识别的实际格式寻址，兼容 .jpeg 以及文件名与格式不一致的上传。
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(raw)) as image:
            ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "BMP": ".bmp"}.get(image.format)
        if ext is None:
            raise ValueError("底图附件支持 PDF、PNG、JPG、WebP 和 BMP")
    asset = ProjectAsset(sha256=sha256(raw).hexdigest(), filename=doc.filename,
                         source_kind=doc.source_kind, ext=ext)
    path = _asset_path(asset, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        _atomic_write_bytes(path, raw)
    return asset


def load_project_asset(asset: ProjectAsset, data_dir: Path | str | None = None) -> bytes:
    """读取本地附件并核对原文件摘要。"""
    path = _asset_path(asset, data_dir)
    with path.open("rb") as handle:
        raw = handle.read(MAX_PDF_BYTES + 1)
    if len(raw) > MAX_PDF_BYTES or sha256(raw).hexdigest() != asset.sha256:
        raise ValueError("底图附件大小或摘要校验失败")
    return raw


def validate_project_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化 `.inkdraft.json` v1.0 字典，拦截明文密钥。"""
    if not isinstance(payload, dict):
        raise ValueError("工程数据必须是 JSON 对象")
    _check_no_secrets(payload)
    model = InkDraftProject.model_validate(payload)
    return model.model_dump(by_alias=True, mode="json")


def save_project(payload: dict[str, Any], data_dir: Path | str | None = None) -> dict[str, Any]:
    """保存 `.inkdraft.json` 工程到本地用户数据目录并返回规范化后的完整结构。"""
    projects_dir = get_projects_dir(data_dir)
    normalized = validate_project_payload(payload)
    pid = normalized["project_id"]
    path = _project_file_path(projects_dir, pid)
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("created_at"), str):
                normalized["created_at"] = existing["created_at"]
        except (OSError, ValueError):
            pass
    normalized["updated_at"] = _now_iso()
    _atomic_write_json(path, normalized)
    return normalized


def load_project(project_id: str, data_dir: Path | str | None = None) -> dict[str, Any]:
    """读取并校验指定 `.inkdraft.json` 工程。"""
    projects_dir = get_projects_dir(data_dir)
    path = _project_file_path(projects_dir, project_id)
    if not path.is_file():
        raise FileNotFoundError(f"工程不存在：{project_id}")
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    return validate_project_payload(data)


def delete_project(project_id: str, data_dir: Path | str | None = None) -> bool:
    """删除本地存储的 `.inkdraft.json` 工程。"""
    projects_dir = get_projects_dir(data_dir)
    path = _project_file_path(projects_dir, project_id)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def list_projects(data_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """按更新时间倒序列出本地全部已保存工程摘要。"""
    projects_dir = get_projects_dir(data_dir)
    items: list[dict[str, Any]] = []
    for path in projects_dir.glob("*.inkdraft.json"):
        if _is_link_or_junction(path) or not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_PROJECT_BYTES:
                continue
            data = validate_project_payload(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        tpl = data.get("template") or {}
        doc = tpl.get("doc") or {}
        items.append({
            "project_id": data["project_id"],
            "title": data["title"],
            "mode": data["mode"],
            "body_font_id": data["body_font_id"],
            "math_font_id": data.get("math_font_id"),
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "doc_filename": doc.get("filename"),
            "source_sha256": doc.get("source_sha256"),
        })
    items.sort(key=lambda row: row["updated_at"], reverse=True)
    return items


_PRESET_LIST = TypeAdapter(list[StylePreset])


@contextmanager
def _lock_presets(directory: Path):
    """串行执行跨进程的预设读改写，关闭句柄时释放锁。"""
    with (directory / ".style_presets.lock").open("a+b") as handle:
        # 保留锁文件本身，确保后续进程仍锁定同一个文件。
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read_presets(directory: Path) -> list[StylePreset]:
    """读取已保存的预设，新数据目录返回空列表。"""
    try:
        raw = (directory / "style_presets.json").read_bytes()
    except FileNotFoundError:
        return []
    return _PRESET_LIST.validate_json(raw)


def list_style_presets(data_dir: Path | str | None = None, *, name: str | None = None) -> list[StylePreset]:
    """列出共享预设，或按名称查找。"""
    directory = get_user_data_dir(data_dir)
    with _lock_presets(directory):
        rows = _read_presets(directory)
    return rows if name is None else [row for row in rows if row.name.casefold() == name.strip().casefold()]


def save_style_presets(presets: list[StylePreset], data_dir: Path | str | None = None,
                       *, migrate: bool = False) -> list[StylePreset]:
    """按 ID 新增或更新预设；迁移冲突保留两份，并可安全重试。"""
    directory = get_user_data_dir(data_dir)
    with _lock_presets(directory):
        rows = {row.id: row for row in _read_presets(directory)}
        for preset in presets:
            values = preset.model_dump(mode="json", exclude={"created_at", "updated_at"})
            _check_no_secrets(values)
            previous = rows.get(preset.id)
            if migrate and previous is not None:
                if previous.model_dump(mode="json", exclude={"created_at", "updated_at"}) == values:
                    continue
                # 冲突版本使用稳定 ID，迁移请求重试时复用同一条记录。
                migrated_id = str(uuid5(NAMESPACE_URL, json.dumps(values, sort_keys=True)))
                if migrated_id in rows:
                    continue
                preset = preset.model_copy(update={"id": migrated_id})
                previous = None
            now = datetime.now(timezone.utc)
            rows[preset.id] = preset.model_copy(update={
                "created_at": (previous.created_at if previous else preset.created_at) or preset.updated_at or now,
                "updated_at": (preset.updated_at or now) if migrate else now,
            })
        result = list(rows.values())
        _atomic_write_json(directory / "style_presets.json", _PRESET_LIST.dump_python(result, mode="json"))
    return result


def delete_style_preset(preset_id: str, data_dir: Path | str | None = None) -> list[StylePreset]:
    """按 ID 删除预设并返回删除后的共享列表。"""
    directory = get_user_data_dir(data_dir)
    with _lock_presets(directory):
        rows = _read_presets(directory)
        remaining = [row for row in rows if row.id != preset_id]
        if len(remaining) != len(rows):
            _atomic_write_json(directory / "style_presets.json", _PRESET_LIST.dump_python(remaining, mode="json"))
    return remaining
