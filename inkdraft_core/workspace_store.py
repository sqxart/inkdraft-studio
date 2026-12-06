"""在独立的内存工作区保存原稿与渲染结果。"""

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PureWindowsPath
from threading import RLock
from time import perf_counter
from uuid import uuid4

import pymupdf

from .rhythm_renderer import _PDF_LOCK, fillable_page_rects

MAX_PDF_BYTES = 30 * 1024 * 1024


@dataclass(frozen=True)
class StoredDocument:
    doc_id: str
    filename: str
    pdf_bytes: bytes
    source_sha256: str
    page_count: int
    pages: list[dict]
    source_kind: str = "pdf"
    image_bytes: bytes | None = None
    original_image_bytes: bytes | None = None


@dataclass(frozen=True)
class StoredRender:
    render_id: str
    doc_id: str
    cache_key: str
    pdf_bytes: bytes
    audit: dict
    preflight: dict
    page_count: int
    render_ms: float


class WorkspaceStore:
    """按最近访问顺序淘汰文档与渲染，同一个缓存键只构建一次。"""

    def __init__(self, max_docs: int = 16, max_renders: int = 12):
        if max_docs < 1 or max_renders < 1:
            raise ValueError("缓存容量须为正整数")
        self.max_docs = max_docs
        self.max_renders = max_renders
        self._lock = RLock()
        self._documents: OrderedDict[str, StoredDocument] = OrderedDict()
        self._renders: OrderedDict[str, StoredRender] = OrderedDict()
        self._render_keys: dict[str, str] = {}
        self._building: dict[str, Future[StoredRender]] = {}

    def add_pdf(self, filename: str, pdf_bytes: bytes) -> StoredDocument:
        """核验 PDF 并读取真实页框。文件名只用于显示。"""
        if not pdf_bytes or len(pdf_bytes) > MAX_PDF_BYTES:
            raise ValueError("PDF 须非空且不超过 30 MB")
        if not pdf_bytes.startswith(b"%PDF-"):
            raise ValueError("文件缺少有效的 PDF 文件头")
        name = PureWindowsPath(filename).name
        name = "".join(c if c.isprintable() and c not in '<>:"/\\|?*' else "_" for c in name)
        name = name[:200].strip(" .") or "document.pdf"
        try:
            with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
                pages = [dict(page=i, width_pt=rect.width, height_pt=rect.height)
                         for i, rect in enumerate(fillable_page_rects(pdf), 1)]
        except RuntimeError as exc:
            raise ValueError("无法读取 PDF，文件可能已损坏") from exc

        doc = StoredDocument(uuid4().hex, name, pdf_bytes, sha256(pdf_bytes).hexdigest(), len(pages), pages)
        with self._lock:
            self._documents[doc.doc_id] = doc
            if len(self._documents) > self.max_docs:
                self._documents.popitem(last=False)
        return doc

    def add_image(self, filename: str, image_bytes: bytes, *, dpi_hint: float = 150.0) -> StoredDocument:
        """核验 JPG/PNG 题目原图并封装为等比例单页 PDF，同时保留原始图像字节供探框使用。"""
        if not image_bytes or len(image_bytes) > MAX_PDF_BYTES:
            raise ValueError("原图须非空且不超过 30 MB")
        from .overlay import _check_image_header, encode_image_bytes, load_image_rgb

        try:
            _check_image_header(image_bytes)
            rgb = load_image_rgb(image_bytes)
        except Exception as exc:
            raise ValueError(f"无法读取原图文件（支持 JPG/PNG）：{exc}") from exc

        h_px, w_px = rgb.shape[:2]
        if w_px < 16 or h_px < 16 or w_px * h_px > 40_000_000:
            raise ValueError("原图尺寸须在 16x16 到 4000 万像素之间")

        png_bytes = encode_image_bytes(rgb, ".png")
        w_pt = round(w_px * 72.0 / float(dpi_hint), 2)
        h_pt = round(h_px * 72.0 / float(dpi_hint), 2)
        with _PDF_LOCK, pymupdf.open() as pdf:
            page = pdf.new_page(width=w_pt, height=h_pt)
            page.insert_image(page.rect, stream=png_bytes)
            # 禁用随机 PDF 标识，使相同原图重新打开时仍能匹配模板摘要。
            pdf_bytes = pdf.tobytes(deflate=True, no_new_id=True)

        name = PureWindowsPath(filename).name
        name = "".join(c if c.isprintable() and c not in '<>:"/\\|?*' else "_" for c in name)
        name = name[:200].strip(" .") or "sheet.png"

        doc = StoredDocument(
            uuid4().hex,
            name,
            pdf_bytes,
            sha256(pdf_bytes).hexdigest(),
            1,
            [{"page": 1, "width_pt": float(w_pt), "height_pt": float(h_pt)}],
            source_kind="image",
            image_bytes=png_bytes,
            original_image_bytes=image_bytes,
        )
        with self._lock:
            self._documents[doc.doc_id] = doc
            if len(self._documents) > self.max_docs:
                self._documents.popitem(last=False)
        return doc

    def get_doc(self, doc_id: str) -> StoredDocument:
        with self._lock:
            doc = self._documents[doc_id]
            self._documents.move_to_end(doc_id)
            return doc

    def get_or_put_render(self, cache_key: str,
                          builder_fn: Callable[[], tuple[str, bytes, dict, dict, int]]) -> StoredRender:
        """复用缓存结果或原子写入新结果，构建失败时保留现有缓存。"""
        with self._lock:
            render_id = self._render_keys.get(cache_key)
            if render_id is not None:
                return self.get_render(render_id)
            pending = self._building.get(cache_key)
            build = pending is None
            if build:
                pending = self._building[cache_key] = Future()

        if not build:
            return pending.result()
        try:
            started = perf_counter()
            doc_id, pdf_bytes, audit, preflight, page_count = builder_fn()
            render_ms = (perf_counter() - started) * 1000
            if not pdf_bytes or len(pdf_bytes) > MAX_PDF_BYTES:
                raise ValueError("渲染 PDF 须非空且不超过 30 MB")
            result = StoredRender(uuid4().hex, doc_id, cache_key, pdf_bytes, audit, preflight, page_count, render_ms)
        except BaseException as exc:
            with self._lock:
                del self._building[cache_key]
                pending.set_exception(exc)
            raise
        with self._lock:
            self._renders[result.render_id] = result
            self._render_keys[cache_key] = result.render_id
            if len(self._renders) > self.max_renders:
                _, evicted = self._renders.popitem(last=False)
                del self._render_keys[evicted.cache_key]
            del self._building[cache_key]
            pending.set_result(result)
            return result

    def get_render(self, render_id: str) -> StoredRender:
        with self._lock:
            result = self._renders[render_id]
            self._renders.move_to_end(render_id)
            return result
