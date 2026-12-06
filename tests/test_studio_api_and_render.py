"""通过本地 API 验收原稿、字体、渲染和导出的完整流程。"""

import asyncio
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import numpy as np
import pymupdf
import pytest
import reportlab
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from handwritten_lab.math_nodes import normalize_math
from inkdraft_core import __version__, paper_realism
from studio_app import launcher
from studio_app.backend import font_registry, freeform_renderer, rhythm_renderer, workspace_store
from studio_app.backend.app import create_app
from studio_app.backend.sample_pack import build_sample_pack
from studio_app.backend.workspace_store import WorkspaceStore


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_BINARY = {"Content-Type": "application/octet-stream"}


if sys.platform == "win32":
    @pytest.fixture
    def tmp_path():
        """让测试目录继承临时目录的权限，兼容 Windows 的受限进程。"""
        path = Path(tempfile.gettempdir()).resolve() / f"inkdraft-api-{uuid4().hex}"
        path.mkdir(mode=0o755)
        try:
            yield path
        finally:
            shutil.rmtree(path)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "fonts", tmp_path / "missing-dist")) as api:
        yield api


@pytest.fixture
def sample(client):
    response = client.post("/api/sample/load")
    assert response.status_code == 200, response.text
    return response.json()


def _upload_json(filename, data):
    return dict(filename=filename, content_base64=base64.b64encode(data).decode("ascii"))


def _assert_no_path(response, directory):
    for path in (str(directory), directory.as_posix()):
        assert json.dumps(path, ensure_ascii=False)[1:-1] not in response.text


def _assert_zip(response, page_count):
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/zip"
    assert response.headers["Content-Disposition"].endswith('.zip"')
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [f"page_{n:02d}.png" for n in range(1, page_count + 1)]
        assert all(archive.read(file).startswith(_PNG_MAGIC) for file in archive.namelist())


def test_health_headers_and_loopback_cors(client):
    response = client.get("/api/health")
    assert response.json() == dict(status="ok", app="InkDraft Studio", version=__version__,
                                   installed_fonts_count=0, has_frontend_dist=False)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    allowed = ("http://127.0.0.1:5173", "http://localhost:5173", "http://localhost:8775", "http://127.0.0.1:8809")
    forbidden = ("http://localhost:5175", "http://localhost:8810", "http://localhost", "http://localhost:05173",
                 "https://example.org", "http://localhost.example.org:5173")
    for origin in (*allowed, *forbidden):
        preflight = client.options("/api/fonts/upload", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-filename",
        })
        assert preflight.headers["Cache-Control"] == "no-store"
        if origin in allowed:
            assert preflight.status_code == 200
            assert preflight.headers["Access-Control-Allow-Origin"] == origin
        else:
            assert preflight.status_code == 400
            assert "Access-Control-Allow-Origin" not in preflight.headers


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ""},
    {"Origin": "http://localhost:8775/"}, {"Origin": "http://localhost:65536"},
    {"Origin": "http://localhost:5175"}, {"Origin": "http://127.0.0.1:8810"}, {"Origin": "http://localhost"},
    {"Origin": "http://[::1]"}, {"Host": "example.org"}, {"Host": "localhost.example:80"},
    {"Host": "localhost:65536"}, [("host", "testserver"), ("host", "example.org")],
    [("origin", "http://localhost:5173"), ("origin", "http://localhost:8775")],
])
def test_local_write_guard_rejects_foreign_or_ambiguous_headers(client, headers):
    response = client.post("/api/sample/load", headers=headers)
    assert response.status_code == 403 and response.json()["detail"]
    assert response.headers["Cache-Control"] == "no-store"
    assert client.delete("/api/fonts/example.ttf", headers=headers).status_code == 403


@pytest.mark.parametrize("host,origin", [
    ("127.0.0.1", None), ("localhost:8775", "http://localhost:8775"),
    ("[::1]:80", "http://127.0.0.1:8809"), ("testserver:1234", "http://localhost:5173"),
])
def test_local_write_guard_accepts_loopback(client, host, origin):
    headers = {"Host": host}
    if origin:
        headers["Origin"] = origin
    assert client.post("/api/latex/validate", headers=headers, json={"raw_text": "a"}).json()["valid"]


def test_runtime_port_is_allowed_by_guard_and_cors(tmp_path):
    app = create_app(tmp_path / "fonts", tmp_path / "missing-dist", tmp_path / "data", allowed_ports=(23456,))
    with TestClient(app) as runtime:
        headers = {"Origin": "http://localhost:23456"}
        preflight = runtime.options("/api/latex/validate", headers=headers | {"Access-Control-Request-Method": "POST"})
        assert preflight.status_code == 200
        response = runtime.post("/api/latex/validate", headers=headers, json={"raw_text": "a"})
        assert response.json()["valid"]
        assert response.headers["Access-Control-Allow-Origin"] == headers["Origin"]


def test_frozen_disables_api_docs_and_schema(tmp_path, monkeypatch):
    frontend = tmp_path / "dist"
    frontend.mkdir()
    (frontend / "index.html").write_text("<html>Studio</html>", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    app = create_app(tmp_path / "fonts", frontend, tmp_path / "data")
    with TestClient(app) as frozen:
        assert frozen.get("/").text == "<html>Studio</html>"
        assert frozen.get("/api/health").status_code == 200
        for url in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
            assert frozen.get(url).status_code == 404


def test_json_limit_checks_stream_and_binary_upload_exception(client):
    limit = 2 * 1024 * 1024
    body = b'{"raw_text":"a"}'.ljust(limit)
    headers = {"Content-Type": "application/json"}
    url = "/api/latex/validate"
    assert client.post(url, content=body, headers=headers).json()["valid"]
    for path, media in ((url, headers), ("/api/sample/load", _BINARY), ("/api/fonts/upload", headers)):
        response = client.post(path, content=body + b" ", headers=media)
        assert response.status_code == 413 and response.json()["detail"]

    async def chunked():
        async def chunks():
            yield body[:limit // 2]
            yield body[limit // 2:]
            yield b" "
            pytest.fail("超限后仍在读取下一块请求体")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                     base_url="http://localhost") as api:
            return await api.post(url, headers=headers, content=chunks())

    response = asyncio.run(chunked())
    assert response.status_code == 413 and "2 MiB" in response.json()["detail"]
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 100), "Original")
        [xref] = page.get_contents()
        doc.update_stream(xref, doc.xref_stream(xref) + b"\n%" + b"a" * limit + b"\n", compress=False)
        pdf = doc.tobytes()
    assert len(pdf) > limit
    uploaded = client.post("/api/documents/upload?filename=padded.pdf", content=pdf, headers=_BINARY)
    assert uploaded.status_code == 200 and uploaded.json()["page_count"] == 1


def test_request_workload_limits(client):
    rows = [dict(id=f"r{i}", page=1, rect=[0, 0, 10, 10]) for i in range(201)]
    base = dict(page_count=1, regions=[])
    for key in ("regions", "protected_regions"):
        assert client.post("/api/template/validate", json={"template": {**base, key: rows[:200]}}).json()["valid"]
        payload = dict(template={**base, key: rows})
        assert client.post("/api/template/validate", json=payload).status_code == 422
        for route in ("/api/preflight", "/api/render"):
            assert client.post(route, json=dict(payload, doc_id="missing", contents={}, body_font_id="a.ttf")).status_code == 422
    assert client.post("/api/latex/validate", json={"raw_text": "a" * 50_001}).status_code == 422
    assert client.post("/api/fonts/doctor", json={"probe_text": "a" * 5_001}).status_code == 422
    assert client.post("/api/fonts/doctor", json={"probe_text": "a" * 5_000}).status_code == 200
    contents = {r["id"]: "a" * 50_000 for r in rows[:4]}
    native = dict(template={**base, "regions": rows[:5]}, contents=contents)
    assert client.post("/api/template/export", json=native).status_code == 200
    for oversized in ({"r0": "a" * 50_001}, {**contents, "r4": "a"}):
        assert client.post("/api/template/export", json={**native, "contents": oversized}).status_code == 422
        payload = dict(native, contents=oversized, doc_id="missing", body_font_id="a.ttf")
        for route in ("/api/preflight", "/api/render", "/api/export/pdf"):
            assert client.post(route, json=payload).status_code == 422


