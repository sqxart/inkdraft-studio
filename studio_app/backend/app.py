"""提供本地工作室的文档、排版、字体、纸张扫描和下载接口。"""

import base64
import binascii
import json
import logging
import re
import sys
from collections import OrderedDict
from collections.abc import Iterable
from functools import cache
from hashlib import sha256
from io import BytesIO
from math import sqrt
from pathlib import Path
from threading import RLock
from typing import Literal
from urllib.error import URLError
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field, StrictBool, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.routing import get_route_path

from ..launcher import resolve_runtime_paths
from inkdraft_core import __version__
from inkdraft_core import (
    byok_client, font_onboard, font_registry, freeform_renderer, glyph_patch, hand_chart, overlay,
    paper_library, paper_realism, project_store, rhythm_renderer,
)
from inkdraft_core.ai_normalizer import AI_PROMPT_TEMPLATE, normalize_ai_markdown
from inkdraft_core.latex_parser import LatexParseError, compile_region_content, validate_latex_snippet
from inkdraft_core.paper_geometry import default_curve_midpoints
from inkdraft_core.paper_library import _SlotGeometryPatch
from inkdraft_core.sample_pack import build_freeform_sample, build_sample_pack
from inkdraft_core.schemas import (
    AiParseReplyRequest,
    Base64UploadRequest,
    ByokConfigUpdateRequest,
    ByokRunRequest,
    DetectRegionsRequest,
    DoctorRequest,
    ExportRenderRequest,
    FontAuditRequest,
    FreeformExportRequest,
    FreeformNormalizeRequest,
    FreeformRenderRequest,
    HandChartPreviewRequest,
    LatexValidateRequest,
    PresetId,
    PromptEnvelopeBuildRequest,
    RenderRequest,
    StylePreset,
    StylePresetBatch,
    TemplateExportRequest,
    TemplateValidateRequest,
)
from inkdraft_core.workspace_store import MAX_PDF_BYTES, StoredDocument, StoredRender, WorkspaceStore


