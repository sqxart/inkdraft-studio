"""管理自定义纸张、处理扫描底图，并导出空白纸张和分享包。"""

from __future__ import annotations

import json
import math
import ntpath
import os
import random
import re
import stat
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from hashlib import sha256
from io import BytesIO
from numbers import Real
from pathlib import Path
from threading import RLock
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

import pymupdf
from PIL import Image, ImageOps
from pydantic import (
    BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StringConstraints, ValidationError,
    model_serializer, model_validator,
)

from . import paper_geometry, paper_scan
from .project_store import (
    MAX_PROJECT_BYTES,
    _RESERVED_WIN_NAMES,
    _SHA256_RE,
    _atomic_write_bytes,
    _check_no_secrets,
    _is_link_or_junction,
    _now_iso,
    get_user_data_dir,
)
from .rhythm_renderer import (
    DEFAULT_EXPORT_DPI,
    _PDF_LOCK,
    _has_certification_signature,
    _page_pixels,
    fillable_page_rects,
)
from .workspace_store import MAX_PDF_BYTES

A4_WIDTH_PT = 595.2756
A4_HEIGHT_PT = 841.8898
MIN_PAGE_WIDTH_PT = 180.0
MAX_PAGE_WIDTH_PT = 1200.0
MIN_PAGE_HEIGHT_PT = 180.0
MAX_PAGE_HEIGHT_PT = 1600.0
MAX_ASSET_BYTES = MAX_PDF_BYTES
MAX_PAPER_COUNT = 200
MAX_POOL_ASSETS = 32
MAX_PACKAGE_ENTRIES = 64
MAX_PACKAGE_UNCOMPRESSED_BYTES = 120 * 1024 * 1024

_PAPER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_IMPORT_SUFFIX_RE = re.compile(r"-import-[0-9]+$")
_SUPERSCRIPT_DEVICE_RE = re.compile(r"^(?:COM|LPT)[¹²³](?:\.|$)", re.I)
_ASSET_NAME_RE = re.compile(r"[0-9a-f]{64}\.(?:pdf|png|jpg|webp|bmp)")
_IMAGE_EXT = {"PNG": ".png", "JPEG": ".jpg", "MPO": ".jpg", "WEBP": ".webp", "BMP": ".bmp"}
_CONVERTIBLE_IMAGE_FORMATS = frozenset({"TIFF", "AVIF", "GIF"})
_HARD_BOMB_PIXELS = 220_000_000
_HARD_BOMB_DIM = 25_000
_NORMALIZE_MAX_EDGE = 4096
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1")
_PDF_MAX_PAGES = 500
_ZIP_CHUNK_BYTES = 64 * 1024
_IMAGE_OPEN_LOCK = RLock()
_CROPPED_GEOMETRY_MODES = ("rectified", "electronic_scan")
_SCAN_DPI = 200
_SCAN_FILENAMES = {".png": "electronic-scan.png", ".jpg": "electronic-scan.jpg"}

PageMode = Literal["uniform", "first_and_continuation", "pool"]
PoolOrder = Literal["sequential", "random_no_repeat"]
SizeMode = Literal["match_source", "a4_contain", "a4_cover"]
GeometryMode = Literal["flat", "rectified", "electronic_scan", "scene_warp"]
SlotName = Literal["first", "continuation", "pool"]
HeaderPlacement = Literal["above", "first_line", "hide"]
AssetExt = Literal[".pdf", ".png", ".jpg", ".webp", ".bmp"]
DataDir = Path | str | None
AssetFile = tuple[str, bytes]
_render_assets: ContextVar[dict[str, bytes] | None] = ContextVar("paper_render_assets", default=None)


def _require_bleach_strength_number(value: object) -> Real:
    """要求漂白强度为实数，拒绝布尔值及字符串。"""
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("漂白强度须为 0 到 1 之间的有限实数，且不能为布尔值")
    return value


BleachStrength = Annotated[
    float, Field(ge=0.0, le=1.0, allow_inf_nan=False), BeforeValidator(_require_bleach_strength_number),
]


def validate_paper_id(paper_id: str) -> str:
    """校验纸张编号，拒绝路径穿越及 Windows 保留设备名。"""
    if (not isinstance(paper_id, str) or not _PAPER_ID_RE.fullmatch(paper_id)
            or ".." in paper_id or _RESERVED_WIN_NAMES.match(paper_id)):
        raise ValueError("paper_id 仅允许 1~64 位字母、数字、点、下划线与短横线，且不能使用保留名称")
    return paper_id


def _validate_filename(filename: str) -> None:
    """确认用于展示的文件名不含路径或控制字符。"""
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 255
            or filename in {".", ".."} or any(c in filename for c in "/\\:")
            or any(unicodedata.category(c) == "Cc" for c in filename)):
        raise ValueError("纸张资产文件名必须是长度为 1~255 的普通文件名")


class RawSourceRef(BaseModel):
    """记录拉直前本地资产的内容摘要、源页和尺寸。"""

    model_config = ConfigDict(extra="forbid")

    sha256: str
    filename: str
    source_kind: Literal["pdf", "image"]
    ext: AssetExt
    page_count: int = Field(default=1, ge=1, le=_PDF_MAX_PAGES, strict=True)
    page_index: int = Field(default=1, ge=1, le=_PDF_MAX_PAGES, strict=True)
    width_pt: float = Field(gt=0, le=10000)
    height_pt: float = Field(gt=0, le=10000)
    pixel_width: int | None = Field(default=None, ge=1, le=20000)
    pixel_height: int | None = Field(default=None, ge=1, le=20000)

    @model_validator(mode="after")
    def _validate_asset(self) -> Self:
        """核对摘要格式、文件类型和页码范围。"""
        if not _SHA256_RE.fullmatch(self.sha256):
            raise ValueError("纸张资产摘要须为 64 位小写 SHA-256 十六进制字符串")
        _validate_filename(self.filename)
        if (self.ext == ".pdf") != (self.source_kind == "pdf"):
            raise ValueError("纸张资产类型与扩展名不符")
        if self.page_index > self.page_count:
            raise ValueError("纸张资产页码超出源文件页数")
        return self


class AssetGeometry(BaseModel):
    """记录源图标定、扫描设置及本地未裁切来源。"""

    model_config = ConfigDict(extra="forbid")

    quad: list[tuple[float, float]] | None = None
    curve_midpoints: list[tuple[float, float]] | None = None
    flatten_lighting: bool = False
    raw_source: RawSourceRef | None = None
    bleach_strength: BleachStrength = 0.65
    straighten_lines: StrictBool = True
    redraw_lines: StrictBool = False

    @model_serializer(mode="wrap")
    def _serialize_geometry(self, handler) -> dict:
        """省略默认扫描设置，保持旧标定的序列化和指纹。"""
        values = handler(self)
        if (self.bleach_strength, self.straighten_lines, self.redraw_lines) == (0.65, True, False):
            for field in ("bleach_strength", "straighten_lines", "redraw_lines"):
                values.pop(field, None)
        return values

    @model_validator(mode="after")
    def _validate_geometry(self) -> Self:
        """规范化四角坐标并检查曲线边缘是否折叠。"""
        quad = paper_geometry.validate_quad(self.quad) if self.quad is not None else None
        if quad is not None:
            self.quad = list(quad)
        if self.curve_midpoints is not None:
            if quad is None:
                raise ValueError("标定曲线边缘前须设置纸张四角")
            self.curve_midpoints = list(paper_geometry.validate_curve_midpoints(self.curve_midpoints, quad))
        return self


class PaperAssetRef(RawSourceRef):
    """记录槽位当前使用的底图及可选标定。"""

    geometry: AssetGeometry | None = None

    @model_serializer(mode="wrap")
    def _serialize_asset(self, handler) -> dict:
        """未标定的底图沿用 V1 资产字段。"""
        values = handler(self)
        if self.geometry is None:
            values.pop("geometry", None)
        return values