def test_mounted_api_uses_same_request_limits(client):
    parent = FastAPI()
    parent.mount("/studio", client.app)
    with TestClient(parent) as mounted:
        url = "/studio/api/latex/validate"
        assert mounted.post(url, json={"raw_text": "a"}).json()["valid"]
        denied = mounted.post(url, headers={"Origin": "https://evil.example"}, json={"raw_text": "a"})
        assert denied.status_code == 403 and denied.headers["Cache-Control"] == "no-store"
        assert mounted.post(url, content=b" " * (2 * 1024 * 1024 + 1)).status_code == 413


def test_sample_metadata_and_png(client, sample):
    doc_id = sample["doc_id"]
    metadata = client.get(f"/api/documents/{doc_id}").json()
    assert metadata == {key: sample[key] for key in ("doc_id", "filename", "page_count", "pages", "source_sha256")}
    assert metadata["filename"] == "sample_pendulum_lab_report.pdf"
    assert metadata["page_count"] == 2
    page = metadata["pages"][0]
    assert page["page"] == 1
    assert (page["width_pt"], page["height_pt"]) == pytest.approx((595.276, 841.89), abs=0.01)
    preview_url = f"/api/documents/{doc_id}/pages/1.png"
    preview = client.get(preview_url, params={"dpi": 72})
    assert preview.headers["Content-Type"] == "image/png"
    assert preview.content.startswith(_PNG_MAGIC)
    assert client.get(preview_url, params={"dpi": 301}).status_code == 422
    assert client.get(f"/api/documents/{doc_id}/pages/0.png").status_code == 400
    assert client.get("/api/documents/unknown").status_code == 404


def test_document_upload_both_channels_and_invalid_pdf(client):
    pdf = build_sample_pack()["pdf_bytes"]
    endpoint = "/api/documents/upload"
    raw = client.post(endpoint, params={"filename": r"..\draft.pdf"}, headers=_BINARY, content=pdf)
    header = client.post(endpoint, headers={**_BINARY, "X-Filename": "header.pdf"}, content=pdf)
    encoded = client.post(endpoint, json=_upload_json("实验.pdf", pdf))
    for response, filename in ((raw, "draft.pdf"), (header, "header.pdf"), (encoded, "实验.pdf")):
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["filename"] == filename
        assert data["default_template"] == dict(source_sha256=sha256(pdf).hexdigest(), page_count=2,
                                                regions=[], protected_regions=[])
    assert raw.json()["doc_id"] != encoded.json()["doc_id"]
    for content in (b"", b"not a pdf", b"%PDF-1.7\ninvalid"):
        bad = client.post(endpoint, params={"filename": "bad.pdf"}, headers=_BINARY, content=content)
        assert bad.status_code == 400 and bad.json()["detail"]
    assert client.post(endpoint, headers=_BINARY, content=pdf).status_code == 400
    assert client.post(endpoint, json={"filename": "bad.pdf", "content_base64": "***"}).status_code == 400
    with pymupdf.open() as long_pdf:
        for _ in range(201):
            long_pdf.new_page()
        oversized = client.post(endpoint, params={"filename": "long.pdf"}, headers=_BINARY, content=long_pdf.tobytes())
    assert oversized.status_code == 400 and "200" in oversized.json()["detail"]


@pytest.mark.parametrize("password,permission,message", [
    ("", pymupdf.PDF_PERM_PRINT, "修改权限"),
    ("", pymupdf.PDF_PERM_MODIFY, "加密"),
    ("reader", pymupdf.PDF_PERM_MODIFY, "加密"),
])
def test_encrypted_pdf_cannot_enter_filling(client, password, permission, message):
    with pymupdf.open() as doc:
        doc.new_page()
        pdf = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw=password,
                          permissions=permission)
    if not password:
        with pymupdf.open(stream=pdf) as doc:
            assert not doc.is_encrypted and doc.metadata["encryption"]
            assert bool(doc.permissions & pymupdf.PDF_PERM_MODIFY) == (permission == pymupdf.PDF_PERM_MODIFY)
    uploaded = client.post("/api/documents/upload?filename=protected.pdf", content=pdf, headers=_BINARY)
    assert uploaded.status_code == 400 and message in uploaded.json()["detail"]
    for operation in (rhythm_renderer.preflight_document, rhythm_renderer.render_document_pdf):
        with pytest.raises(ValueError, match=message):
            operation(pdf, dict(page_count=1, regions=[]), {}, None, {})


@pytest.mark.parametrize("catalog,method,permission,contents,blocked", [
    (True, "DocMDP", 1, "<300102>", True),
    (True, None, None, "<300102>", True),  # 仅由 Catalog 指明认证签名。
    (False, "DocMDP", 2, "<300102>", True),
    (False, "DocMDP", 3, "<300102>", True),
    (False, "FieldMDP", 2, "<300102>", False),
    (False, "DocMDP", 1, "<>", False),
    (False, "DocMDP", 1, "<000000>", False),
    (False, "DocMDP", 2.6, "<300102>", False),
    (False, None, None, None, False),  # 空白签名栏没有 /V。
])
def test_pdf_certification_controls_upload_and_render(client, latin_request, catalog, method, permission,
                                                       contents, blocked):
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=240)
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
        widget.field_name = "Approval"
        widget.rect = pymupdf.Rect(10, 10, 100, 40)
        field = page.add_widget(widget).xref
        if contents is not None:
            references = ""
            if method:
                params = doc.get_new_xref()
                doc.update_object(params, f"<< /P {permission} >>")
                ref = doc.get_new_xref()
                doc.update_object(ref, f"<< /Type /SigRef /TransformMethod /{method} /TransformParams {params} 0 R >>")
                references = f"/Reference [{ref} 0 R]"
            sig = doc.get_new_xref()
            doc.update_object(sig, f"<< /Type /Sig /Filter /Adobe.PPKLite /Contents {contents} {references} >>")
            doc.xref_set_key(field, "V", f"{sig} 0 R")
            if catalog:
                doc.xref_set_key(doc.pdf_catalog(), "Perms", f"<< /DocMDP {sig} 0 R >>")
        pdf = doc.tobytes()
    uploaded = client.post("/api/documents/upload?filename=form.pdf", content=pdf, headers=_BINARY)
    template = dict(page_count=1, regions=[dict(id="r", page=1, rect=[40, 120, 220, 205])])
    if blocked:
        assert uploaded.status_code == 400 and "认证签名" in uploaded.json()["detail"]
        for operation in (rhythm_renderer.preflight_document, rhythm_renderer.render_document_pdf):
            with pytest.raises(ValueError, match="认证签名"):
                operation(pdf, template, {"r": "a"}, None, {})
    else:
        assert uploaded.is_success, uploaded.text
        payload = dict(latin_request, doc_id=uploaded.json()["doc_id"], template=template)
        output = client.post("/api/export/pdf", json=payload)
        assert output.is_success and output.content.startswith(b"%PDF-")
        with pymupdf.open(stream=output.content) as rendered:
            assert next(rendered[0].widgets()).field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE


@pytest.mark.parametrize("width,height,message", [(5001, 20, "宽高"), (9, 100, "宽高"), (1900, 1900, "像素")])
def test_upload_and_direct_render_reject_oversized_pages(client, width, height, message):
    with pymupdf.open() as doc:
        doc.new_page(width=width, height=height)
        pdf = doc.tobytes()
    response = client.post("/api/documents/upload?filename=paper.pdf", content=pdf, headers=_BINARY)
    assert response.status_code == 400 and message in response.json()["detail"]
    with pytest.raises(ValueError, match=message):
        rhythm_renderer.render_document_pdf(pdf, dict(page_count=1, regions=[]), {}, None, {})


def test_png_budgets_checked_before_first_raster(monkeypatch):
    with pymupdf.open() as doc:
        for _ in range(5):
            doc.new_page(width=1800, height=1800)
        pdf = doc.tobytes()
    monkeypatch.setattr(pymupdf.Page, "get_pixmap", lambda *a, **kw: pytest.fail("超预算时不应分配像素图"))
    for dpi in (300, 10**400):
        with pytest.raises(ValueError, match="单页.*像素"):
            rhythm_renderer.render_pdf_page_png(pdf, 1, dpi)
    with pytest.raises(ValueError, match="总像素预算"):
        rhythm_renderer.export_pdf_pages_png_zip(pdf, 200)