_NAME = "InkDraft Studio"
PaperSnapshot = tuple[paper_library.PaperProfile, dict[str, bytes]]
_LOG = logging.getLogger(__name__)
_MAX_JSON_BYTES = 2 * 1024 * 1024
_MAX_GLYPH_PATCH_JSON_BYTES = 48 * 1024 * 1024
_MAX_PAPER_JSON_BYTES = 96 * 1024 * 1024
_MAX_PAPER_IMPORT_JSON_BYTES = 164 * 1024 * 1024
_PORT = r"(?::(?P<port>[0-9]{1,5}))?"
_LOCAL_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]|testserver)" + _PORT, re.ASCII | re.I)
_LOCAL_ORIGIN_PORTS = {5173, *range(8775, 8810)}
_UPLOAD_PATHS = {
    "/api/documents/upload", "/api/fonts/upload", "/api/fonts/audit",
    "/api/papers", "/api/papers/import", "/api/glyph-patches/import",
}
_UPLOAD_DOC = {
    "requestBody": {"required": True, "content": {
        "application/json": {"schema": Base64UploadRequest.model_json_schema()},
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
    }},
}
_HTML_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
}
_PLACEHOLDER = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>InkDraft Studio</title>
<main><h1>InkDraft Studio</h1><p>本地服务已启动，前端尚未构建。</p>
<p>请在前端目录完成构建，或使用已包含前端的打包版本。</p></main>
</html>"""


class _PaperCreateRequest(BaseModel):
    """校验新建纸张的排页方式、几何模式和底图文件。"""

    name: str
    page_mode: Literal["auto", "uniform", "first_and_continuation", "pool"] = "auto"
    pool_order: paper_library.PoolOrder = "sequential"
    size_mode: paper_library.SizeMode = "match_source"
    geometry_mode: paper_library.GeometryMode = "flat"
    add_paper_texture: bool | None = None
    match_lighting_field: bool = True
    recommended_layout: paper_library.PaperRecommendedLayout | None = None
    files: list[Base64UploadRequest] = Field(min_length=1, max_length=paper_library.MAX_POOL_ASSETS)


class _PaperUpdateRequest(BaseModel):
    """校验纸张的局部更新选项、标定和替换文件。"""

    name: str | None = None
    page_mode: paper_library.PageMode | None = None
    pool_order: paper_library.PoolOrder | None = None
    size_mode: paper_library.SizeMode | None = None
    geometry_mode: paper_library.GeometryMode | None = None
    slot_geometries: list[_SlotGeometryPatch] | None = None
    add_paper_texture: bool | None = None
    match_lighting_field: bool | None = None
    recommended_layout: paper_library.PaperRecommendedLayout | None = None
    first_file: Base64UploadRequest | None = None
    continuation_file: Base64UploadRequest | None = None
    pool_files: list[Base64UploadRequest] | None = Field(default=None, max_length=paper_library.MAX_POOL_ASSETS)


class _PaperSlotRequest(BaseModel):
    """指定操作的纸张槽位及轮换池索引。"""

    slot: paper_library.SlotName = "first"
    index: int = Field(default=0, ge=0, le=paper_library.MAX_POOL_ASSETS - 1)


class _PaperDetectRequest(_PaperSlotRequest):
    """指定四角检测使用的底图版本。"""

    source: Literal["active", "raw"] = "raw"


class _PaperRectifyRequest(_PaperSlotRequest):
    """指定裁切四角、母版类型及光照、横线和版式处理选项。"""

    quad: list[tuple[float, float]]
    flatten_lighting: bool = False
    mode: Literal["rectified", "electronic_scan"] = "rectified"
    bleach_strength: paper_library.BleachStrength = 0.65
    straighten_lines: StrictBool = True
    redraw_lines: StrictBool = False
    auto_apply_layout: StrictBool = True


class _GlyphPatchImportRequest(Base64UploadRequest):
    """校验个人笔迹采集纸的 Base64 导入请求。"""

    name: str = Field(default="我的个人笔迹", max_length=80)
    bleach_strength: float = Field(default=0.72, ge=0.0, le=1.0)


def _paper_json_limit(method: str, path: str) -> int | None:
    """仅为创建、更新、导入纸张及笔迹采集纸的 JSON 请求选择专用限额。"""
    if method == "POST" and path == "/api/glyph-patches/import":
        return _MAX_GLYPH_PATCH_JSON_BYTES
    if method == "POST" and path == "/api/papers/import":
        return _MAX_PAPER_IMPORT_JSON_BYTES
    if method == "POST" and path == "/api/papers":
        return _MAX_PAPER_JSON_BYTES
    if method == "PATCH" and path.startswith("/api/papers/"):
        paper_id = path.removeprefix("/api/papers/")
        if paper_id and "/" not in paper_id and paper_id not in {"import", "preview", "export"}:
            return _MAX_PAPER_JSON_BYTES
    return None


def _local_header(values, pattern):
    match = pattern.fullmatch(values[0]) if len(values) == 1 else None
    return match is not None and int(match["port"] or 0) <= 65535


class _ApiRequestGuard:
    """校验本机来源白名单，并分流控制常规 JSON 与纸张大文件上传体积。"""

    def __init__(self, app, allowed_origins: frozenset[str]):
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope, receive, send):
        """拦截非法来源或超限请求体，仅放行合规本地调用。"""
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = get_route_path(scope)
        if not path.startswith("/api/"):
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        headers = request.headers
        origins = headers.getlist("origin")
        if (not _local_header(headers.getlist("host"), _LOCAL_HOST)
                or origins and (len(origins) != 1 or origins[0] not in self.allowed_origins)):
            response = JSONResponse({"detail": "API 请求须来自允许的本机地址和来源"}, status_code=403)
            return await response(scope, receive, send)

        is_upload = request.method == "POST" and path.rstrip("/") in _UPLOAD_PATHS
        media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
        if is_upload and media_type == "application/octet-stream":
            return await self.app(scope, receive, send)

        paper_limit = _paper_json_limit(request.method, path) if media_type == "application/json" else None
        max_body = _MAX_JSON_BYTES
        limit_message = "普通 API 请求体不得超过 2 MiB"
        if request.method == "POST" and path.rstrip("/") == "/api/fonts/audit":
            max_body = 4 * ((font_registry.MAX_FONT_BYTES + 2) // 3) + 64 * 1024
            limit_message = "字体 Base64 请求体超过大小限制"
        elif paper_limit is not None:
            max_body = paper_limit
            limit_message = _paper_json_limit_message(paper_limit)
        too_large = JSONResponse({"detail": limit_message}, status_code=413)
        try:
            if int(headers.get("content-length", "0")) > max_body:
                return await too_large(scope, receive, send)
        except ValueError:
            return await JSONResponse({"detail": "Content-Length 无效"}, status_code=400)(scope, receive, send)
        if paper_limit is not None:
            # 纸张路由限额读取流式请求，避免中间件重复缓存大体积 JSON。
            return await self.app(scope, receive, send)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > max_body:
                    return await too_large(scope, receive, send)
                body.extend(chunk)
        except ClientDisconnect:
            return

        message = {"type": "http.request", "body": bytes(body), "more_body": False}

        async def replay():
            nonlocal message
            if message is None:
                return await receive()
            first, message = message, None
            return first

        await self.app(scope, replay, send)


def _paper_json_limit_message(limit: int) -> str:
    """格式化纸张 JSON 请求超限提示。"""
    return f"纸张 Base64 请求体不得超过 {limit // (1024 * 1024)} MiB"


async def _read_limited_body(request: Request, limit: int, limit_error: ValueError | HTTPException) -> bytearray:
    """分块读取请求体，在超限或客户端断开时终止。"""
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise limit_error
            body.extend(chunk)
    except ClientDisconnect as exc:
        raise ValueError("上传已中断") from exc
    return body


def _decode_base64_upload(upload: Base64UploadRequest, limit: int, kind: str) -> tuple[str, bytes]:
    """解码单个上传文件，并校验文件名和解码后的字节数。"""
    try:
        data = base64.b64decode(upload.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("content_base64 不是有效的 Base64 内容") from exc
    if not upload.filename.strip():
        raise ValueError("上传缺少文件名，请提供 filename 或 X-Filename")
    if len(data) > limit:
        raise ValueError(f"{kind}大小不得超过 {limit // (1024 * 1024)} MB")
    return upload.filename, data


async def _read_upload(request: Request, filename: str | None, header_filename: str | None,
                       limit: int, kind: str, *, json_body_limit: int | None = None) -> tuple[str, bytes]:
    """从两种内容类型读取上传，并在读取过程中限制请求体大小。"""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type not in ("application/json", "application/octet-stream"):
        raise ValueError("请使用 application/octet-stream 或 application/json 上传文件")
    is_json = media_type == "application/json"
    body_limit = 4 * ((limit + 2) // 3) + 16 * 1024 if is_json else limit
    limit_message = f"{kind}大小不得超过 {limit // (1024 * 1024)} MB"
    if is_json and json_body_limit is not None:
        body = await _read_limited_body(
            request, json_body_limit, HTTPException(413, _paper_json_limit_message(json_body_limit)),
        )
    else:
        body = await _read_limited_body(request, body_limit, ValueError(limit_message))

    if is_json:
        try:
            upload = Base64UploadRequest.model_validate_json(body)
        except ValidationError as exc:
            raise ValueError("上传 JSON 须包含字符串 filename 和 content_base64") from exc
        return _decode_base64_upload(upload, limit, kind)
    filename = filename or header_filename or ""
    if not filename.strip():
        raise ValueError("上传缺少文件名，请提供 filename 或 X-Filename")
    return filename, bytes(body)


async def _read_paper_json(request: Request) -> bytearray:
    """读取创建或更新纸张所需的有界 JSON 请求体。"""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise ValueError("请使用 application/json 提交纸张配置")
    limit = _MAX_PAPER_JSON_BYTES
    return await _read_limited_body(request, limit, HTTPException(413, _paper_json_limit_message(limit)))


def _paper_dto(profile: paper_library.PaperProfile) -> dict:
    """序列化纸张配置、当前几何模式、渲染指纹和首页物理尺寸。"""
    width_pt, height_pt = paper_library.resolve_paper_page_size_pt(profile, 1)
    return {
        **profile.model_dump(mode="json"),
        "geometry_mode": profile.geometry_mode,
        "fingerprint": paper_library.compute_paper_fingerprint(profile),
        "resolved_page_size_pt": {"width_pt": round(width_pt, 4), "height_pt": round(height_pt, 4)},
    }


def _custom_paper_layout(layout: dict, profile: paper_library.PaperProfile | None, *, seed: int = 20261202) -> dict:
    """用自定义纸张首页尺寸补齐版式，单边缺省时保持纸张比例。"""
    if profile is None:
        return layout
    width_pt, height_pt = paper_library.resolve_paper_page_size_pt(profile, 1, seed=seed)
    width, height = layout["page_width_pt"], layout["page_height_pt"]
    if width is None and height is None:
        layout.update(page_width_pt=width_pt, page_height_pt=height_pt)
    elif width is None:
        layout["page_width_pt"] = max(paper_library.MIN_PAGE_WIDTH_PT,
                                      min(paper_library.MAX_PAGE_WIDTH_PT, height * width_pt / height_pt))
    elif height is None:
        layout["page_height_pt"] = max(paper_library.MIN_PAGE_HEIGHT_PT,
                                       min(paper_library.MAX_PAGE_HEIGHT_PT, width * height_pt / width_pt))
    return layout


def _snap_first_line_for_page(layout: dict, header: str, page_no: int) -> float | None:
    """按页次计算内置横线纸首条基线坐标，未开启吸附时返回 None。"""
    return paper_realism.compute_snap_first_line_pt(layout, header, page_no)


def _document_info(doc: StoredDocument) -> dict:
    return dict(doc_id=doc.doc_id, filename=doc.filename, source_sha256=doc.source_sha256,
                page_count=doc.page_count, pages=doc.pages)


def _template_validation(template: dict, doc: StoredDocument | None) -> dict:
    checked = rhythm_renderer.validate_template_config(template, doc.pdf_bytes if doc else None)
    if not checked["valid"]:
        return dict(valid=False, errors=checked["errors"], normalized_template=None)

    def geometry(row):
        return dict(id=row["id"], page=row["page"], rect=list(row["rect"]))

    regions = []
    for row in template["regions"]:
        size = row.get("size_pt", 14)
        regions.append(dict(geometry(row), kind=row.get("kind", "text"), size_pt=size,
                            leading_pt=row.get("leading_pt", rhythm_renderer.default_leading_pt(size))))
    normalized = dict(page_count=template["page_count"], regions=regions,
                      protected_regions=[geometry(row) for row in template.get("protected_regions", [])])
    digest = doc.source_sha256 if doc else rhythm_renderer.normalize_source_sha256(template.get("source_sha256"))
    if digest is not None:
        normalized["source_sha256"] = digest
    return dict(valid=True, errors=[], normalized_template=normalized)


def _attachment(result: StoredRender, extension: str, dpi: int = rhythm_renderer.DEFAULT_EXPORT_DPI,
                *, allow_draft: bool = False) -> Response:
    draft = not result.preflight["ok"]
    if draft and not allow_draft:
        raise HTTPException(422, "草稿未通过预检，如需下载请显式指定 allow_draft=true")
    if extension == "pdf":
        data, media_type = result.pdf_bytes, "application/pdf"
    else:
        data = rhythm_renderer.export_pdf_pages_png_zip(result.pdf_bytes, dpi)
        media_type = "application/zip"
    suffix = "-draft" if draft else ""
    return Response(data, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="inkdraft-{result.render_id}{suffix}.{extension}"',
    })


def _compact_audit(value):
    if isinstance(value, dict):
        return {key: _compact_audit(item) for key, item in value.items() if key != "glyph_records"}
    if isinstance(value, list):
        return [_compact_audit(item) for item in value]
    return value


def create_app(
    fonts_dir: Path | None = None,
    static_dir: Path | None = None,
    data_dir: Path | None = None,
    *,
    allowed_ports: Iterable[int] = (),
) -> FastAPI:
    """创建本地工作室应用，注册排版、纸张处理及文件下载路由。"""
    resolved_data_dir = project_store.get_user_data_dir(data_dir)
    fonts, static = resolve_runtime_paths(fonts_dir, static_dir, resolved_data_dir)
    root = Path(__file__).resolve().parents[2]
    if any(fonts.is_relative_to(root / directory) for directory in (
        "assets", "local", "outputs", "_".join(("private", "tools")), "handwritten_lab", "inkdraft_core", "contracts", "tests",
    )):
        raise ValueError("请选择独立的工作室字体目录")

    store = WorkspaceStore()
    paper_snapshots: OrderedDict[str, PaperSnapshot] = OrderedDict()
    # 保持纸张快照与渲染缓存的访问顺序一致。
    render_lock = RLock()

    def get_render_with_paper(render_id: str) -> tuple[StoredRender, PaperSnapshot | None]:
        """在渲染锁保护下同步读取缓存的渲染产物及其绑定纸张快照。"""
        with render_lock:
            stored = store.get_render(render_id)
            snapshot = paper_snapshots.get(render_id)
            if snapshot is not None:
                paper_snapshots.move_to_end(render_id)
            return stored, snapshot

    index = static / "index.html"
    has_frontend = index.is_file()
    frontend = StaticFiles(directory=static) if has_frontend else None
    ports = _LOCAL_ORIGIN_PORTS.union(allowed_ports)
    if any(type(port) is not int or not 1 <= port <= 65535 for port in ports):
        raise ValueError("允许的来源端口须在 1 到 65535 之间")
    allowed_origins = frozenset(
        f"http://{host}" + (f":{port}" if port != 80 else "")
        for port in ports for host in ("127.0.0.1", "localhost")
    )
    docs = dict(docs_url=None, redoc_url=None, openapi_url=None) if getattr(sys, "frozen", False) else {}
    app = FastAPI(title=_NAME, version=__version__, **docs)
    app.add_middleware(_ApiRequestGuard, allowed_origins=allowed_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-Filename"],
        expose_headers=["Content-Disposition", "X-Paper-Width-Pt", "X-Paper-Height-Pt"],
    )

    @app.middleware("http")
    async def api_headers_and_frontend(request: Request, call_next):
        path = get_route_path(request.scope) or "/"
        is_api = path == "/api" or path.startswith("/api/")
        try:
            response = await call_next(request)
        except Exception:
            _LOG.exception("处理工作室请求失败")
            response = JSONResponse(status_code=500, content={"detail": "工作室处理请求时发生内部错误"})
        if is_api:
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        elif (frontend is not None and response.status_code == 404 and request.method in ("GET", "HEAD")
              and path.split("/", 2)[1] not in {"assets", "docs", "redoc", "openapi.json"}):
            try:
                file_response = await frontend.get_response(path.lstrip("/"), request.scope)
                content_type = file_response.headers.get("content-type", "")
                if path.rstrip("/") in {"", "/index.html"} or "text/html" in content_type.lower():
                    for header_key, header_val in _HTML_NO_CACHE_HEADERS.items():
                        file_response.headers[header_key] = header_val
                return file_response
            except StarletteHTTPException as exc:
                if exc.status_code == 404 and all("." not in part for part in path.split("/")):
                    return FileResponse(index, media_type="text/html", headers=_HTML_NO_CACHE_HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def request_error(request: Request, exc: RequestValidationError):
        errors = [{"loc": err["loc"], "type": err["type"], "message": err["msg"]} for err in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": "请求参数无效", "errors": errors})

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError):
        """将业务参数校验异常统一转为 HTTP 400 响应。"""
        _LOG.warning("请求参数被拒 (%s %s): %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(LatexParseError)
    async def latex_error(request: Request, exc: LatexParseError):
        return JSONResponse(status_code=422, content={"detail": str(exc), "errors": [exc.to_dict()]})

    @app.exception_handler(freeform_renderer.FreeformCompileError)
    async def freeform_compile_error(request: Request, exc: freeform_renderer.FreeformCompileError):
        return JSONResponse(status_code=422, content={"detail": str(exc), "line": exc.line, "column": exc.column})

    @app.exception_handler(rhythm_renderer.RenderError)
    async def render_error(request: Request, exc: rhythm_renderer.RenderError):
        return JSONResponse(status_code=422, content={"detail": str(exc), "preflight": exc.preflight})

    @app.exception_handler(KeyError)
    async def key_error(request: Request, exc: KeyError):
        return JSONResponse(status_code=404, content={"detail": "指定的文档或渲染结果不存在，可能已从工作区淘汰"})

    @app.exception_handler(OSError)
    async def file_error(request: Request, exc: OSError):
        if isinstance(exc, URLError):
            return JSONResponse(status_code=400, content={"detail": "开源字体下载失败，请检查网络后重试"})
        if isinstance(exc, FileNotFoundError):
            missing_name = str(exc.filename) if exc.filename is not None else ""
            missing_path = Path(missing_name) if missing_name else None
            is_font_file = False
            if missing_path is not None:
                if missing_path.suffix.lower() in {".ttf", ".otf", ".ttc"}:
                    is_font_file = True
                else:
                    try:
                        is_font_file = missing_path.resolve().is_relative_to(fonts.resolve())
                    except OSError:
                        is_font_file = False
            if is_font_file:
                return JSONResponse(status_code=404, content={"detail": "工作室字体文件不存在"})
            _LOG.exception("工作室运行所需文件不存在: %s", missing_path.name if missing_path is not None else "")
            suffix = f"：{missing_path.name}" if missing_path is not None and missing_path.name else ""
            return JSONResponse(status_code=404, content={"detail": f"工作室运行所需文件不存在{suffix}"})
        return JSONResponse(status_code=400, content={"detail": "无法访问工作室文件，请检查目录权限"})

    @app.get("/api/health")
    def health():
        return dict(status="ok", app=_NAME, version=__version__, has_frontend_dist=has_frontend,
                    installed_fonts_count=len(font_registry.list_installed_fonts(fonts)))

    @app.post("/api/sample/load")
    def load_sample():
        with rhythm_renderer._PDF_LOCK:
            sample = build_sample_pack()
        doc = store.add_pdf("sample_pendulum_lab_report.pdf", sample["pdf_bytes"])
        return dict(_document_info(doc), template=sample["template"], contents=sample["contents"])

    @app.post("/api/documents/upload", openapi_extra=_UPLOAD_DOC)
    async def upload_document(request: Request, filename: str | None = None,
                              x_filename: str | None = Header(default=None)):
        filename, raw_data = await _read_upload(request, filename, x_filename, MAX_PDF_BYTES, "文档或题目原图")
        lower_name = filename.lower()
        is_image = lower_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")) or (
            not raw_data.startswith(b"%PDF-") and raw_data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\xff\xd8\xff\xdb")
        )
        if is_image:
            doc = await run_in_threadpool(store.add_image, filename, raw_data)
        else:
            doc = await run_in_threadpool(store.add_pdf, filename, raw_data)
        template = dict(source_sha256=doc.source_sha256, page_count=doc.page_count, regions=[], protected_regions=[])
        return dict(_document_info(doc), default_template=template, source_kind=doc.source_kind)

    @app.post("/api/documents/{doc_id}/detect-regions")
    def detect_document_regions(doc_id: str, req: DetectRegionsRequest | None = None):
        doc = store.get_doc(doc_id)
        cfg = req or DetectRegionsRequest()
        if not 1 <= cfg.page <= doc.page_count:
            raise ValueError(f"页码超出文档总页数范围（1..{doc.page_count}）")
        source = doc.image_bytes if (doc.source_kind == "image" and doc.image_bytes) else doc.pdf_bytes
        detected = overlay.detect_blank_regions(
            source,
            page=cfg.page,
            is_pdf=(doc.source_kind != "image"),
            min_height_ratio=cfg.min_height_ratio,
            margin_ratio=cfg.margin_ratio,
            white_threshold=cfg.white_threshold,
        )
        return dict(
            doc_id=doc.doc_id,
            page=cfg.page,
            image_size_px=detected["image_size_px"],
            page_size_pt=detected["page_size_pt"],
            regions=detected["detected_regions"],
        )

    @app.get("/api/documents/{doc_id}")
    def get_document(doc_id: str):
        return _document_info(store.get_doc(doc_id))

    @app.get("/api/documents/{doc_id}/pages/{page_number}.png", response_class=Response)
    def document_page(doc_id: str, page_number: int, dpi: int = Query(150, ge=72, le=300)):
        data = rhythm_renderer.render_pdf_page_png(store.get_doc(doc_id).pdf_bytes, page_number, dpi)
        return Response(data, media_type="image/png")

    @app.post("/api/template/validate")
    def validate_template(req: TemplateValidateRequest):
        doc = store.get_doc(req.doc_id) if req.doc_id is not None else None
        return _template_validation(req.template, doc)

    @app.post("/api/template/export")
    def export_template(req: TemplateExportRequest):
        checked = validate_template(req)
        if not checked["valid"]:
            return JSONResponse(status_code=422, content={"detail": "模板校验未通过", "errors": checked["errors"]})

        template = checked["normalized_template"]
        if req.contents.keys() - {row["id"] for row in template["regions"]}:
            raise ValueError("填写内容含有模板外的区域编号")
        blocks, warnings = {}, []
        for row in template["regions"]:
            region_id = row["id"]
            raw = req.contents.get(region_id, "")
            compiled = compile_region_content(raw, row["kind"])
            block = compiled["handwritten_lab_block"]
            if compiled.get("has_math"):
                block.update(raw_text=raw, segments=compiled["segments"])
                warnings.append({"region_id": region_id, "message": "此区含文本和 LaTeX 混排，旧版只会读取文本字段"})
            blocks[region_id] = block
        return dict(template=template, content={"blocks": blocks}, warnings=warnings,
                    handwritten_lab_compatible=not warnings)

    @app.post("/api/latex/validate")
    def validate_latex(req: LatexValidateRequest):
        return validate_latex_snippet(req.raw_text, req.region_kind)

    def _attach_glyph_patch(ink, options: dict, layout: dict | None = None):
        """按需将个人笔迹补丁附加到本次渲染字源副本，缺失补丁时返回明确 404。"""
        patch_id = options.get("glyph_patch_id") or (layout.get("glyph_patch_id") if isinstance(layout, dict) else None)
        if not patch_id:
            return ink
        try:
            return glyph_patch.attach_glyph_patch(ink, patch_id, data_dir=resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"个人笔迹补丁不存在：{patch_id}") from exc

    @app.post("/api/preflight")
    def preflight(req: RenderRequest):
        doc = store.get_doc(req.doc_id)
        options = req.options.model_dump()
        ink = font_registry.load_studio_ink(req.body_font_id, req.math_font_id, fonts,
                                            glyph_style=req.options.glyph_style.model_dump())
        ink = _attach_glyph_patch(ink, options)
        return rhythm_renderer.preflight_document(
            doc.pdf_bytes, req.template, req.contents, ink, options, data_dir=resolved_data_dir,
        )

    def render(req: RenderRequest) -> StoredRender:
        """执行模板填充渲染及纸墨仿真，并按请求指纹缓存结果。"""
        doc = store.get_doc(req.doc_id)
        options = req.options.model_dump()
        ink = font_registry.load_studio_ink(req.body_font_id, req.math_font_id, fonts,
                                            glyph_style=req.options.glyph_style.model_dump())
        ink = _attach_glyph_patch(ink, options)
        realism = req.realism.model_dump()
        payload = (doc.doc_id, req.template, req.contents, options, realism, req.allow_draft, req.dpi,
                   font_registry.render_font_signature(ink))
        try:
            serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except ValueError as exc:
            raise ValueError("渲染请求含有非有限数值") from exc
        cache_key = sha256(serialized.encode("utf-8")).hexdigest()

        def build():
            """生成自由整页 PDF 及审计数表供缓存存储。"""
            pdf, audit = rhythm_renderer.render_document_pdf(
                doc.pdf_bytes, req.template, req.contents, ink, options,
                allow_preview_fallback=req.allow_draft, data_dir=resolved_data_dir,
            )
            if realism["paper"] != "none" or realism["imaging"] != "none":
                pdf = paper_realism.apply_template_realism_pdf(
                    pdf,
                    paper=realism["paper"],
                    imaging=realism["imaging"],
                    dpi=req.dpi,
                    seed=options["seed"],
                )
            report = audit["preflight"]
            audit = _compact_audit({key: value for key, value in audit.items() if key != "preflight"})
            audit["realism"] = realism
            return doc.doc_id, pdf, audit, report, doc.page_count

        with render_lock:
            return store.get_or_put_render(cache_key, build)

    @app.post("/api/render")
    def render_pdf(req: RenderRequest):
        result = render(req)
        return dict(render_id=result.render_id, doc_id=result.doc_id, page_count=result.page_count,
                    render_ms=result.render_ms, preflight=result.preflight, audit=result.audit)

    @app.get("/api/renders/{render_id}/pages/{page_number}.png", response_class=Response)
    def render_page(render_id: str, page_number: int, dpi: int = Query(150, ge=72, le=300)):
        """渲染模板指定页的 PNG 预览图。"""
        stored, _ = get_render_with_paper(render_id)
        data = rhythm_renderer.render_pdf_page_png(stored.pdf_bytes, page_number, dpi)
        return Response(data, media_type="image/png")

    @app.get("/api/renders/{render_id}/download.pdf", response_class=Response)
    def download_pdf(render_id: str, allow_draft: Literal["true", "false"] = "false"):
        """下载模板模式的渲染成品 PDF。"""
        stored, _ = get_render_with_paper(render_id)
        return _attachment(stored, "pdf", allow_draft=allow_draft == "true")

    @app.get("/api/renders/{render_id}/download-pages.zip", response_class=Response)
    def download_pages(render_id: str, dpi: int = Query(200, ge=96, le=300),
                       allow_draft: Literal["true", "false"] = "false"):
        """将模板渲染结果的各页导出为 PNG 压缩包。"""
        stored, _ = get_render_with_paper(render_id)
        return _attachment(stored, "zip", dpi, allow_draft=allow_draft == "true")

    @app.post("/api/export/pdf", response_class=Response)
    def export_pdf(req: ExportRenderRequest):
        return _attachment(render(req), "pdf", allow_draft=req.allow_draft)

    @app.post("/api/export/png-zip", response_class=Response)
    def export_pages(req: ExportRenderRequest, dpi: int | None = Query(None, ge=72, le=300)):
        # 兼容仅通过查询参数传递分辨率的旧客户端。
        if dpi is not None:
            req = req.model_copy(update={"dpi": dpi})
        return _attachment(render(req), "zip", req.dpi, allow_draft=req.allow_draft)

    def require_paper(paper_id: str) -> paper_library.PaperProfile:
        """读取自定义纸张，并为已删除或未导入的纸张返回明确提示。"""
        try:
            return paper_library.get_paper(paper_id, resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张不存在：{paper_id}") from exc

    @app.get("/api/papers")
    def list_custom_papers():
        """列出当前数据目录中的自定义纸张。"""
        return {"papers": [_paper_dto(profile) for profile in paper_library.list_papers(resolved_data_dir)]}

    @app.post("/api/papers")
    async def create_custom_paper(
        request: Request,
        filename: str | None = None,
        x_filename: str | None = Header(default=None),
        name: str | None = None,
        page_mode: Literal["auto", "uniform", "first_and_continuation", "pool"] = "auto",
        pool_order: paper_library.PoolOrder = "sequential",
        size_mode: paper_library.SizeMode = "match_source",
        geometry_mode: paper_library.GeometryMode = "flat",
        add_paper_texture: bool | None = None,
        match_lighting_field: bool = True,
    ):
        """以指定几何模式从原始文件或 Base64 文件创建纸张。"""
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type == "application/octet-stream":
            filename, data = await _read_upload(request, filename, x_filename, paper_library.MAX_ASSET_BYTES, "纸张底图")
            settings = dict(
                name=Path(filename).stem if name is None else name, page_mode=page_mode, pool_order=pool_order,
                size_mode=size_mode, geometry_mode=geometry_mode,
                add_paper_texture=add_paper_texture, match_lighting_field=match_lighting_field,
            )
            files = [(filename, data)]
        else:
            upload = _PaperCreateRequest.model_validate_json(await _read_paper_json(request))
            settings = upload.model_dump(exclude={"files"})
            files = [_decode_base64_upload(file, paper_library.MAX_ASSET_BYTES, "纸张底图") for file in upload.files]
        profile = await run_in_threadpool(paper_library.create_paper, files=files, data_dir=resolved_data_dir, **settings)
        return {"paper": _paper_dto(profile)}

    @app.post("/api/papers/import", openapi_extra=_UPLOAD_DOC)
    async def import_custom_paper(request: Request, filename: str | None = None,
                                  x_filename: str | None = Header(default=None)):
        """从原始 ZIP 或 Base64 文件导入纸张分享包。"""
        # 分享包由清单识别，原始请求无需另行传入文件名。
        _, data = await _read_upload(
            request, filename, x_filename or "paper.inkpaper.zip", paper_library.MAX_PACKAGE_UNCOMPRESSED_BYTES,
            "纸张分享包", json_body_limit=_MAX_PAPER_IMPORT_JSON_BYTES,
        )
        profile = await run_in_threadpool(paper_library.import_paper_package, data, resolved_data_dir)
        return {"paper": _paper_dto(profile)}

    @app.patch("/api/papers/{paper_id}")
    async def update_custom_paper(paper_id: str, request: Request):
        """局部更新纸张配置、推荐版式、底图文件和槽位标定。"""
        paper_library.validate_paper_id(paper_id)
        upload = _PaperUpdateRequest.model_validate_json(await _read_paper_json(request))
        settings = upload.model_dump(exclude_unset=True, exclude={"first_file", "continuation_file", "pool_files"})
        for key in ("first_file", "continuation_file"):
            file = getattr(upload, key)
            if file is not None:
                settings[key] = _decode_base64_upload(file, paper_library.MAX_ASSET_BYTES, "纸张底图")
        if upload.pool_files is not None:
            settings["pool_files"] = [
                _decode_base64_upload(file, paper_library.MAX_ASSET_BYTES, "纸张底图") for file in upload.pool_files
            ]
        try:
            profile = await run_in_threadpool(paper_library.update_paper, paper_id, data_dir=resolved_data_dir, **settings)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张不存在：{paper_id}") from exc
        return {"paper": _paper_dto(profile)}

    @app.delete("/api/papers/{paper_id}")
    def delete_custom_paper(paper_id: str):
        """删除纸张配置和失去引用的底图文件。"""
        paper_library.validate_paper_id(paper_id)
        if not paper_library.delete_paper(paper_id, resolved_data_dir):
            raise HTTPException(404, f"自定义纸张不存在：{paper_id}")
        return {"deleted": True, "paper_id": paper_id}

    @app.post("/api/papers/{paper_id}/detect-quad")
    async def detect_custom_paper_quad(paper_id: str, req: _PaperDetectRequest):
        """检测指定槽位的四角，并返回可用于曲线标定的默认边中点。"""
        try:
            quad = await run_in_threadpool(
                paper_library.detect_paper_slot_quad, paper_id, req.slot, req.index,
                source=req.source, data_dir=resolved_data_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张或底图不存在：{paper_id}") from exc
        return {"quad": quad, "curve_midpoints": default_curve_midpoints(quad)}

    @app.post("/api/papers/{paper_id}/rectify")
    async def rectify_custom_paper(paper_id: str, req: _PaperRectifyRequest):
        """从未裁切来源生成指定槽位的母版，并返回电子扫描报告。"""
        try:
            profile, scan_report = await run_in_threadpool(
                paper_library.rectify_paper_slot_with_report, paper_id, req.quad, slot=req.slot, slot_index=req.index,
                flatten_lighting=req.flatten_lighting, data_dir=resolved_data_dir, mode=req.mode,
                bleach_strength=req.bleach_strength, straighten_lines=req.straighten_lines,
                redraw_lines=req.redraw_lines, auto_apply_layout=req.auto_apply_layout,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张或底图不存在：{paper_id}") from exc
        return {"paper": _paper_dto(profile), "scan_report": scan_report}

    @app.post("/api/papers/{paper_id}/restore-raw")
    async def restore_custom_paper_raw(paper_id: str, req: _PaperSlotRequest):
        """将指定槽位恢复到拉直前的底图。"""
        try:
            profile = await run_in_threadpool(
                paper_library.restore_paper_slot_raw, paper_id, slot=req.slot, slot_index=req.index,
                data_dir=resolved_data_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张或底图不存在：{paper_id}") from exc
        return {"paper": _paper_dto(profile)}

    @app.get("/api/papers/{paper_id}/preview", response_class=Response)
    def preview_custom_paper(
        paper_id: str,
        slot: paper_library.SlotName = "first",
        index: int = Query(0, ge=0, le=paper_library.MAX_POOL_ASSETS - 1),
        max_width: int = Query(1200, ge=120, le=2400),
        source: Literal["active", "raw"] = "active",
    ):
        """预览所选槽位的激活底图或原图，并返回对应物理尺寸。"""
        profile = require_paper(paper_id)
        if slot == "first":
            asset = profile.first_asset or (profile.pool_assets[0] if profile.pool_assets else None)
        elif slot == "continuation":
            asset = profile.continuation_asset or profile.first_asset
        else:
            if not profile.pool_assets:
                raise ValueError("纸张没有轮换池底图")
            asset = profile.pool_assets[index % len(profile.pool_assets)]
        if asset is None:
            raise ValueError("纸张缺少所选槽位的底图")

        original = asset.geometry.raw_source if source == "raw" and asset.geometry is not None else None
        if original is not None:
            asset = paper_library.PaperAssetRef.model_validate(original.model_dump())
        preview_profile = profile.model_copy(update=dict(
            page_mode="uniform", first_asset=asset, continuation_asset=None, pool_assets=[], add_paper_texture=False,
            size_mode="match_source" if original is not None else profile.size_mode,
        ))
        # 原图预览使用源页的尺寸和比例，避免 A4 裁满影响标定坐标。
        if original is not None:
            width_pt, height_pt = original.width_pt, original.height_pt
        else:
            width_pt, height_pt = paper_library.resolve_paper_page_size_pt(preview_profile, 1)
        dpi = max(72, min(200, round(max_width * 72 / width_pt)))
        width_px, height_px = round(width_pt * dpi / 72), round(height_pt * dpi / 72)
        pixel_limit = paper_realism._MAX_REALISM_PIXELS
        if width_px * height_px > pixel_limit:
            dpi = int(dpi * sqrt(pixel_limit / (width_px * height_px)))
            width_px, height_px = round(width_pt * dpi / 72), round(height_pt * dpi / 72)
            # 整数取整后仍可能超过像素预算，再降一档分辨率。
            if width_px * height_px > pixel_limit:
                dpi -= 1
                width_px, height_px = round(width_pt * dpi / 72), round(height_pt * dpi / 72)
        rgb = paper_realism.generate_custom_paper_background(
            width_px, height_px, preview_profile, dpi=dpi, seed=20261202, page_index=1, data_dir=resolved_data_dir,
        )
        image = paper_realism.downsample_image_max_width(Image.fromarray(rgb.astype("uint8")), max_width)
        output = BytesIO()
        image.save(output, format="PNG")
        return Response(output.getvalue(), media_type="image/png", headers={
            "X-Paper-Width-Pt": f"{width_pt:.4f}", "X-Paper-Height-Pt": f"{height_pt:.4f}",
        })

    @app.get("/api/papers/{paper_id}/export", response_class=Response)
    def export_custom_paper(paper_id: str):
        """下载纸张分享包，同时提供 ASCII 和 UTF-8 文件名。"""
        try:
            filename, data = paper_library.export_paper_package(paper_id, resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张不存在：{paper_id}") from exc
        ascii_name = f"{paper_id}.inkpaper.zip"
        utf8_name = quote(filename)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}",
        })

    @app.get("/api/papers/{paper_id}/blank", response_class=Response)
    def export_blank_custom_paper(
        paper_id: str,
        format: Literal["pdf", "png"] = "pdf",
        slot: paper_library.SlotName = "first",
        index: int = Query(0, ge=0, le=paper_library.MAX_POOL_ASSETS - 1),
        dpi: int = Query(300, ge=150, le=300),
    ):
        """下载空白 PDF 或指定槽位的 PNG，并提供两种文件名编码。"""
        try:
            filename, data = paper_library.export_blank_paper(
                paper_id, fmt=format, slot=slot, slot_index=index, dpi=dpi, data_dir=resolved_data_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, f"自定义纸张或底图不存在：{paper_id}") from exc
        ascii_name = f"{paper_id}-blank.{format}"
        utf8_name = quote(filename, safe="")
        return Response(data, media_type="application/pdf" if format == "pdf" else "image/png", headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}",
        })

    def _resolve_custom_paper_for_request(realism_dict: dict) -> paper_library.PaperProfile | None:
        """解析自由整页请求中的自定义纸张引用。"""
        if realism_dict.get("paper") != "custom":
            return None
        paper_id = realism_dict.get("custom_paper_id")
        if not paper_id:
            raise ValueError("使用自定义纸张时必须提供 custom_paper_id")
        return require_paper(paper_id)

    @app.get("/api/freeform/sample")
    def load_freeform_sample():
        return {**build_freeform_sample(), "ai_prompt_template": AI_PROMPT_TEMPLATE}

    @app.post("/api/freeform/normalize")
    def normalize_freeform(req: FreeformNormalizeRequest):
        """离线清洗粘贴的网页答案。"""
        return normalize_ai_markdown(**req.model_dump())

    @app.post("/api/freeform/preflight")
    def freeform_preflight(req: FreeformRenderRequest):
        """按所选自定义纸张物理尺寸执行自由整页预检。"""
        profile = _resolve_custom_paper_for_request(req.realism.model_dump())
        layout = _custom_paper_layout(req.layout.model_dump(), profile, seed=req.options.seed)
        options = req.options.model_dump()
        ink = font_registry.load_studio_ink(req.body_font_id, req.math_font_id, fonts,
                                            glyph_style=req.options.glyph_style.model_dump())
        ink = _attach_glyph_patch(ink, options, layout)
        tweaks = freeform_renderer.normalize_tweaks({k: v.model_dump() for k, v in req.tweaks.items()})
        return freeform_renderer.preflight_freeform(
            req.markdown, ink, options, layout, tweaks=tweaks, data_dir=resolved_data_dir,
        )

    def render_freeform(req: FreeformRenderRequest) -> tuple[StoredRender, PaperSnapshot | None]:
        """渲染自由整页矢量 PDF 并绑定对应自定义纸张快照缓存。"""
        realism = req.realism.model_dump()
        snapshot = None
        if req.realism.paper == "custom":
            paper_id = req.realism.custom_paper_id
            if not paper_id:
                raise ValueError("使用自定义纸张时必须提供 custom_paper_id")
            with render_lock:
                cached_assets = {name: raw for _, assets in paper_snapshots.values() for name, raw in assets.items()}
            try:
                snapshot = paper_library.get_paper_snapshot(paper_id, cached_assets, resolved_data_dir)
            except FileNotFoundError as exc:
                raise HTTPException(404, f"自定义纸张或底图不存在：{paper_id}") from exc
            del cached_assets
        profile = snapshot[0] if snapshot is not None else None
        layout = _custom_paper_layout(req.layout.model_dump(), profile, seed=req.options.seed)
        fingerprint = paper_library.compute_paper_fingerprint(profile) if profile is not None else None
        paper_version = (profile.updated_at, fingerprint) if profile is not None else None
        # 纸张更新时间精确到秒，单独纳入名称可避免同一秒改名后沿用旧审计。
        paper_name = profile.name if profile is not None else None
        options = req.options.model_dump()
        ink = font_registry.load_studio_ink(req.body_font_id, req.math_font_id, fonts,
                                            glyph_style=req.options.glyph_style.model_dump())
        ink = _attach_glyph_patch(ink, options, layout)
        tweaks = freeform_renderer.normalize_tweaks({k: v.model_dump() for k, v in req.tweaks.items()})
        payload = (
            "freeform",
            req.markdown,
            options,
            layout,
            realism,
            paper_version,
            paper_name,
            tweaks,
            req.allow_draft,
            font_registry.render_font_signature(ink),
        )
        try:
            serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except ValueError as exc:
            raise ValueError("自由作业渲染请求含有非有限数值") from exc
        cache_key = sha256(serialized.encode("utf-8")).hexdigest()

        def build():
            """生成自由整页 PDF 及审计数表供缓存存储。"""
            pdf, result = freeform_renderer.render_freeform_pdf(
                req.markdown, ink, options, layout, tweaks=tweaks,
                allow_preview_fallback=req.allow_draft, data_dir=resolved_data_dir,
            )
            report = result["preflight"]
            audit = dict(result["audit"], realism=realism, seed=options["seed"])
            if profile is not None:
                audit.update(custom_paper_name=profile.name, custom_paper_fingerprint=fingerprint)
            return "freeform", pdf, audit, report, report["page_count"]

        with render_lock:
            stored = store.get_or_put_render(cache_key, build)
            if snapshot is not None:
                snapshot = paper_snapshots.setdefault(stored.render_id, snapshot)
                paper_snapshots.move_to_end(stored.render_id)
                if len(paper_snapshots) > store.max_renders:
                    paper_snapshots.popitem(last=False)
            return stored, snapshot

    @app.post("/api/freeform/render")
    def freeform_render_api(req: FreeformRenderRequest):
        """执行自由整页渲染并返回缓存渲染编号与预检摘要。"""
        result, _ = render_freeform(req)
        return dict(
            render_id=result.render_id,
            mode="freeform",
            page_count=result.page_count,
            render_ms=result.render_ms,
            preflight=result.preflight,
            overflow_warnings=result.preflight.get("overflow_warnings", []),
            audit=result.audit,
        )

    @app.get("/api/freeform/renders/{render_id}/pages/{page_number}.png", response_class=Response)
    def freeform_render_page(
        render_id: str,
        page_number: int,
        dpi: int = Query(150, ge=72, le=300),
        layer: Literal["realism", "vector"] = "realism",
        max_width: int | None = Query(None, ge=240, le=3000),
    ):
        """渲染指定页的矢量图层或采用实际版式的纸墨预览。"""
        stored, snapshot = get_render_with_paper(render_id)
        if stored.doc_id != "freeform":
            raise HTTPException(404, "指定的自由作业渲染不存在")
        if layer == "vector":
            data = rhythm_renderer.render_pdf_page_png(stored.pdf_bytes, page_number, dpi)
            if max_width is not None:
                data = paper_realism.downsample_png_max_width(data, max_width)
            return Response(data, media_type="image/png")
        realism = stored.audit.get("realism", {})
        layout = stored.audit.get("layout", {})
        header_h = layout.get("header_height_pt", 26.0) if stored.audit.get("header") and layout.get("header_placement", "above") == "above" else 0.0
        snap_y1 = _snap_first_line_for_page(layout, stored.audit.get("header", ""), page_number)
        with paper_library.use_paper_snapshot_assets(snapshot[1] if snapshot is not None else None):
            data = paper_realism.render_realism_page_png(
                stored.pdf_bytes,
                page_number,
                paper=realism.get("paper", "none"),
                imaging=realism.get("imaging", "none"),
                custom_paper=snapshot[0] if snapshot is not None else None,
                dpi=dpi,
                leading_pt=layout.get("leading_pt", 24.5),
                top_margin_pt=layout.get("margin_top_pt", 22.0),
                first_page_margin_top_pt=layout.get("first_page_margin_top_pt"),
                snap_first_line_pt=snap_y1,
                header_height_pt=header_h,
                left_margin_pt=layout.get("margin_x_pt", 28.0),
                seed=stored.audit.get("seed", 20261202),
                max_width=max_width,
            )
        return Response(data, media_type="image/png")

    @app.post("/api/freeform/export/pdf", response_class=Response)
    def freeform_export_pdf(req: FreeformExportRequest, dpi: int = Query(200, ge=96, le=300)):
        """按实际首页和续页版式导出自由整页 PDF。"""
        stored, snapshot = render_freeform(req)
        draft = not stored.preflight["ok"]
        if draft and not req.allow_draft:
            return JSONResponse(
                status_code=422,
                content={"detail": "自由作业草稿未通过预检", "preflight": stored.preflight},
            )
        if req.layer == "vector" or (req.realism.paper == "none" and req.realism.imaging == "none"):
            data = stored.pdf_bytes
        else:
            layout = stored.audit.get("layout", {})
            header = stored.audit.get("header", "")
            header_h = layout.get("header_height_pt", 26.0) if header and layout.get("header_placement", "above") == "above" else 0.0
            with paper_library.use_paper_snapshot_assets(snapshot[1] if snapshot is not None else None):
                data = paper_realism.render_realism_pdf(
                    stored.pdf_bytes,
                    paper=req.realism.paper,
                    imaging=req.realism.imaging,
                    custom_paper=snapshot[0] if snapshot is not None else None,
                    dpi=dpi,
                    leading_pt=layout.get("leading_pt", 24.5),
                    top_margin_pt=layout.get("margin_top_pt", 22.0),
                    first_page_margin_top_pt=layout.get("first_page_margin_top_pt"),
                    snap_first_line_pt=_snap_first_line_for_page(layout, header, 2),
                    first_page_snap_first_line_pt=_snap_first_line_for_page(layout, header, 1),
                    header_height_pt=header_h,
                    left_margin_pt=layout.get("margin_x_pt", 28.0),
                    seed=req.options.seed,
                )
        suffix = "-draft" if draft else ""
        return Response(
            data,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="inkdraft-freeform-{stored.render_id}{suffix}.pdf"'},
        )

    @app.post("/api/freeform/export/png-zip", response_class=Response)
    def freeform_export_pages(req: FreeformExportRequest, dpi: int = Query(200, ge=96, le=300)):
        """按实际首页和续页版式导出自由整页 PNG 压缩包。"""
        stored, snapshot = render_freeform(req)
        draft = not stored.preflight["ok"]
        if draft and not req.allow_draft:
            return JSONResponse(
                status_code=422,
                content={"detail": "自由作业草稿未通过预检", "preflight": stored.preflight},
            )
        if req.layer == "vector":
            data = rhythm_renderer.export_pdf_pages_png_zip(stored.pdf_bytes, dpi)
        else:
            layout = stored.audit.get("layout", {})
            header = stored.audit.get("header", "")
            header_h = layout.get("header_height_pt", 26.0) if header and layout.get("header_placement", "above") == "above" else 0.0
            with paper_library.use_paper_snapshot_assets(snapshot[1] if snapshot is not None else None):
                data = paper_realism.export_realism_png_zip(
                    stored.pdf_bytes,
                    paper=req.realism.paper,
                    imaging=req.realism.imaging,
                    custom_paper=snapshot[0] if snapshot is not None else None,
                    dpi=dpi,
                    leading_pt=layout.get("leading_pt", 24.5),
                    top_margin_pt=layout.get("margin_top_pt", 22.0),
                    first_page_margin_top_pt=layout.get("first_page_margin_top_pt"),
                    snap_first_line_pt=_snap_first_line_for_page(layout, header, 2),
                    first_page_snap_first_line_pt=_snap_first_line_for_page(layout, header, 1),
                    header_height_pt=header_h,
                    left_margin_pt=layout.get("margin_x_pt", 28.0),
                    seed=req.options.seed,
                )
        suffix = "-draft" if draft else ""
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="inkdraft-freeform-{stored.render_id}{suffix}.zip"'},
        )

    @app.get("/api/fonts")
    def list_fonts():
        return dict(fonts_dir_label="fonts/", installed=font_registry.list_installed_fonts(fonts),
                    catalog=font_registry.list_catalog_with_status(fonts))

    @app.post("/api/fonts/catalog/{font_id}/download")
    def download_font(font_id: str):
        return font_registry.download_catalog_font(font_id, fonts)

    @app.post("/api/fonts/upload", openapi_extra=_UPLOAD_DOC)
    async def upload_font(request: Request, filename: str | None = None,
                          x_filename: str | None = Header(default=None)):
        filename, data = await _read_upload(request, filename, x_filename, font_registry.MAX_FONT_BYTES, "字体")
        return await run_in_threadpool(font_registry.upload_user_font, filename, data, fonts)

    @app.delete("/api/fonts/{font_id}")
    def delete_font(font_id: str):
        if not font_registry.delete_user_font(font_id, fonts):
            raise HTTPException(404, "指定的字体未安装")
        return {"deleted": True, "font_id": font_id}

    @app.post("/api/fonts/doctor")
    def diagnose_fonts(req: DoctorRequest):
        return font_registry.doctor_fonts(fonts, req.font_id, req.probe_text)

    @app.post("/api/fonts/audit")
    async def audit_font(request: Request, filename: str | None = None,
                         x_filename: str | None = Header(default=None),
                         pack_id: str | None = None, label: str | None = None):
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type == "application/octet-stream":
            fname, data = await _read_upload(request, filename, x_filename, font_registry.MAX_FONT_BYTES, "字体")
            report = await run_in_threadpool(font_onboard.audit_font_bytes, data, fname)
            result: dict = {"report": report}
            if pack_id:
                result["public_profile"] = font_onboard.build_public_font_profile(report, pack_id, label=label)
            return result

        raw_body = await request.body()
        try:
            parsed = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError as exc:
            raise ValueError("字体审计请求须为合法 JSON") from exc

        if isinstance(parsed, dict) and "content_base64" in parsed:
            upload = Base64UploadRequest.model_validate(parsed)
            try:
                data = base64.b64decode(upload.content_base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("content_base64 不是有效的 Base64 内容") from exc
            if len(data) > font_registry.MAX_FONT_BYTES:
                raise ValueError("字体文件过大")
            report = await run_in_threadpool(font_onboard.audit_font_bytes, data, upload.filename)
            result = {"report": report}
            effective_pack_id = pack_id or (parsed.get("pack_id") if isinstance(parsed.get("pack_id"), str) else None)
            effective_label = label or (parsed.get("label") if isinstance(parsed.get("label"), str) else None)
            if effective_pack_id:
                result["public_profile"] = font_onboard.build_public_font_profile(report, effective_pack_id, label=effective_label)
            return result

        req = FontAuditRequest.model_validate(parsed)
        if not req.font_id:
            raise ValueError("请指定已安装 font_id 或上传字体文件")
        installed = font_registry.list_installed_fonts(fonts)
        matched = next((item for item in installed if item["id"] == req.font_id or item["filename"] == req.font_id), None)
        if matched is None:
            raise HTTPException(404, "指定的字体未安装")
        target_path = font_registry._path(fonts, matched["filename"])
        report = await run_in_threadpool(font_onboard.inspect_font_file, target_path)
        result = {"report": report}
        if req.pack_id:
            result["public_profile"] = font_onboard.build_public_font_profile(report, req.pack_id, label=req.label)
        return result

    # --- `.inkdraft.json` v1.0 工程持久化路由 ---

    @app.get("/api/presets")
    def list_presets(name: str | None = None) -> dict[str, list[StylePreset]]:
        """列出共享风格预设，支持按名称匹配。"""
        return {"presets": project_store.list_style_presets(resolved_data_dir, name=name)}

    @app.post("/api/presets")
    def save_presets(payload: StylePreset | StylePresetBatch) -> dict[str, list[StylePreset]]:
        """保存单条预设或批量合并浏览器旧预设。"""
        batch = payload if isinstance(payload, StylePresetBatch) else StylePresetBatch(presets=[payload])
        return {"presets": project_store.save_style_presets(batch.presets, resolved_data_dir, migrate=batch.migrate)}

    @app.delete("/api/presets/{preset_id}")
    def remove_preset(preset_id: PresetId) -> dict[str, list[StylePreset]]:
        """删除指定预设并返回最新列表。"""
        return {"presets": project_store.delete_style_preset(preset_id, resolved_data_dir)}

    def restore_asset(asset: project_store.ProjectAsset) -> StoredDocument:
        """将经过摘要验证的附件重新载入当前工作区。"""
        raw = project_store.load_project_asset(asset, resolved_data_dir)
        add_document = store.add_pdf if asset.source_kind == "pdf" else store.add_image
        return add_document(asset.filename, raw)

    @app.post("/api/documents/{doc_id}/persist")
    def persist_document(doc_id: str):
        """为自动草稿落盘当前底图并返回可跨重启使用的引用。"""
        return {"asset": project_store.save_project_asset(store.get_doc(doc_id), resolved_data_dir)}

    @app.post("/api/documents/restore")
    def restore_document(asset: project_store.ProjectAsset):
        """从本地附件引用恢复草稿或导入工程的底图。"""
        doc = restore_asset(asset)
        return dict(_document_info(doc), source_kind=doc.source_kind)

    @app.get("/api/projects")
    def list_saved_projects():
        return {"projects": project_store.list_projects(resolved_data_dir)}

    @app.post("/api/projects")
    def save_saved_project(payload: dict):
        """保存工程，并为工作区中与工程摘要匹配的底图落盘。"""
        normalized = project_store.validate_project_payload(payload)
        template = normalized["template"]
        if template is not None:
            ref = template["doc"]
            try:
                doc = store.get_doc(ref["doc_id"]) if ref["doc_id"] else None
            except KeyError:
                doc = None  # 旧工程可继续使用磁盘附件或手动补传。
            if doc is not None and doc.source_sha256 == ref["source_sha256"]:
                template["asset"] = project_store.save_project_asset(doc, resolved_data_dir).model_dump()
        saved = project_store.save_project(normalized, resolved_data_dir)
        return {"project": saved}

    @app.post("/api/projects/validate")
    def validate_saved_project(payload: dict):
        validated = project_store.validate_project_payload(payload)
        return {"valid": True, "project": validated}

    @app.get("/api/projects/{project_id}")
    def get_saved_project(project_id: str):
        """读取工程，恢复可用底图并提示已删除的自定义纸张。"""
        try:
            project = project_store.load_project(project_id, resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"工程不存在：{project_id}") from exc
        response = {"project": project}
        settings = project[project["mode"]] or {}
        realism = settings.get("realism", {})
        paper_id = realism.get("custom_paper_id")
        if realism.get("paper") == "custom" and paper_id:
            try:
                paper_library.get_paper(paper_id, resolved_data_dir)
            except FileNotFoundError:
                response["warnings"] = [f"工程引用的自定义纸张「{paper_id}」已删除，可改选其他纸张或重新导入 .inkpaper.zip"]
        template = project["template"]
        if template and template["asset"]:
            try:
                doc = restore_asset(project_store.ProjectAsset.model_validate(template["asset"]))
            except (FileNotFoundError, ValueError):
                # 附件不可读时仍允许打开工程，前端保留手动补传入口。
                return response
            info = dict(_document_info(doc), source_kind=doc.source_kind)
            if doc.source_sha256 == template["doc"]["source_sha256"]:
                template["doc"] = info
        return response

    @app.delete("/api/projects/{project_id}")
    def remove_saved_project(project_id: str):
        deleted = project_store.delete_project(project_id, resolved_data_dir)
        return {"deleted": deleted, "project_id": project_id}

    # --- 手绘实验图表 / 记录表预览与导出路由 ---

    def _resolve_optional_font_path(font_id: str | None) -> Path | None:
        if not font_id:
            return None
        try:
            return font_registry._by_id(font_id, fonts)[0]
        except (FileNotFoundError, ValueError):
            return None

    @app.post("/api/handchart/preview")
    def preview_hand_chart(req: HandChartPreviewRequest):
        """渲染手绘坐标曲线图或手写实验记录表，支持返回 300 DPI 透明 PNG 或含代码块的 JSON。"""
        raw_input = req.spec if req.spec is not None else req.source
        if raw_input is None:
            raise ValueError("请提供 spec 配置对象或 source 文本数据")
        body_path = _resolve_optional_font_path(req.body_font_id)
        math_path = _resolve_optional_font_path(req.math_font_id)
        if body_path is None:
            installed = font_registry.list_installed_fonts(fonts)
            preferred = next((f for f in installed if f.get("recommended_for_body")), installed[0] if installed else None)
            if preferred:
                body_path = _resolve_optional_font_path(preferred["id"])
        if req.kind == "table":
            result = hand_chart.render_hand_table(
                raw_input, dpi=req.dpi, ink_color=req.ink_color, seed=req.seed,
                font_path=body_path, math_font_path=math_path,
            )
            markdown_block = hand_chart.format_hand_table_markdown(result.spec)
            filename = "inkdraft-handtable.png"
        else:
            result = hand_chart.render_hand_chart(
                raw_input, dpi=req.dpi, ink_color=req.ink_color, seed=req.seed,
                font_path=body_path, math_font_path=math_path,
            )
            markdown_block = hand_chart.format_hand_chart_markdown(result.spec)
            filename = "inkdraft-handchart.png"

        if req.response_format == "json":
            return {
                "kind": req.kind,
                "width_px": result.width_px,
                "height_px": result.height_px,
                "width_pt": result.width_pt,
                "height_pt": result.height_pt,
                "dpi": result.dpi,
                "fits": result.fits,
                "markdown_block": markdown_block,
                "image_base64": base64.b64encode(result.png_bytes).decode("ascii"),
            }
        return Response(
            result.png_bytes,
            media_type="image/png",
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "X-Chart-Width-Pt": f"{result.width_pt:.2f}",
                "X-Chart-Height-Pt": f"{result.height_pt:.2f}",
            },
        )

    # --- 轻量“个人笔迹补丁”采集、切字入库与管理路由 ---

    @app.get("/api/glyph-patches")
    def list_user_glyph_patches():
        """列出当前用户数据目录中已入库的个人笔迹补丁。"""
        return {"patches": glyph_patch.list_glyph_patches(resolved_data_dir)}

    @app.get("/api/glyph-patches/template-spec")
    def glyph_patch_template_spec():
        """返回 A4 采集纸的字符集与方格规范摘要。"""
        return glyph_patch.get_template_spec_summary()

    @app.get("/api/glyph-patches/template.pdf", response_class=Response)
    def download_glyph_patch_template():
        """生成并下载可打印的 A4 个人笔迹采集纸 PDF。"""
        pdf_bytes = glyph_patch.generate_collection_template_pdf()
        return Response(
            pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="inkdraft-glyph-template.pdf"'},
        )

    @app.post("/api/glyph-patches/import", openapi_extra=_UPLOAD_DOC)
    async def import_user_glyph_patch(
        request: Request,
        name: str = "我的个人笔迹",
        filename: str | None = None,
        x_filename: str | None = Header(default=None),
        bleach_strength: float = Query(0.72, ge=0.0, le=1.0),
    ):
        """接收采集纸实拍或扫描图，自动定位四角纠偏、切字去噪并落盘入库。"""
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type == "application/octet-stream":
            fname, data = await _read_upload(
                request, filename, x_filename or "sheet.png", glyph_patch._MAX_IMPORT_BYTES, "笔迹采集纸图像",
            )
            eff_name = name
            eff_bleach = bleach_strength
        else:
            body = await _read_limited_body(
                request,
                _MAX_GLYPH_PATCH_JSON_BYTES,
                HTTPException(413, "采集纸 Base64 请求体不得超过 48 MiB"),
            )
            upload = _GlyphPatchImportRequest.model_validate_json(body)
            fname, data = _decode_base64_upload(upload, glyph_patch._MAX_IMPORT_BYTES, "笔迹采集纸图像")
            eff_name = upload.name
            eff_bleach = upload.bleach_strength
        summary = await run_in_threadpool(
            glyph_patch.import_glyph_patch_from_bytes,
            data,
            name=eff_name,
            filename=fname,
            data_dir=resolved_data_dir,
            bleach_strength=eff_bleach,
        )
        return {"patch": summary}

    @app.get("/api/glyph-patches/{patch_id}")
    def get_user_glyph_patch(patch_id: str):
        """查询单个个人笔迹补丁的详细清单与已识别字符列表。"""
        try:
            detail = glyph_patch.get_glyph_patch(patch_id, resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"个人笔迹补丁不存在：{patch_id}") from exc
        return {"patch": detail}

    @app.get("/api/glyph-patches/{patch_id}/preview.png", response_class=Response)
    def preview_user_glyph_patch(patch_id: str):
        """返回指定个人笔迹补丁已切分字形的网格总览 PNG 预览。"""
        try:
            png = glyph_patch.render_patch_preview_png(patch_id, resolved_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, f"个人笔迹补丁不存在：{patch_id}") from exc
        return Response(png, media_type="image/png")

    @app.delete("/api/glyph-patches/{patch_id}")
    def remove_user_glyph_patch(patch_id: str):
        """删除指定个人笔迹补丁包。"""
        glyph_patch.validate_patch_id(patch_id)
        if not glyph_patch.delete_glyph_patch(patch_id, resolved_data_dir):
            raise HTTPException(404, f"个人笔迹补丁不存在：{patch_id}")
        return {"deleted": True, "patch_id": patch_id}

    # --- 双轨 AI：PromptEnvelope 复制流 + 可选 BYOK（Key 仅存系统 keyring）---

    @app.post("/api/ai/prompt-envelope")
    def build_ai_prompt_envelope(req: PromptEnvelopeBuildRequest):
        return byok_client.render_task_prompt(
            req.task_kind,
            req.source_text,
            overflow_summary=req.overflow_summary,
            max_chars=req.max_chars,
        )

    @app.post("/api/ai/parse-reply")
    def parse_ai_reply_text(req: AiParseReplyRequest):
        return byok_client.parse_ai_reply(
            req.raw_reply,
            auto_convert_plain_math=req.auto_convert_plain_math,
        )

    @app.get("/api/ai/byok/config")
    def get_byok_settings():
        return byok_client.load_byok_config(resolved_data_dir)

    @app.post("/api/ai/byok/config")
    def update_byok_settings(req: ByokConfigUpdateRequest):
        payload = req.model_dump(exclude={"api_key"})
        return byok_client.save_byok_config(
            payload,
            api_key=req.api_key,
            data_dir=resolved_data_dir,
        )

    @app.delete("/api/ai/byok/key")
    def delete_byok_key(provider: Literal["openai_compatible", "gemini"] = Query("openai_compatible")):
        deleted = byok_client.delete_byok_api_key(provider)
        return {"deleted": deleted, "provider": provider}

    @app.post("/api/ai/byok/run")
    async def run_byok_ai(req: ByokRunRequest):
        return await run_in_threadpool(
            byok_client.run_byok_task,
            req.task_kind,
            req.source_text,
            overflow_summary=req.overflow_summary,
            max_chars=req.max_chars,
            auto_convert_plain_math=req.auto_convert_plain_math,
            data_dir=resolved_data_dir,
        )

    if has_frontend:
        assets = static / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def home():
        if has_frontend:
            return FileResponse(index, media_type="text/html", headers=_HTML_NO_CACHE_HEADERS)
        return HTMLResponse(_PLACEHOLDER, headers=_HTML_NO_CACHE_HEADERS)

    return app


@cache
def _default_app():
    return create_app()


def __getattr__(name):
    if name == "app":
        return _default_app()
    raise AttributeError(name)