class PaperRecommendedLayout(BaseModel):
    """存储与纸张搭配的可选推荐版式，单位为点。"""

    model_config = ConfigDict(extra="forbid")

    margin_top_pt: float | None = Field(default=None, ge=12.0, le=240.0)
    first_page_margin_top_pt: float | None = Field(default=None, ge=12.0, le=320.0)
    margin_bottom_pt: float | None = Field(default=None, ge=12.0, le=180.0)
    margin_left_pt: float | None = Field(default=None, ge=12.0, le=120.0)
    margin_right_pt: float | None = Field(default=None, ge=12.0, le=120.0)
    leading_pt: float | None = Field(default=None, ge=14.0, le=50.0)
    text_size_pt: float | None = Field(default=None, ge=10.0, le=26.0)
    header_height_pt: float | None = Field(default=None, ge=18.0, le=48.0)
    snap_to_lines: bool | None = None
    baseline_offset_pt: float | None = Field(default=None, ge=-12.0, le=12.0)
    header_placement: HeaderPlacement | None = None


class PaperProfile(BaseModel):
    """存储纸张的资产槽位、排页方式和推荐版式。"""

    model_config = ConfigDict(extra="forbid")

    paper_id: str
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    created_at: str
    updated_at: str
    page_mode: PageMode = "uniform"
    pool_order: PoolOrder = "sequential"
    size_mode: SizeMode = "match_source"
    geometry_mode: GeometryMode = "flat"
    add_paper_texture: bool = False
    match_lighting_field: bool = True
    first_asset: PaperAssetRef | None = None
    continuation_asset: PaperAssetRef | None = None
    pool_assets: list[PaperAssetRef] = Field(default_factory=list, max_length=MAX_POOL_ASSETS)
    recommended_layout: PaperRecommendedLayout = Field(default_factory=PaperRecommendedLayout)

    @model_validator(mode="after")
    def _validate_profile(self) -> Self:
        """确认当前排页方式拥有必需的底图。"""
        validate_paper_id(self.paper_id)
        if self.page_mode == "pool":
            if not self.pool_assets:
                raise ValueError("轮换模式至少需要一张纸张底图")
        elif self.first_asset is None or (self.page_mode == "first_and_continuation" and self.continuation_asset is None):
            raise ValueError("纸张底图缺少首页或续页")
        return self

    @model_serializer(mode="wrap")
    def _serialize_profile(self, handler) -> dict:
        """默认平面纸张沿用 V1 的配置字段。"""
        values = handler(self)
        if self.geometry_mode == "flat":
            values.pop("geometry_mode", None)
        return values


class _SlotGeometryPatch(BaseModel):
    """校验槽位标识和可独立更新的几何字段。"""

    model_config = ConfigDict(extra="forbid")

    slot: SlotName = "first"
    index: int = Field(default=0, ge=0, le=MAX_POOL_ASSETS - 1)
    quad: list[tuple[float, float]] | None = None
    curve_midpoints: list[tuple[float, float]] | None = None
    flatten_lighting: bool | None = None
    clear: bool = False


class _PaperIndex(BaseModel):
    """描述磁盘索引的版本和纸张列表。"""

    model_config = ConfigDict(extra="forbid")

    schema_name: Literal["inkdraft/paper-index"] = Field(alias="schema")
    schema_version: Literal["1.0"]
    papers: list[PaperProfile] = Field(max_length=MAX_PAPER_COUNT)


class _PackageAsset(BaseModel):
    """描述分享包清单中的唯一文件摘要。"""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ext: AssetExt


class _PackageManifest(BaseModel):
    """描述分享包版本、导出时间、纸张配置和资产清单。"""

    model_config = ConfigDict(extra="forbid")

    schema_name: Literal["inkdraft/paper-package"] = Field(alias="schema")
    schema_version: Literal["1.0"]
    exported_at: str
    profile: PaperProfile
    assets: list[_PackageAsset] = Field(max_length=MAX_PACKAGE_ENTRIES - 1)

    @model_validator(mode="before")
    @classmethod
    def _reject_raw_sources(cls, values):
        """在解释资产元数据前拒绝分享包中的本地原图字段。"""
        profile = values.get("profile") if isinstance(values, dict) else None
        if isinstance(profile, dict):
            pool = profile.get("pool_assets")
            slots = [profile.get("first_asset"), profile.get("continuation_asset")]
            if isinstance(pool, list):
                slots.extend(pool)
            for asset in slots:
                geometry = asset.get("geometry") if isinstance(asset, dict) else None
                if isinstance(geometry, dict) and "raw_source" in geometry:
                    raise ValueError("纸张分享包不得包含未裁切原图引用")
        return values


def _clamp_page_size(width: float, height: float) -> tuple[float, float]:
    """优先等比放缩，在极端长宽比下将短边钳位到下限。"""
    max_scale = min(MAX_PAGE_WIDTH_PT / width, MAX_PAGE_HEIGHT_PT / height)
    min_scale = max(MIN_PAGE_WIDTH_PT / width, MIN_PAGE_HEIGHT_PT / height)
    scale = min(max(1.0, min_scale), max_scale)
    return (
        min(MAX_PAGE_WIDTH_PT, max(MIN_PAGE_WIDTH_PT, width * scale)),
        min(MAX_PAGE_HEIGHT_PT, max(MIN_PAGE_HEIGHT_PT, height * scale)),
    )


def _safe_dpi_pair(dpi_pair: object, orientation: int | None = None) -> tuple[float, float] | None:
    """将 DPI 元组安全转为有限浮点数，并在 EXIF 需要旋转 90/270 度时交换宽高方向。"""
    if not isinstance(dpi_pair, (tuple, list)) or len(dpi_pair) != 2:
        return None
    converted: list[float] = []
    for item in dpi_pair:
        try:
            val = float(item)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
        if not math.isfinite(val) or not 50 <= val <= 1200:
            return None
        converted.append(val)
    dx, dy = converted
    if orientation in (5, 6, 7, 8):
        return dy, dx
    return dx, dy


def _safe_exif_orientation(image: Image.Image) -> int | None:
    """安全读取 EXIF Orientation 标签，避免损坏元数据阻断图片解析。"""
    try:
        value = image.getexif().get(274)
        return int(value) if value is not None else None
    except Exception:
        return None


def _safe_exif_transpose(image: Image.Image) -> Image.Image:
    """先切至多帧图片首帧再做方向矫正；EXIF 异常时回退为原图副本。"""
    if getattr(image, "n_frames", 1) > 1:
        image.seek(0)
    try:
        return ImageOps.exif_transpose(image)
    except (OSError, SyntaxError, ValueError, TypeError, ZeroDivisionError):
        return image.copy()


def _is_heif_bytes(raw_bytes: bytes) -> bool:
    """检测苹果 HEIC/HEIF 容器魔数以给出可操作提示（排除兼容品牌含 mif1 的 AVIF）。"""
    if len(raw_bytes) < 16 or raw_bytes[4:8] != b"ftyp":
        return False
    major = raw_bytes[8:12]
    if major in (b"avif", b"avis"):
        return False
    compat = raw_bytes[12:32]
    if major in (b"mif1", b"msf1") and (b"avif" in compat or b"avis" in compat):
        return False
    return major in _HEIF_BRANDS


def _infer_image_page_pt(pixel_width: int, pixel_height: int, dpi_pair: object) -> tuple[float, float]:
    """使用可信 DPI 换算物理尺寸，否则以 A4 基准宽度推算。"""
    safe_dpi = _safe_dpi_pair(dpi_pair)
    if safe_dpi is not None:
        width = pixel_width * 72 / safe_dpi[0]
        height = pixel_height * 72 / safe_dpi[1]
        if 360 <= width <= 900 and 360 <= height <= 900:
            return width, height
    width = A4_WIDTH_PT if pixel_width <= pixel_height else A4_HEIGHT_PT
    return _clamp_page_size(width, width * pixel_height / pixel_width)


def _pdf_page_rects(pdf: pymupdf.Document) -> list[pymupdf.Rect]:
    """沿用模板 PDF 安全检查，并为纸张库使用独立页数上限。"""
    count = len(pdf)
    if not pdf.is_pdf or not 1 <= count <= _PDF_MAX_PAGES:
        raise ValueError("纸张 PDF 页数须在 1 到 500 之间")
    if count <= 200:
        return fillable_page_rects(pdf)

    # 纸张库允许更长的源文件，沿用原文档的权限、签名和像素限制。
    if (pdf.is_encrypted or pdf.needs_pass or pdf.metadata.get("encryption")
            or not pdf.permissions & pymupdf.PDF_PERM_MODIFY):
        raise ValueError("纸张 PDF 已加密或未授予修改权限")
    if _has_certification_signature(pdf):
        raise ValueError("纸张 PDF 含有数字认证签名")
    rects = [page.rect for page in pdf]
    for rect in rects:
        _page_pixels(rect, DEFAULT_EXPORT_DPI)
    return rects