def test_template_validation_and_native_export(client, sample):
    payload = dict(doc_id=sample["doc_id"], template=sample["template"])
    endpoint = "/api/template/validate"
    good = client.post(endpoint, json=payload).json()
    assert good == dict(valid=True, errors=[], normalized_template=sample["template"])
    conflict = deepcopy(payload)
    conflict["template"]["regions"][0]["rect"] = sample["template"]["protected_regions"][0]["rect"]
    bad = client.post(endpoint, json=conflict).json()
    assert not bad["valid"] and bad["normalized_template"] is None
    assert bad["errors"][0]["status"] == "INTERSECTS_PROTECTED"
    assert client.post("/api/template/export", json=conflict).status_code == 422
    for changes, message in (({"page_count": 3}, "页数"), ({"source_sha256": "0" * 64}, "摘要")):
        wrong = client.post(endpoint, json={**payload, "template": {**payload["template"], **changes}}).json()
        assert any(message in error["message"] for error in wrong["errors"])
    wrong_digest = client.post(endpoint, json={"template": {**payload["template"], "source_sha256": []}}).json()
    assert not wrong_digest["valid"] and "SHA-256" in wrong_digest["errors"][0]["message"]
    outside = deepcopy(payload)
    outside["template"]["regions"][0]["rect"][2] = 1000
    assert not client.post(endpoint, json=outside).json()["valid"]

    native_contents = dict(r_purpose="测量单摆周期。", r_formula=r"\frac{a}{b}", r_procedure="记录结果。")
    native = client.post("/api/template/export", json={**payload, "contents": native_contents}).json()
    assert native["handwritten_lab_compatible"] and native["warnings"] == []
    assert native["template"] == sample["template"]
    assert native["content"] == {"blocks": {
        "r_purpose": {"text": "测量单摆周期。"}, "r_formula": {"math": {"op": "frac", "args": ["a", "b"]}},
        "r_procedure": {"text": "记录结果。"},
    }}
    assert normalize_math(native["content"]["blocks"]["r_formula"]["math"]) == ("frac", "a", "b")
    mixed = client.post("/api/template/export", json={**payload, "contents": sample["contents"]}).json()
    assert not mixed["handwritten_lab_compatible"]
    assert {warning["region_id"] for warning in mixed["warnings"]} == {"r_purpose", "r_procedure"}
    block = mixed["content"]["blocks"]["r_purpose"]
    assert block["text"] == block["raw_text"] == sample["contents"]["r_purpose"]
    assert any(segment["kind"] == "display_math" for segment in block["segments"])
    broken = client.post("/api/template/export", json={**payload, "contents": {"r_purpose": "开头\n$不闭合"}})
    assert broken.status_code == 422 and broken.json()["errors"][0]["line"] == 2


def test_latex_validation(client):
    complex_math = r"\frac{\sqrt{x}}{2}+\sum_{i=1}^{n} a_i+\begin{pmatrix}1&2\\3&4\end{pmatrix}"
    good = client.post("/api/latex/validate", json={"raw_text": complex_math, "region_kind": "math"}).json()
    assert good["valid"] and good["errors"] == []
    normalize_math(good["ast"])
    tree = json.dumps(good["ast"])
    assert all(f'"{node}"' in tree for node in ("frac", "sqrt", "sum", "matrix"))
    bad = client.post("/api/latex/validate", json={"raw_text": "一行\n公式 $x^2^3$"}).json()
    assert not bad["valid"] and bad["has_math"]
    [error] = bad["errors"]
    assert (error["line"], error["column"], error["snippet"]) == (2, 8, "公式 $x^2^3$")
    assert "重复上标" in error["message"]


@pytest.fixture
def latin_request(client, sample):
    font = (Path(reportlab.__file__).parent / "fonts" / "Vera.ttf").read_bytes()
    filename = "Vera.ttf"
    assert client.post("/api/fonts/upload", headers={**_BINARY, "X-Filename": filename}, content=font).is_success
    template = dict(page_count=2, regions=[dict(id="r", page=1, rect=[40, 120, 220, 205], size_pt=11)])
    return dict(doc_id=sample["doc_id"], template=template, contents={"r": "a\r\nb"}, body_font_id=filename)


def test_template_realism_dpi_controls_preview_cache_and_export(client, latin_request, monkeypatch):
    apply_realism = paper_realism.apply_template_realism_pdf
    calls = []

    def record(pdf, *, dpi, **settings):
        calls.append(dpi)
        return apply_realism(pdf, dpi=dpi, **settings)

    monkeypatch.setattr(paper_realism, "apply_template_realism_pdf", record)
    payload = dict(latin_request, realism={"paper": "white-paper", "imaging": "none"}, allow_draft=False)
    render_ids = {}
    for fields, dpi in (({"dpi": 150}, 150), ({"dpi": 300}, 300), ({}, 200)):
        response = client.post("/api/render", json={**payload, **fields})
        assert response.is_success, response.text
        render_ids[dpi] = response.json()["render_id"]
    assert len(set(render_ids.values())) == 3
    assert client.post("/api/render", json={**payload, "dpi": 200}).json()["render_id"] == render_ids[200]

    widths = []
    for dpi in (150, 300):
        pdf = client.post("/api/export/pdf", json={**payload, "dpi": dpi})
        assert pdf.is_success, pdf.text
        with pymupdf.open(stream=pdf.content, filetype="pdf") as doc:
            page = doc[0]
            width = page.get_images()[0][2]
            assert width == (page.rect * (dpi / 72)).irect.width
            widths.append(width)
    assert widths[1] > widths[0]

    legacy = client.post("/api/export/png-zip?dpi=150", json=payload)
    current = client.post("/api/export/png-zip", json={**payload, "dpi": 150})
    _assert_zip(current, 2)
    assert legacy.content == current.content
    assert calls == [150, 300, 200]
    for dpi in (71, 301):
        assert client.post("/api/render", json={**payload, "dpi": dpi}).status_code == 422


def test_hash_consistency_across_validation_preflight_and_export(client, sample, latin_request):
    template = latin_request["template"]
    sha = sample["source_sha256"]
    for fields in ({}, {"source_sha256": None}, {"source_sha256": sha.upper()}):
        payload = dict(latin_request, template={**template, **fields})
        checked = client.post("/api/template/validate", json=payload).json()
        assert checked["normalized_template"]["source_sha256"] == sha
        assert client.post("/api/preflight", json=payload).json()["ok"]
        assert client.post("/api/export/pdf", json=payload).content.startswith(b"%PDF-")
    standalone = client.post("/api/template/validate", json={"template": dict(template, source_sha256=sha.upper())})
    assert standalone.json()["normalized_template"]["source_sha256"] == sha
    for bad in ([], False, "", "g" * 64, "0" * 64):
        payload = dict(latin_request, template=dict(template, source_sha256=bad))
        checked = client.post("/api/template/validate", json=payload).json()
        report = client.post("/api/preflight", json=payload).json()
        denied = client.post("/api/export/pdf", json=payload)
        assert not checked["valid"] and checked["errors"] == report["template_errors"]
        assert not report["ok"] and denied.status_code == 422 and denied.json()["preflight"] == report


def test_blank_math_and_default_leading_round_trip(client, latin_request):
    template = latin_request["template"]
    template["regions"].append(dict(id="m", page=2, rect=[40, 120, 220, 205], kind="math"))
    for blank in ("", " \t\r\n"):
        payload = dict(latin_request, contents={**latin_request["contents"], "m": blank})
        report = client.post("/api/preflight", json=payload).json()
        assert report["ok"] and [r["line_count"] for r in report["regions"]] == [2, 0]
        assert report["regions"][1]["ink_bounds_pt"] is None
        native = client.post("/api/template/export", json=payload).json()
        assert native["content"]["blocks"]["m"] == {"math": ""}
        assert native["template"]["regions"][0]["leading_pt"] == rhythm_renderer.default_leading_pt(11)
        restored = dict(payload, template=native["template"])
        assert client.post("/api/preflight", json=restored).json() == report
        pdf = client.post("/api/export/pdf", json=payload)
        assert pdf.is_success and pdf.content == client.post("/api/export/pdf", json=restored).content
    for empty in ("$$", "$$$$"):
        payload = dict(latin_request, contents={**latin_request["contents"], "m": empty})
        denied = client.post("/api/export/pdf", json=payload)
        assert denied.status_code == 422 and denied.json()["preflight"]["regions"][1]["status"] == "LATEX_ERROR"


@pytest.mark.parametrize("coord", [10**400, -(10**400), float("inf"), float("-inf"), float("nan"), -1])
def test_bad_coordinates_have_json_safe_preflight(client, latin_request, coord):
    latin_request["template"]["regions"][0]["rect"][0] = coord
    response = client.post("/api/preflight", content=json.dumps(latin_request), headers={"Content-Type": "application/json"})
    assert response.status_code == 200
    report = response.json()
    assert not report["ok"] and report["regions"][0]["status"] == "INVALID_REGION"
    assert report["regions"][0]["rect"] is None
    json.dumps(report, allow_nan=False)


def test_font_management_both_uploads_and_path_privacy(client, tmp_path):
    endpoint = "/api/fonts"
    initial = client.get(endpoint)
    assert initial.json()["fonts_dir_label"] == "fonts/"
    assert initial.json()["installed"] == []
    assert any(row["id"] == "maoken" for row in initial.json()["catalog"])
    _assert_no_path(initial, tmp_path)
    font = (Path(reportlab.__file__).parent / "fonts" / "Vera.ttf").read_bytes()
    raw = client.post(f"{endpoint}/upload", headers={**_BINARY, "X-Filename": "test.ttf"}, content=font)
    encoded = client.post(f"{endpoint}/upload", json=_upload_json("验证.ttf", font))
    for response, filename in ((raw, "test.ttf"), (encoded, "验证.ttf")):
        assert response.status_code == 200, response.text
        assert response.json()["id"] == filename
        assert response.json()["sha256"] == sha256(font).hexdigest()
        _assert_no_path(response, tmp_path)
    listing = client.get(endpoint)
    assert {item["id"] for item in listing.json()["installed"]} == {"test.ttf", "验证.ttf"}
    _assert_no_path(listing, tmp_path)
    for filename, data in (("../bad.ttf", font), ("坏.ttf", b"broken")):
        invalid = client.post(f"{endpoint}/upload", json=_upload_json(filename, data))
        assert invalid.status_code == 400 and invalid.json()["detail"]
        _assert_no_path(invalid, tmp_path)

    doctor = client.post(f"{endpoint}/doctor", json={"font_id": "验证.ttf", "probe_text": "A中"})
    [diagnosis] = doctor.json()["fonts"]
    assert diagnosis["healthy"] and diagnosis["missing_chars"] == ["中"]
    _assert_no_path(doctor, tmp_path)
    assert client.delete(f"{endpoint}/test.ttf").json()["deleted"]
    assert client.delete(f"{endpoint}/test.ttf").status_code == 404
    missing = client.post(f"{endpoint}/doctor", json={"font_id": "test.ttf"})
    assert missing.json()["fonts"] == [{"filename": "test.ttf", "healthy": False, "error": "字体文件不存在"}]
    _assert_no_path(missing, tmp_path)