def _inspect_asset_pages(raw_bytes: bytes, filename: str) -> list[PaperAssetRef]:
    """验证源文件并一次性读取全部页的资产信息。"""
    _validate_filename(filename)
    if not 0 < len(raw_bytes) <= MAX_ASSET_BYTES:
        raise ValueError("纸张资产为空或超过大小上限")
    digest = sha256(raw_bytes).hexdigest()
    if raw_bytes.startswith(b"%PDF-"):
        try:
            with _PDF_LOCK, pymupdf.open(stream=raw_bytes, filetype="pdf") as pdf:
                rects = _pdf_page_rects(pdf)
        except (RuntimeError, ValueError) as exc:
            raise ValueError(f"纸张 PDF 无法读取：{exc}") from exc
        return [
            PaperAssetRef(sha256=digest, filename=filename, source_kind="pdf", ext=".pdf",
                          page_count=len(rects), page_index=index,
                          width_pt=rect.width, height_pt=rect.height)
            for index, rect in enumerate(rects, 1)
        ]

    if _is_heif_bytes(raw_bytes):
        raise ValueError("暂不支持苹果 HEIC/HEIF 原图，请先另存为 JPG 或 PNG 后上传")
    try:
        with Image.open(BytesIO(raw_bytes)) as image:
            ext = _IMAGE_EXT.get((image.format or "").upper())
            if ext is None:
                raise ValueError("纸张图片仅支持 PNG、JPG、WebP 和 BMP")
            width, height = image.size
            if not (16 <= width <= 20000 and 16 <= height <= 20000 and width * height <= 40_000_000):
                raise ValueError("纸张图片尺寸超出 16~20000 像素或 4000 万像素面积限制")
            dpi = _safe_dpi_pair(image.info.get("dpi"), _safe_exif_orientation(image))
            with _safe_exif_transpose(image) as transposed:
                transposed.load()
                pixel_width, pixel_height = transposed.size
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("纸张图片无法解码或尺寸过大（支持 JPG/PNG/WebP/BMP/TIFF/AVIF，苹果 HEIC 请先转为 JPG/PNG）") from exc
    width_pt, height_pt = _infer_image_page_pt(pixel_width, pixel_height, dpi)
    return [PaperAssetRef(sha256=digest, filename=filename, source_kind="image", ext=ext,
                          width_pt=width_pt, height_pt=height_pt,
                          pixel_width=pixel_width, pixel_height=pixel_height)]


def inspect_asset_bytes(raw_bytes: bytes, filename: str, *, pdf_page: int = 1) -> PaperAssetRef:
    """校验原始文件并返回指定源页的资产引用，页码从 1 开始。"""
    pages = _inspect_asset_pages(raw_bytes, filename)
    if type(pdf_page) is not int or not 1 <= pdf_page <= len(pages):
        raise ValueError("纸张资产页码超出源文件页数")
    return pages[pdf_page - 1]


def _check_local_path(path: Path) -> Path:
    """拒绝纸张库内部的符号链接和目录联接。"""
    if _is_link_or_junction(path):
        raise ValueError("纸张存储路径不能是符号链接或目录联接")
    return path


def get_papers_dir(data_dir: DataDir = None) -> Path:
    """返回纸张库目录，并确保库目录和资产目录均可安全使用。"""
    directory = _check_local_path(get_user_data_dir(data_dir) / "papers")
    directory.mkdir(exist_ok=True)
    _check_local_path(directory / "assets").mkdir(exist_ok=True)
    return directory