def test_font_doctor_reports_incompatible_optional_clipper(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyclipper", SimpleNamespace(__version__="1.3.0"))
    doctor = client.post("/api/fonts/doctor", json={})
    assert doctor.is_success
    assert doctor.json()["dependencies"]["pyclipper"] is False


def test_preflight_render_cache_and_exports(client, sample, monkeypatch):
    mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    if not ((mirror / "MaokenYingBiKaiShuJ_0.20.ttf").is_file() and (mirror / "ChenYuluoyan-2.0-Thin.ttf").is_file()):
        pytest.skip("本机没有猫啃硬笔楷书或辰宇落雁体镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))

    def reject_network(*args, **kwargs):
        pytest.fail("本地镜像未通过字体注册表校验，测试禁止网络回退")

    monkeypatch.setattr(font_registry, "build_opener", reject_network)
    download = client.post("/api/fonts/catalog/maoken/download")
    assert download.status_code == 200, download.text
    assert download.json()["id"] == "maoken" and download.json()["verified_hash"]
    math_dl = client.post("/api/fonts/catalog/chenyuluoyan/download")
    assert math_dl.status_code == 200, math_dl.text
    assert math_dl.json()["id"] == "chenyuluoyan" and math_dl.json()["verified_hash"]
    assert client.get("/api/health").json()["installed_fonts_count"] == 2

    payload = {key: sample[key] for key in ("doc_id", "template", "contents")}
    payload["body_font_id"] = "maoken"
    payload["math_font_id"] = "chenyuluoyan"
    preflight = client.post("/api/preflight", json=payload).json()
    assert preflight["ok"] and len(preflight["regions"]) == 3
    assert all(row["ink_bounds_pt"] for row in preflight["regions"])
    real_render = rhythm_renderer.render_document_pdf
    calls = []

    def render_with_records(*args, **kwargs):
        calls.append(kwargs["allow_preview_fallback"])
        pdf, audit = real_render(*args, **kwargs)
        audit["glyph_records"] = [{"glyph": "一"}]
        audit["pages"][0]["glyph_records"] = [{"glyph": "一"}]
        return pdf, audit

    monkeypatch.setattr(rhythm_renderer, "render_document_pdf", render_with_records)
    response = client.post("/api/render", json=payload)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["render_ms"] > 0 and first["page_count"] == 2
    assert first["doc_id"] == payload["doc_id"] and first["preflight"] == preflight
    assert first["audit"]["outside_region_max_delta"] <= 3
    assert "glyph_records" not in response.text
    assert client.post("/api/render", json=payload).json() == first
    assert calls == [True]

    render_path = f"/api/renders/{first['render_id']}"
    assert client.get(f"{render_path}/pages/1.png").content.startswith(_PNG_MAGIC)
    pdf = client.get(f"{render_path}/download.pdf")
    assert pdf.headers["Content-Type"] == "application/pdf"
    assert pdf.headers["Content-Disposition"].endswith('.pdf"')
    with pymupdf.open(stream=pdf.content, filetype="pdf") as rendered:
        assert len(rendered) == 2
        assert len(rendered[0].get_drawings()) > 50
    _assert_zip(client.get(f"{render_path}/download-pages.zip", params={"dpi": 96}), 2)
    assert client.post("/api/export/pdf", json=payload).content == pdf.content
    _assert_zip(client.post("/api/export/png-zip", params={"dpi": 96}, json=payload), 2)

    narrow = deepcopy(payload)
    narrow["template"]["regions"][1]["rect"] = [54, 597, 70, 750]
    draft = client.post("/api/render", json=narrow).json()
    assert draft["audit"]["preview"] and draft["preflight"]["regions"][1]["status"] == "OVERFLOW"
    denied = client.post("/api/export/pdf", json=narrow)
    assert denied.status_code == 422 and denied.json()["preflight"] == draft["preflight"]
    assert client.post("/api/export/png-zip", json=narrow).status_code == 422
    allowed = client.post("/api/export/pdf", json={**narrow, "allow_draft": True})
    assert allowed.headers["Content-Disposition"].endswith('-draft.pdf"')
    for filename, ext in (("download.pdf", "pdf"), ("download-pages.zip", "zip")):
        url = f"/api/renders/{draft['render_id']}/{filename}"
        for options in ({}, {"allow_draft": "false"}):
            blocked = client.get(url, params=options)
            assert blocked.status_code == 422 and "allow_draft=true" in blocked.json()["detail"]
        downloaded = client.get(url, params={"allow_draft": "true", "dpi": 96})
        assert downloaded.headers["Content-Disposition"].endswith(f'-draft.{ext}"')
        if ext == "pdf":
            assert downloaded.content == allowed.content
        else:
            _assert_zip(downloaded, 2)

    strike = client.post("/api/render", json={**payload, "options": {
        "seed": 9, "strikethrough": {"enabled": True, "rate": 0.12, "style": "double_line"},
    }})
    assert strike.status_code == 200, strike.text
    marked = strike.json()
    assert marked["render_id"] != first["render_id"] and marked["preflight"]["ok"]
    assert sum(row["strikethrough_count"] for row in marked["preflight"]["regions"]) > 0
    bad_options = client.post("/api/render", json={**payload, "options": {"rhythm": {"lean_corr": 0.981}}})
    assert bad_options.status_code == 422


def _assert_no_cache_html(response):
    cache_control = response.headers.get("Cache-Control", "")
    assert "no-store" in cache_control and "no-cache" in cache_control
    assert response.headers.get("Pragma") == "no-cache"


def test_static_built_and_placeholder(client, tmp_path):
    placeholder = client.get("/")
    assert "前端尚未构建" in placeholder.text
    _assert_no_cache_html(placeholder)
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    entry = "<html><title>工作室前端测试</title></html>"
    (dist / "index.html").write_text(entry, encoding="utf-8")
    (dist / "robots.txt").write_text("User-agent: *", encoding="utf-8")
    (assets / "app.js").write_text("const loaded = true;", encoding="utf-8")

    with TestClient(create_app(tmp_path / "fonts", dist)) as built:
        assert built.get("/api/health").json()["has_frontend_dist"]
        for html_path in ("/", "/index.html", "/workspace/edit"):
            html_resp = built.get(html_path)
            assert html_resp.text == entry
            _assert_no_cache_html(html_resp)
            _assert_no_cache_html(built.head(html_path))
        assert built.get("/robots.txt").text == "User-agent: *"
        assert built.get("/assets/app.js").text == "const loaded = true;"
        assert built.get("/assets/missing.js").status_code == 404
        for url in ("/missing.svg", "/sub/missing.css", "/.env", "/docs/missing", "/redoc/missing", "/openapi.json/missing"):
            assert built.get(url).status_code == 404
        assert built.get("/openapi.json").json()["info"]["title"] == "InkDraft Studio"
        for method in ("GET", "POST"):
            missing = built.request(method, "/api/nonexistent")
            assert missing.status_code == 404 and missing.headers["Cache-Control"] == "no-store"
            assert missing.json()["detail"]


def test_workspace_lru_and_failed_build():
    pdf = build_sample_pack()["pdf_bytes"]
    store = WorkspaceStore(max_docs=2, max_renders=2)
    first = store.add_pdf("first.pdf", pdf)
    second = store.add_pdf("second.pdf", pdf)
    assert store.get_doc(first.doc_id) == first
    store.add_pdf("third.pdf", pdf)
    with pytest.raises(KeyError):
        store.get_doc(second.doc_id)

    def build():
        return first.doc_id, pdf, {}, {}, first.page_count

    def fail():
        raise ValueError("构建失败")

    a = store.get_or_put_render("a", build)
    b = store.get_or_put_render("b", build)
    assert store.get_or_put_render("a", fail) == a
    with pytest.raises(ValueError, match="构建失败"):
        store.get_or_put_render("c", fail)
    assert store.get_render(b.render_id) == b
    assert store.get_render(a.render_id) == a
    store.get_or_put_render("c", build)
    with pytest.raises(KeyError):
        store.get_render(b.render_id)
    assert store.get_or_put_render("b", build).render_id != b.render_id


def test_launcher_paths_and_port_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("INKDRAFT_FONTS_DIR", raising=False)
    root = Path(__file__).resolve().parents[1]
    data = tmp_path / "user"
    monkeypatch.setenv("INKDRAFT_DATA_DIR", str(data))
    assert launcher.resolve_runtime_paths() == (data / "fonts", root / "studio_app" / "frontend" / "dist")
    assert "default=8775" in (root / "studio_app" / "launcher.py").read_text(encoding="utf-8")
    bundle = tmp_path / "bundle"
    dist = bundle / "studio_app" / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").touch()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "InkDraft.exe"))
    assert launcher.resolve_runtime_paths() == (data / "fonts", dist)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = listener.getsockname()[1]
        assert busy < launcher.find_available_port("127.0.0.1", busy) <= busy + 34
        with launcher._bind_listener("localhost", busy) as selected:
            assert selected.getsockname()[0] == "127.0.0.1" and selected.getsockname()[1] > busy


@pytest.mark.parametrize("fail", [False, True])
def test_pending_render_shares_result_without_blocking_workspace_reads(monkeypatch, fail):
    store = WorkspaceStore()
    doc = store.add_pdf("source.pdf", build_sample_pack()["pdf_bytes"])
    value = doc.doc_id, doc.pdf_bytes, {}, {"ok": True}, doc.page_count
    cached = store.get_or_put_render("old", lambda: value)
    started, joined, release = Event(), Event(), Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    monkeypatch.setattr(workspace_store, "Future", ObservedFuture)

    def slow():
        started.set()
        assert release.wait(8)
        if fail:
            raise ValueError("构建失败")
        return value

    with ThreadPoolExecutor(max_workers=3) as pool:
        owner = pool.submit(store.get_or_put_render, "new", slow)
        try:
            assert started.wait(3)
            waiter = pool.submit(store.get_or_put_render, "new", lambda: pytest.fail("重复构建"))
            assert joined.wait(3)
            assert pool.submit(store.get_doc, doc.doc_id).result(timeout=2) == doc
            assert pool.submit(store.get_render, cached.render_id).result(timeout=2) == cached
            other = pool.submit(store.get_or_put_render, "other", lambda: value).result(timeout=2)
            assert other.cache_key == "other"
        finally:
            release.set()
        if fail:
            for call in (owner, waiter):
                with pytest.raises(ValueError, match="构建失败"):
                    call.result(timeout=3)
            assert store.get_or_put_render("new", lambda: value).pdf_bytes == doc.pdf_bytes
        else:
            assert owner.result(timeout=3) is waiter.result(timeout=3)


@pytest.mark.parametrize("fail", [False, True])
def test_launcher_passes_reserved_listener_and_closes_it(tmp_path, monkeypatch, fail):
    captured = []

    def run(server, *, sockets):
        [listener] = sockets
        captured.append(listener)
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        assert server.config.port == listener.getsockname()[1]
        with socket.socket() as contender, pytest.raises(OSError):
            contender.bind(listener.getsockname())
        if fail:
            raise RuntimeError("启动中断")

    monkeypatch.setattr(uvicorn.Server, "run", run)
    monkeypatch.setenv("INKDRAFT_FONTS_DIR", str(Path(__file__).resolve().parents[1] / "assets"))
    data = tmp_path / "user"
    args = ["--no-browser", "--port", "0", "--fonts-dir", str(tmp_path / "fonts"),
            "--static-dir", str(tmp_path), "--data-dir", str(data)]
    if fail:
        with pytest.raises(RuntimeError, match="启动中断"):
            launcher.main(args)
    else:
        launcher.main(args)
    assert len(captured) == 1 and captured[0].fileno() == -1
    assert data.is_dir()


def test_import_with_unusable_default_font_directory(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, INKDRAFT_FONTS_DIR=str(root / "assets"))
    command = ("from studio_app.backend.app import create_app\n"
               "import sys\n"
               "from pathlib import Path\n"
               "from fastapi.testclient import TestClient\n"
               "with TestClient(create_app(Path(sys.argv[1]), Path(sys.argv[1]))) as api:\n"
               "    assert api.get('/api/health').json()['status'] == 'ok'\n")
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", command, str(tmp_path / "fonts")],
                   env=env, check=True, timeout=20)


def test_freeform_sample_preflight_render_realism_and_exports(client, monkeypatch):
    mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    if not ((mirror / "MaokenYingBiKaiShuJ_0.20.ttf").is_file() and (mirror / "ChenYuluoyan-2.0-Thin.ttf").is_file()):
        pytest.skip("本机没有猫啃硬笔楷书或辰宇落雁体镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
    assert client.post("/api/fonts/catalog/maoken/download").status_code == 200
    assert client.post("/api/fonts/catalog/chenyuluoyan/download").status_code == 200

    sample_resp = client.get("/api/freeform/sample")
    assert sample_resp.status_code == 200
    markdown = sample_resp.json()["markdown"]
    assert "# " in markdown and "## " in markdown

    # 编译报错精确带行号
    bad = client.post("/api/freeform/preflight", json={
        "markdown": "# 姓名：测试\n\n## 1. 错误行\n此处未闭合 $x + 1",
        "body_font_id": "maoken",
        "math_font_id": "chenyuluoyan",
    })
    assert bad.status_code == 422 and bad.json()["line"] == 4

    payload = {
        "markdown": markdown,
        "body_font_id": "maoken",
        "math_font_id": "chenyuluoyan",
        "realism": {"paper": "lined-paper", "imaging": "clean-scan"},
    }
    pf = client.post("/api/freeform/preflight", json=payload)
    assert pf.status_code == 200 and pf.json()["ok"] and pf.json()["page_count"] >= 1

    rendered = client.post("/api/freeform/render", json=payload)
    assert rendered.status_code == 200, rendered.text
    rid = rendered.json()["render_id"]
    vec_png = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=96&layer=vector")
    real_png = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=96&layer=realism")
    assert vec_png.status_code == 200 and vec_png.content.startswith(b"\x89PNG")
    assert real_png.status_code == 200 and real_png.content.startswith(b"\x89PNG")
    assert vec_png.content != real_png.content

    vec_pdf = client.post("/api/freeform/export/pdf", json={**payload, "layer": "vector"})
    real_pdf = client.post("/api/freeform/export/pdf?dpi=96", json={**payload, "layer": "realism"})
    assert vec_pdf.status_code == 200 and vec_pdf.content.startswith(b"%PDF-")
    assert real_pdf.status_code == 200 and real_pdf.content.startswith(b"%PDF-")

    z = client.post("/api/freeform/export/png-zip?dpi=96", json={**payload, "layer": "realism"})
    assert z.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z.content)) as bundle:
        assert "page_01.png" in bundle.namelist()


def test_freeform_atomic_pagination_and_ofl_symbol_fallback(client, monkeypatch):
    hardpen = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    fonts_root = Path(__file__).resolve().parents[1] / "assets" / "fonts"
    needed = [
        hardpen / "MaokenYingBiKaiShuJ_0.20.ttf",
        hardpen / "ChenYuluoyan-2.0-Thin.ttf",
        fonts_root / "Slidexiaxing-Regular.ttf",
    ]
    if not all(p.is_file() for p in needed):
        pytest.skip("本机缺少演示夏行楷、猫啃或辰宇镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", f"{hardpen};{fonts_root}")
    for fid in ("maoken", "chenyuluoyan", "slidexiaxing"):
        assert client.post(f"/api/fonts/catalog/{fid}/download").status_code == 200

    # 生成 8 道带 ∑ 的长题触发整题自动分页，并验证演示夏行楷通过受控 OFL 回退 0 缺字
    blocks = ["# 姓名：示例姓名  学号：2026000000  班级：数理试验班"]
    for i in range(1, 9):
        blocks.append(
            f"\n## {i}. 第 {i} 题抽样分布与估计\n"
            f"解：设样本均值为 $\\bar{{X}}$，由正态总体性质得 $\\bar{{X}} = \\frac{{1}}{{n}}\\sum_{{k=1}}^{{n}} X_k$，且满足 \\underline{{无偏性}}。\n"
            f"$$T_{i} = \\frac{{\\bar{{X}} - \\mu}}{{S / \\sqrt{{n}}}} \\sim t(n - 1), \\quad |\\bar{{X}} - \\mu| \\leq \\frac{{2\\sigma}}{{\\sqrt{{n}}}}$$"
        )
    resp = client.post("/api/freeform/render", json={
        "markdown": "\n".join(blocks),
        "body_font_id": "slidexiaxing",
        "math_font_id": "chenyuluoyan",
        "realism": {"paper": "white-paper", "imaging": "desk-photo"},
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preflight"]["ok"] and body["preflight"]["missing_unique"] == []
    assert body["page_count"] >= 2


def test_freeform_guard_and_export_errors(client, latin_request, tmp_path):
    base = "/api/freeform"
    for method, path in (("GET", "/sample"), ("POST", "/preflight"), ("POST", "/render"),
                         ("GET", "/renders/absent/pages/1.png"), ("POST", "/export/pdf"), ("POST", "/export/png-zip")):
        response = client.request(method, base + path, headers={"Host": "outside.invalid"})
        assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"
    payload = dict(markdown="a\U0010fffd", body_font_id=latin_request["body_font_id"])
    preview = client.post(base + "/render", json=payload).json()
    assert preview["preflight"]["missing_unique"] == ["\U0010fffd"]
    for path, extension in (("/export/pdf", "pdf"), ("/export/png-zip", "zip")):
        url = base + path
        denied = client.post(url, json=payload)
        assert denied.status_code == 422 and denied.json()["preflight"] == preview["preflight"]
        draft = client.post(url, json={**payload, "allow_draft": True, "layer": "vector"})
        assert draft.status_code == 200
        assert draft.headers["Content-Disposition"] == (
            f'attachment; filename="inkdraft-freeform-{preview["render_id"]}-draft.{extension}"'
        )
        missing = client.post(url, json={**payload, "body_font_id": "missing.ttf"})
        assert missing.status_code == 404
        _assert_no_path(missing, tmp_path)
        assert client.post(url, json={**payload, "layout": {"leading_pt": 0}}).status_code == 422
        assert client.post(url + "?dpi=0", json=payload).status_code == 422
        syntax = client.post(url, json={**payload, "markdown": "a\n$x"})
        assert syntax.status_code == 422 and syntax.json()["line"] == 2


def test_both_modes_invalidate_cache_when_additional_symbol_font_changes(client, latin_request, monkeypatch):
    from fontTools.ttLib import TTFont

    original = (Path(reportlab.__file__).parent / "fonts" / "Vera.ttf").read_bytes()

    def remove_chars(chars):
        with TTFont(io.BytesIO(original), recalcTimestamp=False) as font:
            for table in font["cmap"].tables:
                if table.isUnicode():
                    for ch in chars:
                        table.cmap.pop(ord(ch), None)
            buf = io.BytesIO()
            font.save(buf)
            return buf.getvalue()

    def install(name, data):
        response = client.post("/api/fonts/upload", headers={**_BINARY, "X-Filename": name}, content=data)
        assert response.status_code == 200, response.text

    # 正文字体始终提供 ±，只有后续安装的符号字体提供 ∑。
    install("body.ttf", remove_chars("∑"))
    install("math.ttf", remove_chars("±∑"))
    second = remove_chars("Z")
    candidates = [
        {"filename": name, "bytes": len(data), "sha256": sha256(data).hexdigest()}
        for name, data in (("preferred.ttf", original), ("second.ttf", second))
    ]
    monkeypatch.setattr(font_registry, "OPEN_FONT_CATALOG", [*font_registry.OPEN_FONT_CATALOG, *candidates])
    formula = r"$\sum_{i=1}^n i$"
    selected = dict(body_font_id="body.ttf", math_font_id="math.ttf")
    requests = (("/api/render", {**latin_request, **selected, "contents": {"r": formula}}),
                ("/api/freeform/render", {**selected, "markdown": formula}))

    def render_both():
        results = []
        for route, payload in requests:
            response = client.post(route, json=payload)
            assert response.status_code == 200, response.text
            results.append(response.json())
        return results

    missing = render_both()
    assert all("∑" in item["preflight"]["missing_unique"] for item in missing)
    install("second.ttf", second)
    first = render_both()
    assert all(item["preflight"]["ok"] for item in first)
    install("preferred.ttf", original)
    changed = render_both()
    assert all(item["preflight"]["ok"] for item in changed)
    assert all(a["render_id"] != b["render_id"] for a, b in zip(first, changed))
    assert client.delete("/api/fonts/preferred.ttf").is_success
    assert render_both() == first


def test_normalize_api_and_font_roles(client, latin_request):
    url = "/api/freeform/normalize"
    payload = {"raw_text": r"**解**：\(x\) 和 1/2", "auto_convert_plain_math": True}
    result = client.post(url, json=payload)
    assert result.is_success and result.json()["markdown"] == r"解：$x$ 和 $\frac{1}{2}$"
    assert result.json()["stats"]["delimiters_converted"] == 1
    assert client.post(url, json=payload, headers={"Origin": "https://example.org"}).status_code == 403
    assert client.post(url, json={"raw_text": "x" * 200001}).status_code == 422
    assert "## 第1题" in client.get("/api/freeform/sample").json()["ai_prompt_template"]
    rows = client.get("/api/fonts").json()["catalog"]
    assert rows[0]["recommended_for_body"] and all(row["role_label"] for row in rows)
    custom = next(row for row in rows if row["id"] == latin_request["body_font_id"])
    assert custom["role"] == "math" and custom["recommended_for_math"] and not custom["recommended_for_body"]
    assert (custom["cjk_coverage"], custom["ascii_coverage"]) == (0., 1.)


def test_optional_marks_match_plain_ink_when_disabled(client, latin_request):
    def drawings(markdown, layout):
        response = client.post("/api/freeform/export/pdf", json=dict(
            markdown=markdown, body_font_id=latin_request["body_font_id"], layout=layout, layer="vector"))
        assert response.is_success, response.text
        with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
            return pdf[0].get_drawings()
    source = r"a\boxed{bc}\underline{de}\uunderline{fg}"
    plain = drawings("abcdefg", {})
    assert drawings(source, {}) == drawings(source, {"enable_marks": False}) == plain
    assert len(drawings(source, {"enable_marks": True})) == len(plain) + 4


def test_widened_ranges_reach_layout(client, latin_request):
    options = dict(naturalness=2., rhythm=dict(lean_deg=4., lean_corr=.98, arc_amp_pt=10.,
                   word_cluster=1.8, optical_gap=1.5, tempo_gain=.25, left_margin_drift_pt=14.,
                   letter_spacing_em=.45), strikethrough=dict(enabled=True, rate=.25, max_per_region=8))
    payload = dict(markdown="abc", body_font_id=latin_request["body_font_id"], options=options)
    url = "/api/freeform/preflight"
    for size, leading in ((10., 14.), (26., 50.)):
        result = client.post(url, json={**payload, "layout": {"text_size_pt": size, "leading_pt": leading}})
        assert result.is_success and result.json()["ok"]
    bad = {**options, "glyph_style": {"large_op_scale": 1.51}}
    assert client.post(url, json={**payload, "options": bad}).status_code == 422


@pytest.mark.parametrize(("field", "value"), [
    ("body_reference_height_em", 1.15), ("body_outline_em", .03), ("body_weight_ratio", .8),
    ("body_internal_em", .031), ("body_tilt_deg", 4.), ("math_reference_height_em", 1.12),
    ("math_outline_em", .035), ("math_weight_ratio", .8), ("math_internal_em", .03),
    ("math_tilt_deg", 4.2), ("math_size_ratio", 1.25), ("math_width_scale", .8),
    ("math_rule_scale", 1.8), ("large_op_scale", 1.4),
])
def test_each_glyph_option_changes_real_ink_and_both_cache_keys(client, latin_request, field, value):
    content = r"abc $\frac{x}{2} + \sum_i^n k$"
    for url, request in (
        ("/api/render", {**latin_request, "contents": {"r": content}}),
        ("/api/freeform/render", {"body_font_id": latin_request["body_font_id"], "markdown": content}),
    ):
        normal, adjusted = [client.post(url, json={**request, "options": {"glyph_style": style}})
                            for style in ({}, {field: value})]
        assert normal.is_success and adjusted.is_success, adjusted.text
        ids = [response.json()["render_id"] for response in (normal, adjusted)]
        assert ids[0] != ids[1]
        if field.endswith("weight_ratio") and not font_registry._has_clipper():
            continue
        def pixels(render_id):
            path = (f"/api/freeform/renders/{render_id}/pages/1.png?dpi=144&layer=vector"
                    if "freeform" in url else f"/api/renders/{render_id}/pages/1.png?dpi=144")
            response = client.get(path)
            assert response.is_success
            return response.content
        assert pixels(ids[0]) != pixels(ids[1])


def test_thinning_fallback_and_outline_order(latin_request, tmp_path, monkeypatch):
    from handwritten_lab.math_weight import FilledWeightInk

    def load():
        return font_registry.load_studio_ink(latin_request["body_font_id"], None, tmp_path / "fonts",
                                            glyph_style=dict(body_outline_em=.03, body_weight_ratio=.8,
                                                             math_outline_em=.03, math_weight_ratio=.8))
    def glyphs(ink):
        return [provider.glyph("a", 15, 7) for provider in (ink, ink.math_ink)]

    enabled = load()
    if font_registry._has_clipper():
        assert all(b.records[0]["math_weight"]["filled_area_ratio"] < 1 for b in glyphs(enabled))

        def reject(*args, **kwargs):
            raise ValueError("该轮廓无法保持拓扑")
        monkeypatch.setattr(FilledWeightInk, "glyph", reject)
        assert all(b.shapes[0].outline_width == pytest.approx(.45) for b in glyphs(enabled))
    before = font_registry.render_font_signature(enabled)
    monkeypatch.setitem(sys.modules, "pyclipper", None)
    fallback = load()
    assert not font_registry._has_clipper()
    assert (before != font_registry.render_font_signature(fallback)) == (enabled is not fallback)
    assert all("math_weight" not in b.records[0] and b.shapes[0].outline_width == pytest.approx(.45)
               for b in glyphs(fallback))


@pytest.mark.parametrize("style", ["mixed", "single_slash", "double_slash", "double_line",
                                    "cross_out", "scribble", "diagonal"])
def test_corrections_insert_wrong_glyph_and_fit_in_both_modes(style, tmp_path, monkeypatch):
    entry = font_registry.OPEN_FONT_CATALOG[0]
    mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
    if not (mirror / entry["filename"]).exists():
        pytest.skip("本机无已核对的中文字体镜像")
    monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
    font_registry.download_catalog_font(entry["id"], tmp_path)
    ink = font_registry.load_studio_ink(entry["id"], None, tmp_path)
    options = dict(seed=7, strikethrough=dict(enabled=True, rate=.25, max_per_region=3, style=style))
    line = "这里记录平均速度和相对误差"
    content = "\n".join([line] * 4)
    doc = freeform_renderer.compile_freeform_markdown(content)
    engine = freeform_renderer._FreeformEngine(doc, ink, options, freeform_renderer._normalize_layout(None))
    rows = list(engine._layout_problem(doc["problems"][0], 0))
    total = sum(len(r["box"].records) for r in rows)
    assert all(r.get("issue") is None for r in rows)
    assert total == 4 * len(line) + engine._strike_count
    assert engine._strike_count == 3
    strokes = []
    for row in rows:
        box = row["box"]
        letters = [(shape, record["char"]) for shape, record in
                   zip((s for s in box.shapes if not s.stroke), box.records, strict=True)]
        correct = "".join(char for shape, char in letters if not shape.ink_delta)
        assert correct == line
        for i, (shape, char) in enumerate(letters):
            if shape.ink_delta:
                assert char != letters[i + 1][1] and i > 0
        wrong_indices = [i for i, shape in enumerate(box.shapes) if .07 <= shape.ink_delta <= .11]
        for i in wrong_indices:
            assert box.shapes[i + 1].stroke > 0
            points = box.shapes[i + 1].contours[0]
            strokes.append(np.round(points - points[0], 5).tobytes())
    assert len(strokes) == len(set(strokes)) == 3
    with pymupdf.open() as pdf:
        pdf.new_page(width=520, height=440)
        data = pdf.tobytes()
    cfg = dict(page_count=1, regions=[dict(id="r", page=1, rect=[20, 20, 495, 405])])
    _, audit = rhythm_renderer.render_document_pdf(data, cfg, {"r": content}, ink, options)
    assert audit["preflight"]["ok"] and audit["preflight"]["regions"][0]["strikethrough_count"] == 3

    # 把同一行宽度恰好限定在原字排布的宽度；插字放不下时应逐字恢复原稿。
    engine = freeform_renderer._FreeformEngine(doc, ink, options, freeform_renderer._normalize_layout(None))
    _, _, _, _, units, size, _, _ = next(engine._raw_lines(doc["problems"][0], 0))
    engine.usable_width = engine._positions(units, size, final=True)[1]
    engine._strike_count, engine._previous_strike = 0, None
    engine._wrong_letters = list(line)
    box, _ = engine._compose_line_box("final", units, size, "p0-r0")
    assert engine._strike_count == 0 and "".join(r["char"] for r in box.records) == line


def test_freeform_formula_symmetric_gaps_and_item_tweaks(client, latin_request):
    """验证默认独立公式上下净距对称、元素包围盒导出，以及局部流式顺移、自由拖放、矢量缩放与越界预检。"""
    font_id = latin_request["body_font_id"]
    md = (
        "# Name: Test  ID: 2026\n\n"
        "## 1. Formula Test\n"
        "Line above formula:\n"
        "$$y = \\frac{x + 1}{2}$$\n"
        "Line below formula.\n"
        "Third line in block."
    )
    base_req = {
        "markdown": md,
        "body_font_id": font_id,
        "options": {"seed": 42, "naturalness": 0.0, "rhythm": {"enabled": False}},
        "layout": {"formula_gap_top_pt": 8.5, "formula_gap_bottom_pt": 8.5},
        "realism": {"paper": "none", "imaging": "none"},
        "allow_draft": True,
    }
    res0 = client.post("/api/freeform/render", json=base_req)
    assert res0.status_code == 200, res0.text
    d0 = res0.json()
    assert d0["preflight"]["ok"]
    items0 = {item["id"]: item for item in d0["audit"]["items"]}
    assert "header-p1" in items0
    above = next(it for it in d0["audit"]["items"] if it["kind"] in ("text", "final") and "Line above" in it["label"])
    formula = next(it for it in d0["audit"]["items"] if it["kind"] == "display")
    below = next(it for it in d0["audit"]["items"] if it["kind"] in ("text", "final") and "Line below" in it["label"])
    third = next(it for it in d0["audit"]["items"] if it["kind"] in ("text", "final") and "Third line" in it["label"])

    # 1. 默认公式上下真实墨迹净距应对称接近 8.5 pt（误差 < 0.2 pt），不会出现上松下紧的整行空洞。
    top_gap = formula["rect"][1] - above["rect"][3]
    bottom_gap = below["rect"][1] - formula["rect"][3]
    assert abs(top_gap - 8.5) < 0.25 and abs(bottom_gap - 8.5) < 0.25

    # 2. 流式段前距 gap_before_pt：向上提公式 5pt，公式及下方两行同步顺移约 5pt，上方正文不动。
    res_flow = client.post("/api/freeform/render", json={
        **base_req,
        "tweaks": {formula["id"]: {"gap_before_pt": -5.0}},
    })
    assert res_flow.status_code == 200, res_flow.text
    d_flow = res_flow.json()
    assert d_flow["render_id"] != d0["render_id"]
    items_flow = {it["id"]: it for it in d_flow["audit"]["items"]}
    assert items_flow[formula["id"]]["tweaked"] is True
    assert abs(items_flow[above["id"]]["rect"][1] - above["rect"][1]) < 0.1
    assert abs((items_flow[formula["id"]]["rect"][1] - formula["rect"][1]) - (-5.0)) < 0.25
    assert abs((items_flow[below["id"]]["rect"][1] - below["rect"][1]) - (-5.0)) < 0.25
    assert abs((items_flow[third["id"]]["rect"][1] - third["rect"][1]) - (-5.0)) < 0.25

    # 3a. 纯自由拖放 dx_pt/dy_pt：仅移动公式本身，不挤动下方正文。
    res_drag = client.post("/api/freeform/render", json={
        **base_req,
        "tweaks": {formula["id"]: {"dx_pt": 24.0, "dy_pt": 12.0}},
    })
    assert res_drag.status_code == 200, res_drag.text
    items_drag = {it["id"]: it for it in res_drag.json()["audit"]["items"]}
    assert abs((items_drag[formula["id"]]["rect"][0] - formula["rect"][0]) - 24.0) < 0.2
    assert abs((items_drag[formula["id"]]["rect"][1] - formula["rect"][1]) - 12.0) < 0.2
    assert abs(items_drag[below["id"]]["rect"][1] - below["rect"][1]) < 0.1

    # 3b. 矢量缩放 scale + 倾角 rotate_deg + 局部字距 letter_spacing_em：公式居中放大并自动防撞下方，正文加宽。
    res_scale = client.post("/api/freeform/render", json={
        **base_req,
        "tweaks": {
            formula["id"]: {"dx_pt": 24.0, "scale": 1.35, "rotate_deg": 4.0},
            below["id"]: {"letter_spacing_em": 0.12},
        },
    })
    assert res_scale.status_code == 200, res_scale.text
    items_scale = {it["id"]: it for it in res_scale.json()["audit"]["items"]}
    cx0 = (formula["rect"][0] + formula["rect"][2]) * 0.5
    cx1 = (items_scale[formula["id"]]["rect"][0] + items_scale[formula["id"]]["rect"][2]) * 0.5
    w0 = formula["rect"][2] - formula["rect"][0]
    w1 = items_scale[formula["id"]]["rect"][2] - items_scale[formula["id"]]["rect"][0]
    assert abs((cx1 - cx0) - 24.0) < 0.8 and w1 > w0 * 1.25
    assert items_scale[below["id"]]["rect"][1] > items_scale[formula["id"]]["rect"][3]
    bw0 = below["rect"][2] - below["rect"][0]
    bw1 = items_scale[below["id"]]["rect"][2] - items_scale[below["id"]]["rect"][0]
    assert bw1 > bw0 + 3.0

    # 4. 拖出纸面边界时预检拦截 CLIPPED 且严格导出返回 422。
    bad_req = {**base_req, "tweaks": {formula["id"]: {"dx_pt": 420.0}}}
    res_clip = client.post("/api/freeform/preflight", json=bad_req)
    assert res_clip.status_code == 200 and not res_clip.json()["ok"]
    assert any(iss["status"] == "CLIPPED" for iss in res_clip.json()["issues"])
    for kind, extension in (("pdf", "pdf"), ("png-zip", "zip")):
        url = f"/api/freeform/export/{kind}"
        res_exp = client.post(url, json={**bad_req, "allow_draft": False, "layer": "vector"})
        assert res_exp.status_code == 422 and res_exp.json()["preflight"] == res_clip.json()
        draft = client.post(url, json={**bad_req, "allow_draft": True, "layer": "vector"})
        assert draft.is_success and draft.headers["Content-Disposition"].endswith(f'-draft.{extension}"')


def test_freeform_preview_max_width_preserves_lined_paper_and_vector_sync(client, latin_request):
    """验证按预览展示宽度服务端降采样后：全页 31 条横线无中部丢失、矢量与纸墨层同尺寸且不放大原图。"""
    from PIL import Image

    req = {
        "markdown": "# Name: Test  ID: 2026\n\n## 1. Line Visibility\nSample text line for preview check.",
        "body_font_id": latin_request["body_font_id"],
        "options": {"seed": 42, "naturalness": 0.0, "rhythm": {"enabled": False}},
        "realism": {"paper": "lined-paper", "imaging": "none"},
        "allow_draft": True,
    }
    rendered = client.post("/api/freeform/render", json=req)
    assert rendered.status_code == 200, rendered.text
    rid = rendered.json()["render_id"]

    # 1. 请求 576px 预览宽度：200 DPI (1654x2339) 走 BOX 能量守恒缩图，上/中/下全部 31 条横线均保持显著凹陷。
    r_real = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&layer=realism&max_width=576")
    r_vec = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&layer=vector&max_width=576")
    assert r_real.status_code == 200 and r_vec.status_code == 200
    with Image.open(io.BytesIO(r_real.content)) as im_real, Image.open(io.BytesIO(r_vec.content)) as im_vec:
        assert im_real.width == 576
        assert im_real.size == im_vec.size
        arr = np.asarray(im_real.convert("RGB"), dtype=np.float32)

    h, w, _ = arr.shape
    r75 = np.percentile(arr[:, int(w * 0.15) : int(w * 0.85), 0], 75, axis=1)
    pt_to_px = h / 841.89
    first_y = (22.0 + 26.0 + 24.5 * 0.72) * pt_to_px
    step = 24.5 * pt_to_px
    line_dips: list[float] = []
    y = first_y
    while y < h - 18.0 * pt_to_px:
        yi = int(round(y))
        best_dip = max(
            float((r75[yy - 4 : yy - 1].mean() + r75[yy + 2 : yy + 5].mean()) * 0.5 - r75[yy])
            for yy in range(max(4, yi - 2), min(h - 5, yi + 3))
        )
        line_dips.append(best_dip)
        y += step

    assert len(line_dips) == 31
    assert min(line_dips) >= 4.0, f"横线在中部存在丢失或过度衰减: {line_dips}"

    # 2. 传入大于原图宽度(1654px)的 max_width=2000 时不放大；layer=vector 原样返回原始字节。
    r_full_vec = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&layer=vector")
    r_large_vec = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&layer=vector&max_width=2000")
    r_large_real = client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&layer=realism&max_width=2000")
    assert r_full_vec.status_code == 200 and r_large_vec.status_code == 200 and r_large_real.status_code == 200
    assert r_large_vec.content == r_full_vec.content
    with Image.open(io.BytesIO(r_large_real.content)) as im_large, Image.open(io.BytesIO(r_full_vec.content)) as im_full:
        assert im_large.size == im_full.size and im_large.width < 2000

    # 3. 越界 max_width 被接口校验拦截为 422，底层辅助函数拒绝非正整数。
    assert client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&max_width=100").status_code == 422
    assert client.get(f"/api/freeform/renders/{rid}/pages/1.png?dpi=200&max_width=4000").status_code == 422
    for invalid in (0, -5, True):
        with pytest.raises(ValueError, match="max_width"):
            paper_realism.downsample_png_max_width(r_full_vec.content, invalid)