@contextmanager
def _lock_papers(directory: Path):
    """用固定锁文件串行处理跨进程的索引和资产操作。"""
    with _check_local_path(directory / ".papers.lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read_index(directory: Path) -> dict[str, PaperProfile]:
    """读取并校验索引，尚未保存过的库视为空库。"""
    try:
        raw = _check_local_path(directory / "index.json").read_bytes()
    except FileNotFoundError:
        return {}
    index = _PaperIndex.model_validate_json(raw)
    rows = {profile.paper_id: profile for profile in index.papers}
    if len(rows) != len(index.papers):
        raise ValueError("纸张索引存在重复编号")
    return rows


def _asset_name(asset: RawSourceRef | _PackageAsset) -> str:
    """使用已校验的文件摘要和真实扩展名寻址。"""
    return asset.sha256 + asset.ext


def _profile_assets(profile: PaperProfile) -> list[PaperAssetRef]:
    """返回配置保存的全部槽位底图，包括备用槽位。"""
    return [asset for asset in (profile.first_asset, profile.continuation_asset, *profile.pool_assets) if asset is not None]


def _active_paper_assets(profile: PaperProfile) -> list[PaperAssetRef]:
    """按配置顺序返回参与当前排页的全部槽位。"""
    if profile.page_mode == "pool":
        return profile.pool_assets
    if profile.page_mode == "first_and_continuation":
        return [profile.first_asset, profile.continuation_asset]
    return [profile.first_asset]


def _slot_raw_source(asset: PaperAssetRef) -> RawSourceRef | None:
    """返回槽位保存的未裁切原图引用。"""
    return asset.geometry.raw_source if asset.geometry is not None else None


def _local_referenced_assets(profile: PaperProfile) -> list[RawSourceRef]:
    """返回本地索引需要保留的底图及拉直前原图。"""
    assets = _profile_assets(profile)
    return [*assets, *(raw for asset in assets if (raw := _slot_raw_source(asset)) is not None)]


def _read_asset(directory: Path, name: str) -> bytes:
    """读取有界的本地资产字节并验证摘要。"""
    if not _ASSET_NAME_RE.fullmatch(name):
        raise ValueError("纸张资产路径非法")
    assets = _check_local_path(directory / "assets")
    with _check_local_path(assets / name).open("rb") as handle:
        raw = handle.read(MAX_ASSET_BYTES + 1)
    if not 0 < len(raw) <= MAX_ASSET_BYTES or sha256(raw).hexdigest() != name[:64]:
        raise ValueError("纸张资产大小或 SHA-256 校验失败")
    return raw


def _commit_papers(directory: Path, rows: dict[str, PaperProfile], files: dict[str, bytes]) -> None:
    """在持锁时先写入资产，再原子替换索引，失败时撤回新增文件。"""
    if len(rows) > MAX_PAPER_COUNT:
        raise ValueError(f"纸张库最多保存 {MAX_PAPER_COUNT} 种纸张")
    payload = {
        "schema": "inkdraft/paper-index",
        "schema_version": "1.0",
        "papers": [profile.model_dump(mode="json") for profile in rows.values()],
    }
    _check_no_secrets(payload)
    pretty = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    index_bytes = pretty
    if len(pretty) > MAX_PROJECT_BYTES:
        compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        index_bytes = (compact + "\n").encode("utf-8")
    index = _check_local_path(directory / "index.json")
    assets = _check_local_path(directory / "assets")
    added = []
    try:
        for name, raw in files.items():
            try:
                _read_asset(directory, name)
            except FileNotFoundError:
                path = assets / name
                _atomic_write_bytes(path, raw)
                added.append(path)
        _atomic_write_bytes(index, index_bytes)
    except BaseException:
        for path in added:
            path.unlink(missing_ok=True)
        raise


def _gc_unused_assets(directory: Path, rows: dict[str, PaperProfile]) -> None:
    """在索引提交后删除所有不再被引用的普通资产文件。"""
    in_use = {_asset_name(asset) for profile in rows.values() for asset in _local_referenced_assets(profile)}
    for path in _check_local_path(directory / "assets").iterdir():
        if (path.name not in in_use and _ASSET_NAME_RE.fullmatch(path.name)
                and not _is_link_or_junction(path) and path.is_file()):
            path.unlink(missing_ok=True)


def _require_paper(rows: dict[str, PaperProfile], paper_id: str) -> PaperProfile:
    """按编号取出纸张配置，缺失时报告找不到该纸张。"""
    try:
        return rows[paper_id]
    except KeyError as exc:
        raise FileNotFoundError(f"找不到纸张：{paper_id}") from exc


def list_papers(data_dir: DataDir = None) -> list[PaperProfile]:
    """按更新时间倒序列出纸张。"""
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
    return sorted(reversed(rows.values()), key=lambda row: row.updated_at, reverse=True)


def get_paper(paper_id: str, data_dir: DataDir = None) -> PaperProfile:
    """获取指定的纸张配置。"""
    validate_paper_id(paper_id)
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        return _require_paper(_read_index(directory), paper_id)


def get_paper_snapshot(
    paper_id: str, cached_assets: dict[str, bytes], data_dir: DataDir = None,
) -> tuple[PaperProfile, dict[str, bytes]]:
    """在同一次加锁中读取配置和渲染所需的去重底图。"""
    validate_paper_id(paper_id)
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        profile = _require_paper(_read_index(directory), paper_id)
        names = dict.fromkeys(_asset_name(asset) for asset in _active_paper_assets(profile))
        assets = {name: cached_assets[name] if name in cached_assets else _read_asset(directory, name) for name in names}
    return profile, assets


def _normalize_uploaded_image(raw_bytes: bytes, filename: str) -> bytes:
    """对上传的纸张原图做安全规范化：常规合规图保持原字节，高像素图与 TIFF/AVIF/GIF 自动转存。"""
    if raw_bytes.startswith(b"%PDF-"):
        return raw_bytes
    if _is_heif_bytes(raw_bytes):
        raise ValueError("暂不支持苹果 HEIC/HEIF 原图，请先另存为 JPG 或 PNG 后上传")
    with _IMAGE_OPEN_LOCK:
        prev_max = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = _HARD_BOMB_PIXELS
        try:
            try:
                with Image.open(BytesIO(raw_bytes)) as image:
                    fmt = (image.format or "").upper()
                    if fmt not in _IMAGE_EXT and fmt not in _CONVERTIBLE_IMAGE_FORMATS:
                        raise ValueError("纸张图片仅支持 PNG、JPG、WebP、BMP、TIFF、AVIF 和 GIF（苹果 HEIC 请先转为 JPG/PNG）")
                    width, height = image.size
                    if min(width, height) < 16 or max(width, height) > _HARD_BOMB_DIM or width * height > _HARD_BOMB_PIXELS:
                        raise ValueError("纸张图片尺寸超出 16~25000 像素或 2.2 亿像素上限")
                    if fmt in _IMAGE_EXT and width <= 20000 and height <= 20000 and width * height <= 40_000_000:
                        return raw_bytes
                    orientation = _safe_exif_orientation(image)
                    dpi = _safe_dpi_pair(image.info.get("dpi"), orientation)
                    # 超大图先按 DCT/低倍缩小至 4096 边界内，避免先做全幅 EXIF 转正与 RGBA 缓冲耗尽内存。
                    if fmt == "JPEG" and max(width, height) > _NORMALIZE_MAX_EDGE:
                        image.draft("RGB", (_NORMALIZE_MAX_EDGE, _NORMALIZE_MAX_EDGE))
                    if max(image.size) > _NORMALIZE_MAX_EDGE and (
                        image.width * image.height > 40_000_000 or max(image.size) > 20000
                    ):
                        image.thumbnail((_NORMALIZE_MAX_EDGE, _NORMALIZE_MAX_EDGE), Image.Resampling.BILINEAR)
                    with _safe_exif_transpose(image) as transposed:
                        transposed.load()
                        has_alpha = "A" in transposed.getbands() or "transparency" in transposed.info
                        converted = transposed.convert("RGBA" if has_alpha else "RGB")
            except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
                raise ValueError("纸张图片无法解码或尺寸过大（支持 JPG/PNG/WebP/BMP/TIFF/AVIF，苹果 HEIC 请先转为 JPG/PNG）") from exc
        finally:
            Image.MAX_IMAGE_PIXELS = prev_max

    with converted:
        cur_w, cur_h = converted.size
        scale = 1.0
        if max(cur_w, cur_h) > _NORMALIZE_MAX_EDGE and (
            cur_w * cur_h > 40_000_000 or max(cur_w, cur_h) > 20000
        ):
            scale = _NORMALIZE_MAX_EDGE / max(cur_w, cur_h)
        target_w, target_h = int(round(cur_w * scale)), int(round(cur_h * scale))
        if min(target_w, target_h) < 16 or max(target_w, target_h) > 20000 or target_w * target_h > 40_000_000:
            raise ValueError("纸张图片缩放后比例仍超出 16~20000 像素或 4000 万像素限制")
        if scale < 1.0:
            out_img = converted.resize((target_w, target_h), Image.Resampling.LANCZOS)
            if dpi is not None:
                scaled_dpi = (dpi[0] * scale, dpi[1] * scale)
                dpi = scaled_dpi if all(50 <= d <= 1200 for d in scaled_dpi) else None
        else:
            out_img = converted

        buf = BytesIO()
        save_kwargs = {"dpi": dpi} if dpi is not None else {}
        if has_alpha:
            out_img.save(buf, format="PNG", **save_kwargs)
        else:
            out_img.save(buf, format="JPEG", quality=95, subsampling=0, **save_kwargs)
        return buf.getvalue()


def _inspect_file(file: AssetFile, raw_files: dict[str, bytes]) -> list[PaperAssetRef]:
    """校验并按需规范化单个上传文件，再登记待保存的字节。"""
    filename, raw = file
    _validate_filename(filename)
    if not 0 < len(raw) <= MAX_ASSET_BYTES:
        raise ValueError("纸张资产为空或超过大小上限")
    normalized = _normalize_uploaded_image(raw, filename)
    pages = _inspect_asset_pages(normalized, filename)
    raw_files[_asset_name(pages[0])] = normalized
    return pages


def create_paper(
    *,
    name: str,
    files: list[AssetFile],
    page_mode: Literal["auto", "uniform", "first_and_continuation", "pool"] = "auto",
    pool_order: PoolOrder = "sequential",
    size_mode: SizeMode = "match_source",
    geometry_mode: GeometryMode = "flat",
    add_paper_texture: bool | None = None,
    match_lighting_field: bool = True,
    recommended_layout: dict | PaperRecommendedLayout | None = None,
    paper_id: str | None = None,
    data_dir: DataDir = None,
) -> PaperProfile:
    """创建指定几何模式的纸张，并按文件数和 PDF 页数选择槽位。"""
    paper_id = validate_paper_id(paper_id if paper_id is not None else f"paper-{uuid4().hex}")
    if not 1 <= len(files) <= MAX_POOL_ASSETS:
        raise ValueError(f"创建纸张须提供 1~{MAX_POOL_ASSETS} 个文件")
    raw_files: dict[str, bytes] = {}
    sources = [_inspect_file(file, raw_files) for file in files]
    pages = sources[0] if len(sources) == 1 else [source[0] for source in sources]
    if page_mode == "auto":
        if len(files) >= 3:
            page_mode = "pool"
        else:
            page_mode = "uniform" if len(pages) == 1 else "first_and_continuation"
    if (page_mode == "uniform" and len(files) != 1
            or page_mode == "first_and_continuation" and (len(files) > 2 or len(pages) < 2)):
        raise ValueError("上传的文件或页数与纸张模式不匹配")
    now = _now_iso()
    profile = PaperProfile(
        paper_id=paper_id, name=name, created_at=now, updated_at=now, page_mode=page_mode,
        pool_order=pool_order, size_mode=size_mode, geometry_mode=geometry_mode,
        add_paper_texture=all(page.source_kind == "pdf" for page in pages) if add_paper_texture is None else add_paper_texture,
        match_lighting_field=match_lighting_field,
        first_asset=pages[0] if page_mode != "pool" else None,
        continuation_asset=pages[1] if page_mode == "first_and_continuation" else None,
        pool_assets=pages[:MAX_POOL_ASSETS] if page_mode == "pool" else [],
        recommended_layout=PaperRecommendedLayout() if recommended_layout is None else recommended_layout,
    )
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        if paper_id in rows:
            raise ValueError(f"纸张编号已存在：{paper_id}")
        rows[paper_id] = profile
        _commit_papers(directory, rows, raw_files)
    return profile


def update_paper(
    paper_id: str,
    *,
    name: str | None = None,
    page_mode: PageMode | None = None,
    pool_order: PoolOrder | None = None,
    size_mode: SizeMode | None = None,
    geometry_mode: GeometryMode | None = None,
    slot_geometries: list[dict] | None = None,
    add_paper_texture: bool | None = None,
    match_lighting_field: bool | None = None,
    recommended_layout: dict | PaperRecommendedLayout | None = None,
    first_file: AssetFile | None = None,
    continuation_file: AssetFile | None = None,
    pool_files: list[AssetFile] | None = None,
    data_dir: DataDir = None,
) -> PaperProfile:
    """局部更新纸张底图与标定，并检查裁切模式的原图引用。"""
    validate_paper_id(paper_id)
    if pool_files is not None and len(pool_files) > MAX_POOL_ASSETS:
        raise ValueError(f"轮换池最多支持 {MAX_POOL_ASSETS} 张纸张底图")
    raw_files: dict[str, bytes] = {}
    first_pages = _inspect_file(first_file, raw_files) if first_file is not None else []
    continuation = _inspect_file(continuation_file, raw_files)[0] if continuation_file is not None else None
    pool = [_inspect_file(file, raw_files)[0] for file in pool_files] if pool_files is not None else None

    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        current = _require_paper(rows, paper_id)
        mode = current.page_mode if page_mode is None else page_mode
        first = first_pages[0] if first_pages else current.first_asset
        continuation = continuation or current.continuation_asset
        pool = current.pool_assets if pool is None else pool

        if mode == "pool" and current.page_mode != "pool":
            if pool_files is None and not pool:
                pool = [asset for asset in (first, continuation) if asset is not None]
            first = first if first_file is not None else None
            continuation = continuation if continuation_file is not None else None
        elif mode != "pool":
            if first is None and pool:
                first = pool[0]
            if mode == "first_and_continuation" and continuation is None and first is not None:
                if current.page_mode == "pool" and len(pool) > 1:
                    continuation = pool[1]
                elif len(first_pages) > 1:
                    continuation = first_pages[1]
                elif first.page_index == 1 and first.page_count > 1:
                    raw = _read_asset(directory, _asset_name(first))
                    continuation = inspect_asset_bytes(raw, first.filename, pdf_page=2)
                else:
                    continuation = first
            if mode != current.page_mode:
                if mode == "uniform" and continuation_file is None:
                    continuation = None
                if pool_files is None:
                    pool = []

        layout = current.recommended_layout
        if isinstance(recommended_layout, dict):
            layout = PaperRecommendedLayout.model_validate(layout.model_dump() | recommended_layout)
        elif recommended_layout is not None:
            layout = recommended_layout
        changes = dict(name=name, pool_order=pool_order, size_mode=size_mode,
                       geometry_mode=geometry_mode, add_paper_texture=add_paper_texture,
                       match_lighting_field=match_lighting_field)
        profile = PaperProfile.model_validate(current.model_dump() | {
            key: value for key, value in changes.items() if value is not None
        } | dict(page_mode=mode, first_asset=first, continuation_asset=continuation, pool_assets=pool,
                 recommended_layout=layout, updated_at=_now_iso()))
        if geometry_mode in _CROPPED_GEOMETRY_MODES and current.geometry_mode != geometry_mode:
            if any(_slot_raw_source(asset) is None for asset in _active_paper_assets(profile)):
                raise ValueError("请先通过拉直接口完成底图裁切后再启用该模式")
        if (profile.geometry_mode in _CROPPED_GEOMETRY_MODES
                and any(file is not None for file in (first_file, continuation_file, pool_files))
                and not any(map(_slot_raw_source, _profile_assets(profile)))):
            profile = profile.model_copy(update={"geometry_mode": "flat"})
        # 先选定新底图，再把标定应用到更新后的槽位。
        for values in slot_geometries or ():
            patch = _SlotGeometryPatch.model_validate(values)
            asset = resolve_slot_asset(profile, patch.slot, patch.index)
            raw_source = _slot_raw_source(asset)
            if patch.clear:
                # 清空可编辑标定时保留本地原图，仍可撤销拉直。
                geometry = AssetGeometry(raw_source=raw_source) if raw_source is not None else None
            else:
                geometry_changes = patch.model_dump(exclude_unset=True, exclude={"slot", "index", "clear"})
                if geometry_changes.get("flatten_lighting") is None:
                    geometry_changes.pop("flatten_lighting", None)
                previous = asset.geometry.model_dump() if asset.geometry is not None else {}
                geometry = AssetGeometry.model_validate(previous | geometry_changes)
            profile = _replace_slot_asset(profile, patch.slot, patch.index, asset.model_copy(update={"geometry": geometry}))
        del rows[paper_id]
        rows[paper_id] = profile
        _commit_papers(directory, rows, raw_files)
        _gc_unused_assets(directory, rows)
    return profile


def delete_paper(paper_id: str, data_dir: DataDir = None) -> bool:
    """删除纸张并回收无引用的资产，纸张不存在时返回假。"""
    validate_paper_id(paper_id)
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        if rows.pop(paper_id, None) is None:
            return False
        _commit_papers(directory, rows, {})
        _gc_unused_assets(directory, rows)
    return True


@contextmanager
def use_paper_snapshot_assets(assets: dict[str, bytes] | None):
    """在当前渲染调用中使用快照保存的底图字节。"""
    token = _render_assets.set(assets)
    try:
        yield
    finally:
        _render_assets.reset(token)


def load_paper_asset_bytes(asset: PaperAssetRef, data_dir: DataDir = None) -> bytes:
    """从当前渲染快照或纸张库读取已校验的原文件字节。"""
    name = _asset_name(asset)
    assets = _render_assets.get()
    if assets is not None:
        return assets[name]
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        return _read_asset(directory, name)


def resolve_slot_asset(profile: PaperProfile, slot: SlotName = "first", slot_index: int = 0) -> PaperAssetRef:
    """取出指定槽位的激活底图，缺失或越界时报告标定位置。"""
    if slot == "pool":
        if type(slot_index) is not int or not 0 <= slot_index < len(profile.pool_assets):
            raise ValueError("纸张轮换池槽位索引超出范围")
        return profile.pool_assets[slot_index]
    if slot not in ("first", "continuation"):
        raise ValueError(f"未知纸张槽位：{slot}")
    asset = getattr(profile, f"{slot}_asset")
    if asset is None:
        raise ValueError("纸张缺少首页底图" if slot == "first" else "纸张缺少续页底图")
    return asset


def _replace_slot_asset(profile: PaperProfile, slot: SlotName, index: int, asset: PaperAssetRef) -> PaperProfile:
    """替换已定位的槽位，保留其他底图和排页设置。"""
    if slot == "pool":
        pool = profile.pool_assets.copy()
        pool[index] = asset
        return profile.model_copy(update={"pool_assets": pool})
    return profile.model_copy(update={f"{slot}_asset": asset})


def _decode_source_image(raw: bytes, asset: RawSourceRef, *, detect: bool = False) -> Image.Image:
    """按检测或拉直的分辨率解码底图，并将透明区域垫为暖白色。"""
    if asset.source_kind == "pdf":
        # 按渲染器的源图预算限制 PDF 栅格化，向下取整给像素边界留空间。
        from .paper_realism import _MAX_PAPER_SOURCE_PIXELS

        with _PDF_LOCK, pymupdf.open(stream=raw, filetype="pdf") as pdf:
            page = pdf[asset.page_index - 1]
            width, height = page.rect.width, page.rect.height
            scale = 1200 / width if detect else 200 / 72
            if math.ceil(width * scale) * math.ceil(height * scale) > _MAX_PAPER_SOURCE_PIXELS:
                limit = math.sqrt(_MAX_PAPER_SOURCE_PIXELS / (width * height))
                scale = min(math.floor(width * limit) / width, math.floor(height * limit) / height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if detect and image.width > 1200:
            image.thumbnail((1200, image.height), Image.Resampling.LANCZOS)
        return image

    with Image.open(BytesIO(raw)) as source, _safe_exif_transpose(source) as oriented:
        if "A" in oriented.getbands() or "transparency" in oriented.info:
            matte = Image.new("RGBA", oriented.size, (252, 251, 248, 255))
            return Image.alpha_composite(matte, oriented.convert("RGBA")).convert("RGB")
        return oriented.convert("RGB")


def detect_paper_slot_quad(
    paper_id: str, slot: SlotName = "first", slot_index: int = 0, *,
    source: Literal["active", "raw"] = "raw", data_dir: DataDir = None,
) -> paper_geometry.QuadPoints:
    """检测槽位底图的归一化四角，默认优先使用拉直前原图。"""
    validate_paper_id(paper_id)
    if source not in ("active", "raw"):
        raise ValueError("纸张检测来源须为 active 或 raw")
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        profile = _require_paper(_read_index(directory), paper_id)
        asset = resolve_slot_asset(profile, slot, slot_index)
        original = (_slot_raw_source(asset) if source == "raw" else None) or asset
        raw = _read_asset(directory, _asset_name(original))
    with _decode_source_image(raw, original, detect=True) as image:
        return paper_geometry.detect_paper_quad(image)


def rectify_paper_slot(
    paper_id: str, quad, *, slot: SlotName = "first", slot_index: int = 0,
    flatten_lighting: bool = False, data_dir: DataDir = None,
    mode: Literal["rectified", "electronic_scan"] = "rectified", bleach_strength: float = 0.65,
    straighten_lines: bool = True, redraw_lines: bool = False, auto_apply_layout: bool = True,
) -> PaperProfile:
    """从未裁切来源生成槽位母版，并返回更新后的纸张配置。"""
    profile, _ = rectify_paper_slot_with_report(
        paper_id, quad, slot=slot, slot_index=slot_index, flatten_lighting=flatten_lighting, data_dir=data_dir,
        mode=mode, bleach_strength=bleach_strength, straighten_lines=straighten_lines,
        redraw_lines=redraw_lines, auto_apply_layout=auto_apply_layout,
    )
    return profile


def _encode_electronic_scan(image: Image.Image) -> tuple[str, bytes]:
    """优先保留无损扫描图，超出单个资产上限时改存高质量 JPEG。"""
    image.info.clear()
    with BytesIO() as output:
        dpi = (_SCAN_DPI, _SCAN_DPI)
        image.save(output, format="PNG", dpi=dpi)
        if output.tell() <= MAX_ASSET_BYTES:
            return _SCAN_FILENAMES[".png"], output.getvalue()
        output.seek(0)
        output.truncate()
        image.save(output, format="JPEG", quality=95, subsampling=0, dpi=dpi)
        return _SCAN_FILENAMES[".jpg"], output.getvalue()


def rectify_paper_slot_with_report(
    paper_id: str, quad, *, slot: SlotName = "first", slot_index: int = 0,
    flatten_lighting: bool = False, data_dir: DataDir = None,
    mode: Literal["rectified", "electronic_scan"] = "rectified", bleach_strength: float = 0.65,
    straighten_lines: bool = True, redraw_lines: bool = False, auto_apply_layout: bool = True,
) -> tuple[PaperProfile, dict[str, Any] | None]:
    """从未裁切原图生成拉直或扫描母版，保存配置并返回扫描报告。"""
    validate_paper_id(paper_id)
    if mode not in _CROPPED_GEOMETRY_MODES:
        raise ValueError("底图裁切须选择实拍拉直或电子扫描版")
    is_scan = mode == "electronic_scan"
    validated_quad = paper_geometry.validate_quad(quad)
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        profile = _require_paper(rows, paper_id)
        asset = resolve_slot_asset(profile, slot, slot_index)
        original = _slot_raw_source(asset) or asset
        raw = _read_asset(directory, _asset_name(original))
        geometry = AssetGeometry(
            quad=list(validated_quad), flatten_lighting=False if is_scan else flatten_lighting,
            raw_source=RawSourceRef.model_validate(original.model_dump(exclude={"geometry"})),
            **(dict(bleach_strength=bleach_strength, straighten_lines=straighten_lines, redraw_lines=redraw_lines)
               if is_scan else {}),
        )
        scan_report = None
        layout = profile.recommended_layout
        scan_result = None
        scan_image_size = None
        with _decode_source_image(raw, original) as image, paper_geometry.rectify_paper_image(
            image, validated_quad, flatten_lighting=geometry.flatten_lighting,
        ) as rectified:
            if is_scan:
                scan_result = paper_scan.build_electronic_scan(
                    rectified, bleach_strength=geometry.bleach_strength, straighten_lines=geometry.straighten_lines,
                    redraw_lines=geometry.redraw_lines,
                )
                with scan_result.image as scan_image:
                    scan_image_size = scan_image.size
                    filename, encoded = _encode_electronic_scan(scan_image)
            else:
                # 分享母版只保留裁切后的像素和输出 DPI，去掉源图元数据。
                rectified.info.clear()
                with BytesIO() as output:
                    if original.ext in (".png", ".pdf") and rectified.width * rectified.height <= 6_000_000:
                        filename = "rectified-paper.png"
                        rectified.save(output, format="PNG", dpi=(200, 200))
                    else:
                        filename = "rectified-paper.jpg"
                        rectified.save(output, format="JPEG", quality=95, subsampling=0, dpi=(200, 200))
                    encoded = output.getvalue()
        rectified_asset = inspect_asset_bytes(encoded, filename)
        rectified_asset.geometry = geometry
        if is_scan and scan_result is not None and scan_image_size is not None:
            metric = (scan_result.post_detection
                      if scan_result.post_detection is not None and scan_result.post_detection.lines_detected
                      else scan_result.detection)
            page_w, page_h = (
                _clamp_page_size(rectified_asset.width_pt, rectified_asset.height_pt)
                if profile.size_mode == "match_source" else (A4_WIDTH_PT, A4_HEIGHT_PT)
            )
            computed = paper_scan.compute_detected_layout(
                metric, scan_image_size, page_width_pt=page_w, page_height_pt=page_h,
                size_mode=profile.size_mode,
            )
            applied_layout = computed if auto_apply_layout else {}
            if applied_layout:
                layout = PaperRecommendedLayout.model_validate(layout.model_dump() | applied_layout)
            scan_report = {
                "lines_detected": bool(scan_result.detection.lines_detected),
                "line_count": int(scan_result.detection.line_count),
                "max_bow_px": float(metric.max_bow_px),
                "spacing_std_px": float(metric.spacing_std_px),
                "straightened": bool(scan_result.straightened),
                "redrawn": bool(scan_result.redrawn),
                "auto_applied_layout": bool(applied_layout),
                "recommended_layout": applied_layout,
                "reason": scan_result.detection.reason,
            }
        rectified_asset.geometry = geometry
        profile = _replace_slot_asset(profile, slot, slot_index, rectified_asset)
        profile = profile.model_copy(update={"geometry_mode": mode, "recommended_layout": layout, "updated_at": _now_iso()})
        del rows[paper_id]
        rows[paper_id] = profile
        _commit_papers(directory, rows, {_asset_name(rectified_asset): encoded})
        _gc_unused_assets(directory, rows)
    return profile, scan_report


def restore_paper_slot_raw(
    paper_id: str, *, slot: SlotName = "first", slot_index: int = 0, data_dir: DataDir = None,
) -> PaperProfile:
    """恢复槽位原图，并在最后一次恢复时退出裁切模式。"""
    validate_paper_id(paper_id)
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        profile = _require_paper(rows, paper_id)
        asset = resolve_slot_asset(profile, slot, slot_index)
        original = _slot_raw_source(asset)
        if original is None:
            raise ValueError("该槽位没有可恢复的未裁切原图")
        _read_asset(directory, _asset_name(original))
        quad = asset.geometry.quad
        geometry = AssetGeometry(quad=quad) if quad is not None else None
        restored = PaperAssetRef(**original.model_dump(), geometry=geometry)
        profile = _replace_slot_asset(profile, slot, slot_index, restored)
        if profile.geometry_mode in _CROPPED_GEOMETRY_MODES and not any(map(_slot_raw_source, _profile_assets(profile))):
            profile = profile.model_copy(update={"geometry_mode": "flat"})
        profile = profile.model_copy(update={"updated_at": _now_iso()})
        del rows[paper_id]
        rows[paper_id] = profile
        _commit_papers(directory, rows, {})
        _gc_unused_assets(directory, rows)
    return profile


def _validate_page_number(page_number: int) -> None:
    """确认目标页码是从 1 开始的整数。"""
    if type(page_number) is not int or page_number < 1:
        raise ValueError("目标纸张页码须为正整数")


def resolve_paper_page_asset(profile: PaperProfile, page_number: int, *, seed: int = 20261202) -> PaperAssetRef:
    """按排页方式选择底图，随机轮换时保证相邻页选择不同槽位。"""
    _validate_page_number(page_number)
    if profile.page_mode == "uniform" or (profile.page_mode == "first_and_continuation" and page_number == 1):
        return profile.first_asset
    if profile.page_mode == "first_and_continuation":
        return profile.continuation_asset
    count = len(profile.pool_assets)
    if profile.pool_order == "sequential" or count == 1:
        return profile.pool_assets[(page_number - 1) % count]
    rng = random.Random(sha256(f"{seed}:{profile.paper_id}".encode("ascii")).digest())
    chosen = rng.randrange(count)
    for _ in range(1, page_number):
        index = rng.randrange(count - 1)
        chosen = index + (index >= chosen)
    return profile.pool_assets[chosen]


def resolve_paper_page_size_pt(
    profile: PaperProfile, page_number: int = 1, *, seed: int = 20261202,
) -> tuple[float, float]:
    """返回目标页的物理尺寸，匹配源文件时将尺寸放缩到支持范围。"""
    _validate_page_number(page_number)
    if profile.size_mode != "match_source":
        return A4_WIDTH_PT, A4_HEIGHT_PT
    asset = resolve_paper_page_asset(profile, page_number, seed=seed)
    return _clamp_page_size(asset.width_pt, asset.height_pt)


def compute_paper_fingerprint(profile: PaperProfile) -> str:
    """为渲染设置、激活底图与标定生成指纹，排除本地原图引用。"""
    values = profile.model_dump(mode="json", exclude={"paper_id", "name", "created_at", "updated_at",
                                                       "first_asset", "continuation_asset", "pool_assets"})
    values["geometry_mode"] = profile.geometry_mode
    if profile.page_mode == "pool":
        assets = profile.pool_assets
        if profile.pool_order == "random_no_repeat" and len(assets) > 1:
            values["paper_id"] = profile.paper_id
    else:
        assets = [profile.first_asset]
        if profile.page_mode == "first_and_continuation":
            assets.append(profile.continuation_asset)
    values["assets"] = [asset.model_dump(mode="json", exclude={"filename": True, "geometry": {"raw_source"}})
                        for asset in assets]
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return sha256(encoded).hexdigest()[:16]


def _paper_download_stem(profile: PaperProfile) -> str:
    """清洗下载名，并避开 Windows 保留设备名。"""
    stem = re.sub(r"[^\w.-]+", "-", profile.name)[:80].strip("._-") or profile.paper_id
    if (_RESERVED_WIN_NAMES.match(stem) or _SUPERSCRIPT_DEVICE_RE.match(stem)
            or (hasattr(ntpath, "isreserved") and ntpath.isreserved(stem))):
        stem = f"paper-{stem}"
    return stem


def _render_blank_paper_page(
    profile: PaperProfile, asset: PaperAssetRef, dpi: int, page_index: int, data_dir: DataDir,
) -> tuple[float, float, bytes]:
    """使用单槽位视图渲染空白页，按像素预算下调实际分辨率。"""
    from .paper_realism import _MAX_REALISM_PIXELS, generate_custom_paper_background

    page_profile = profile.model_copy(update={
        "page_mode": "uniform", "first_asset": asset, "continuation_asset": None, "pool_assets": [],
    })
    width, height = resolve_paper_page_size_pt(page_profile)
    width_px, height_px = round(width * dpi / 72), round(height * dpi / 72)
    if width_px * height_px > _MAX_REALISM_PIXELS:
        dpi = int(72 * math.sqrt(_MAX_REALISM_PIXELS / (width * height)))
        width_px, height_px = round(width * dpi / 72), round(height * dpi / 72)
        if width_px * height_px > _MAX_REALISM_PIXELS:
            dpi -= 1
            width_px, height_px = round(width * dpi / 72), round(height * dpi / 72)
    rgb = generate_custom_paper_background(
        width_px, height_px, page_profile, dpi=dpi, seed=20261202, page_index=page_index, data_dir=data_dir,
    )
    with Image.fromarray(rgb.astype("uint8")) as image, BytesIO() as output:
        image.save(output, format="PNG", dpi=(dpi, dpi))
        return width, height, output.getvalue()


def export_blank_paper(
    paper_id: str, *, fmt: Literal["pdf", "png"] = "pdf", slot: SlotName = "first", slot_index: int = 0,
    dpi: int = 300, data_dir: DataDir = None,
) -> tuple[str, bytes]:
    """导出指定槽位的空白 PNG 或包含所有激活槽位的打印 PDF。"""
    validate_paper_id(paper_id)
    if fmt not in ("pdf", "png"):
        raise ValueError("空白纸张导出格式须为 pdf 或 png")
    if type(dpi) is not int or not 150 <= dpi <= 300:
        raise ValueError("空白纸张导出分辨率须为 150 到 300 之间的整数")
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        profile = _require_paper(_read_index(directory), paper_id)
        filename = f"{_paper_download_stem(profile)}-blank.{fmt}"
        if fmt == "png":
            asset = resolve_slot_asset(profile, slot, slot_index)
            name = _asset_name(asset)
            page_index = slot_index + 1 if slot == "pool" else (2 if slot == "continuation" else 1)
            with use_paper_snapshot_assets({name: _read_asset(directory, name)}):
                _, _, png = _render_blank_paper_page(profile, asset, dpi, page_index, data_dir)
            return filename, png

        with _PDF_LOCK:
            pdf = pymupdf.open()
        try:
            image_xrefs = set()
            image_bytes = 0
            for page_index, asset in enumerate(_active_paper_assets(profile), 1):
                name = _asset_name(asset)
                with use_paper_snapshot_assets({name: _read_asset(directory, name)}):
                    width, height, png = _render_blank_paper_page(profile, asset, dpi, page_index, data_dir)
                with _PDF_LOCK:
                    page = pdf.new_page(width=width, height=height)
                    xref = page.insert_image(page.rect, stream=png, keep_proportion=False)
                    if xref not in image_xrefs:
                        # 逐页压缩图像流，避免在最终保存前累积未压缩的整页 RGB。
                        if pdf.xref_get_key(xref, "Filter")[0] == "null":
                            pdf.update_stream(xref, pdf.xref_stream_raw(xref), compress=True)
                        image_xrefs.add(xref)
                        image_bytes += int(pdf.xref_get_key(xref, "Length")[1])
                        if image_bytes > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                            raise ValueError("空白纸张 PDF 大小超出上限")
            with _PDF_LOCK:
                data = pdf.tobytes(garbage=3, deflate=True)
        finally:
            with _PDF_LOCK:
                pdf.close()
    if len(data) > MAX_PACKAGE_UNCOMPRESSED_BYTES:
        raise ValueError("空白纸张 PDF 大小超出上限")
    return filename, data


def export_paper_package(paper_id: str, data_dir: DataDir = None) -> tuple[str, bytes]:
    """导出脱敏配置和激活底图，返回安全下载名及 ZIP 字节。"""
    validate_paper_id(paper_id)
    directory = get_papers_dir(data_dir)
    stream = BytesIO()
    with _lock_papers(directory), zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        profile = _require_paper(_read_index(directory), paper_id)
        all_assets = _profile_assets(profile)
        raw_names = {_asset_name(raw) for asset in all_assets if (raw := _slot_raw_source(asset)) is not None}
        local_crop = profile.geometry_mode in _CROPPED_GEOMETRY_MODES and bool(raw_names)
        # 多页 PDF 或重复底图可能与原图共用字节，遇到这种引用时阻止导出。
        if raw_names.intersection(_asset_name(asset) for asset in all_assets):
            raise ValueError("有激活槽位仍使用未裁切原图文件，请先拉直或替换该槽位的底图")
        if local_crop and any(_slot_raw_source(asset) is None for asset in _active_paper_assets(profile)):
            raise ValueError("实拍拉直与电子扫描版分享前请先完成所有槽位的拉直或扫描切边，避免打包未裁切原图")

        def sanitize(asset: PaperAssetRef | None) -> PaperAssetRef | None:
            """保留场景标定，彻底移除本地原图引用与拉直母版的裁切坐标。"""
            if local_crop and asset is not None and _slot_raw_source(asset) is None:
                # 未处理的备用槽位无需分享，激活槽位已在上方校验。
                return None
            if asset is None or asset.geometry is None:
                return asset
            if profile.geometry_mode in _CROPPED_GEOMETRY_MODES or asset.geometry.raw_source is not None:
                geometry = None
            else:
                geometry = asset.geometry.model_copy(update={"raw_source": None})
            return asset.model_copy(update={"geometry": geometry})

        sanitized_profile = profile.model_copy(update={
            "first_asset": sanitize(profile.first_asset),
            "continuation_asset": sanitize(profile.continuation_asset),
            "pool_assets": [clean for asset in profile.pool_assets if (clean := sanitize(asset)) is not None],
        })
        assets = {_asset_name(asset): asset for asset in _profile_assets(sanitized_profile)}
        manifest = {
            "schema": "inkdraft/paper-package",
            "schema_version": "1.0",
            "exported_at": _now_iso(),
            "profile": sanitized_profile.model_dump(mode="json", exclude_none=True),
            "assets": [{"sha256": asset.sha256, "ext": asset.ext} for asset in assets.values()],
        }
        _check_no_secrets(manifest)
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(assets) + 1 > MAX_PACKAGE_ENTRIES:
            raise ValueError("纸张分享包条目数超出上限")
        total = len(manifest_bytes)
        archive.writestr("manifest.json", manifest_bytes)
        for name in assets:
            raw = _read_asset(directory, name)
            total += len(raw)
            if total > MAX_PACKAGE_UNCOMPRESSED_BYTES:
                raise ValueError("纸张分享包解压大小超出上限")
            archive.writestr(f"assets/{name}", raw)
    if stream.tell() > MAX_PACKAGE_UNCOMPRESSED_BYTES:
        raise ValueError("纸张分享包压缩大小超出上限")
    return f"{_paper_download_stem(profile)}.inkpaper.zip", stream.getvalue()


def _package_entries(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """校验 ZIP 目录中的条目名、链接类型和声明的总解压大小。"""
    infos = archive.infolist()
    if len(infos) > MAX_PACKAGE_ENTRIES:
        raise ValueError("纸张分享包条目数超出上限")
    entries = {}
    for info in infos:
        # 原始名称可保留被 ZIP 库截断的空字符和 Windows 上的反斜杠。
        name = info.orig_filename
        if (not name or name != info.filename or name.startswith("/") or "\\" in name or ":" in name
                or ".." in name.split("/") or stat.S_ISLNK(info.external_attr >> 16)):
            raise ValueError("纸张分享包含有非法条目路径或符号链接")
        if name in entries:
            raise ValueError("纸张分享包含有重复条目")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("纸张分享包仅支持 Store 和 Deflate 压缩方式")
        entries[name] = info
    if sum(info.file_size for info in infos) > MAX_PACKAGE_UNCOMPRESSED_BYTES:
        raise ValueError("纸张分享包声明的解压大小超出上限")
    return entries


def _read_package_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """分块读取条目，并验证真实解压大小与声明一致。"""
    if info.file_size > limit:
        raise ValueError("纸张分享包条目解压大小超出上限")
    # ZIP 读取器会按声明长度截断结果。让读取器在预算外保留一块探测空间。
    bounded = copy(info)
    bounded.file_size = limit + _ZIP_CHUNK_BYTES + 1
    result = BytesIO()
    with archive.open(bounded) as handle:
        while chunk := handle.read(min(_ZIP_CHUNK_BYTES, limit + 1 - result.tell())):
            result.write(chunk)
            if result.tell() > limit:
                raise ValueError("纸张分享包条目实际解压大小超出上限")
    if result.tell() != info.file_size:
        raise ValueError("纸张分享包条目解压大小与声明不符")
    return result.getvalue()


def _read_package(zip_bytes: bytes) -> tuple[PaperProfile, dict[str, bytes]]:
    """验证分享包清单和全部引用资产，确认可导入后返回数据。"""
    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        entries = _package_entries(archive)
        if "manifest.json" not in entries:
            raise ValueError("纸张分享包缺少 manifest.json")
        remaining = MAX_PACKAGE_UNCOMPRESSED_BYTES
        raw_manifest = _read_package_entry(archive, entries["manifest.json"], remaining)
        remaining -= len(raw_manifest)
        try:
            manifest = _PackageManifest.model_validate_json(raw_manifest)
        except ValidationError as exc:
            if any(error["type"] == "json_invalid" for error in exc.errors()):
                raise ValueError("纸张分享包的 manifest.json 不是有效的 UTF-8 JSON") from exc
            # 即使额外字段违反清单结构，也保留敏感字段检查的错误提示。
            _check_no_secrets(json.loads(raw_manifest))
            raise
        _check_no_secrets(json.loads(raw_manifest))
        refs: dict[str, list[PaperAssetRef]] = {}
        for asset in _profile_assets(manifest.profile):
            refs.setdefault(_asset_name(asset), []).append(asset)
        declared = {_asset_name(asset) for asset in manifest.assets}
        if (len(declared) != len(manifest.assets) or declared != refs.keys()
                or entries.keys() != {"manifest.json", *(f"assets/{name}" for name in refs)}):
            raise ValueError("纸张分享包的资产清单、引用与实际文件不一致")
        files = {}
        for name, assets in refs.items():
            raw = _read_package_entry(archive, entries[f"assets/{name}"], min(remaining, MAX_ASSET_BYTES))
            remaining -= len(raw)
            if sha256(raw).hexdigest() != assets[0].sha256:
                raise ValueError("纸张分享包资产 SHA-256 校验失败")
            pages = _inspect_asset_pages(raw, assets[0].filename)
            for asset in assets:
                if (asset.page_index > len(pages) or pages[asset.page_index - 1].model_copy(
                        update={"filename": asset.filename, "geometry": asset.geometry}) != asset):
                    raise ValueError("纸张分享包资产的格式、页码或尺寸与清单不一致")
            files[name] = raw
    return manifest.profile, files


def import_paper_package(zip_bytes: bytes, data_dir: DataDir = None) -> PaperProfile:
    """导入经完整校验的分享包，编号冲突时保留原纸张并另存一份。"""
    if not 0 < len(zip_bytes) <= MAX_PACKAGE_UNCOMPRESSED_BYTES:
        raise ValueError("纸张分享包为空或压缩大小超出上限")
    try:
        profile, files = _read_package(zip_bytes)
    except (zipfile.BadZipFile, UnicodeError, RuntimeError, OSError, EOFError, RecursionError, zlib.error) as exc:
        raise ValueError("纸张分享包内容无法读取") from exc
    directory = get_papers_dir(data_dir)
    with _lock_papers(directory):
        rows = _read_index(directory)
        if profile.paper_id in rows:
            base_id = _IMPORT_SUFFIX_RE.sub("", profile.paper_id)
            for index in range(1, MAX_PAPER_COUNT + 33):
                suffix = f"-import-{index}"
                prefix = base_id[:64 - len(suffix)].rstrip(".")
                if not prefix or not prefix[0].isalnum() or _RESERVED_WIN_NAMES.match(prefix + suffix):
                    prefix = f"paper-{uuid4().hex[:12]}"
                paper_id = validate_paper_id(prefix + suffix)
                if paper_id not in rows:
                    break
            else:
                paper_id = validate_paper_id(f"paper-{uuid4().hex[:16]}")
                if paper_id in rows:
                    raise ValueError("无法分配唯一的纸张编号")
            profile = profile.model_copy(update={"paper_id": paper_id})
        rows[profile.paper_id] = profile
        _commit_papers(directory, rows, files)
    return profile
