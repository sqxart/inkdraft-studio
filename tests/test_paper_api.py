"""验收纸张上传、扫描、分享、空白打印、排版渲染与工程恢复接口。"""

import base64
import random
import shutil
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

import numpy as np
import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from inkdraft_core import paper_geometry
from studio_app.backend.app import create_app


_BINARY = {"Content-Type": "application/octet-stream"}
_ORIGIN = "http://localhost:5173"
_B5 = (515.9055, 728.5039)


@pytest.fixture
def client(tmp_path):
    """为每个测试创建独立的纸张库、工程目录和字体目录。"""
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    for filename in ("Vera.ttf", "VeraIt.ttf"):
        shutil.copyfile(Path(reportlab.__file__).parent / "fonts" / filename, fonts / filename)
    with TestClient(create_app(fonts, tmp_path / "static", data_dir=tmp_path / "data")) as api:
        yield api


def _png(image):
    """将测试底图编码为 PNG 字节。"""
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _base64_file(filename, data):
    """构造 JSON 上传中使用的文件对象。"""
    return {"filename": filename, "content_base64": base64.b64encode(data).decode("ascii")}


def _pdf(*sizes, shaded=False):
    """生成指定尺寸的纸张底图，可在左半页加入光照差。"""
    with pymupdf.open() as document:
        for width, height in sizes:
            page = document.new_page(width=width, height=height)
            if shaded:
                page.draw_rect((0, 0, width * 0.5, height), color=None, fill=(0.56, 0.65, 0.76))
        return document.tobytes()


def _paper(response):
    """确认纸张操作成功并取出响应中的配置。"""
    assert response.status_code == 200, response.text
    return response.json()["paper"]


def test_create_update_and_delete_papers(client):
    """覆盖单图、双图、两页 PDF、局部更新和删除后的路由响应。"""
    assert client.get("/api/papers").json() == {"papers": []}
    first = _png(Image.new("RGB", (160, 220), (230, 221, 210)))
    continuation = _png(Image.new("RGB", (160, 220), (199, 210, 230)))

    single = _paper(client.post("/api/papers", content=first, headers={**_BINARY, "X-Filename": "sheet.png"}))
    assert (single["name"], single["page_mode"], single["add_paper_texture"]) == ("sheet", "uniform", False)
    pair = _paper(client.post("/api/papers", json={
        "name": "首页和续页", "recommended_layout": {"leading_pt": 23.0},
        "files": [_base64_file("first.png", first), _base64_file("next.png", continuation)],
    }))
    assert pair["page_mode"] == "first_and_continuation"
    assert pair["first_asset"]["filename"] == "first.png"
    assert pair["continuation_asset"]["filename"] == "next.png"

    pdf_paper = _paper(client.post("/api/papers", params={"filename": "两页底图.pdf", "name": "试卷"},
                                   content=_pdf(_B5, _B5), headers=_BINARY))
    assert (pdf_paper["name"], pdf_paper["page_mode"], pdf_paper["add_paper_texture"]) == (
        "试卷", "first_and_continuation", True,
    )
    assert [pdf_paper[slot]["page_index"] for slot in ("first_asset", "continuation_asset")] == [1, 2]

    url = f"/api/papers/{pair['paper_id']}"
    preflight = client.options(url, headers={
        "Origin": _ORIGIN, "Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "Content-Type",
    })
    assert preflight.status_code == 200
    assert "PATCH" in preflight.headers["access-control-allow-methods"].split(", ")
    changed = _paper(client.patch(url, json={
        "name": "改名后的作业纸", "recommended_layout": {"margin_top_pt": 38.0},
        "page_mode": "pool", "size_mode": "a4_cover", "pool_order": "random_no_repeat",
        "add_paper_texture": True, "match_lighting_field": False,
        "pool_files": [_base64_file("next.png", continuation), _base64_file("first.png", first)],
    }))
    assert changed["name"] == "改名后的作业纸"
    assert changed["recommended_layout"]["margin_top_pt"] == 38.0
    assert changed["recommended_layout"]["leading_pt"] == 23.0
    assert (changed["page_mode"], changed["size_mode"], changed["pool_order"]) == ("pool", "a4_cover", "random_no_repeat")
    assert changed["add_paper_texture"] and not changed["match_lighting_field"]
    assert [asset["filename"] for asset in changed["pool_assets"]] == ["next.png", "first.png"]
    assert changed["resolved_page_size_pt"] == {"width_pt": 595.2756, "height_pt": 841.8898}
    replaced = _paper(client.patch(url, json={
        "page_mode": "first_and_continuation", "first_file": _base64_file("首页.png", first),
        "continuation_file": _base64_file("续页.png", continuation),
    }))
    assert replaced["first_asset"]["filename"] == "首页.png"
    assert replaced["continuation_asset"]["filename"] == "续页.png"
    assert pair["fingerprint"] != replaced["fingerprint"]
    listed = {paper["paper_id"]: paper for paper in client.get("/api/papers").json()["papers"]}
    assert listed == {paper["paper_id"]: paper for paper in (single, replaced, pdf_paper)}

    deleted = client.delete(url)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "paper_id": pair["paper_id"]}
    for response in (client.delete(url), client.patch(url, json={"name": "找不到"}),
                     client.get(f"{url}/preview"), client.get(f"{url}/export")):
        assert response.status_code == 404
        assert pair["paper_id"] in response.json()["detail"]


def test_large_paper_json_keeps_other_request_limits(client):
    """合法的大图可创建和替换，普通请求和其他路径仍受两 MiB 限制。"""
    size = (1000, 900)
    raw = _png(Image.frombytes("RGB", size, random.Random(42).randbytes(size[0] * size[1] * 3)))
    assert len(raw) > 2 * 1024 * 1024
    upload = _base64_file("large.png", raw)
    payload = {"name": "大图", "files": [upload]}
    paper = _paper(client.post("/api/papers", json=payload))
    assert (paper["first_asset"]["pixel_width"], paper["first_asset"]["pixel_height"]) == size
    url = f"/api/papers/{paper['paper_id']}"
    assert _paper(client.patch(url, json={"first_file": upload}))["first_asset"] == paper["first_asset"]
    malformed = client.patch(url, json={"first_file": {"filename": "bad.png", "content_base64": "bm90?"}})
    assert malformed.status_code == 400 and "Base64" in malformed.json()["detail"]
    assert client.post("/api/freeform/render", json=payload).status_code == 413
    for path in ("/import", "/preview", "/export", f"/{paper['paper_id']}/preview"):
        assert client.patch(f"/api/papers{path}", json=payload).status_code == 413


def test_preview_slots_and_dimensions(client):
    """核对首页、续页和轮换底图各自的物理尺寸与实际缩图像素。"""
    first_color, next_color = (220, 180, 145), (145, 178, 220)
    first = _png(Image.new("RGB", (240, 360), first_color))
    continuation = _png(Image.new("RGB", (240, 300), next_color))
    paper = _paper(client.post("/api/papers", json={
        "name": "标定用纸", "add_paper_texture": True,
        "files": [_base64_file("first.png", first), _base64_file("next.png", continuation)],
    }))
    url = f"/api/papers/{paper['paper_id']}"

    def check(slot, expected_height, expected_color, expected_pixels, *, index=0):
        """检查选中槽位的实物尺寸、缩图尺寸和底图颜色。"""
        response = client.get(f"{url}/preview", params={"slot": slot, "index": index, "max_width": 200},
                              headers={"Origin": _ORIGIN})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "image/png"
        assert float(response.headers["X-Paper-Width-Pt"]) == pytest.approx(595.2756, abs=0.0001)
        assert float(response.headers["X-Paper-Height-Pt"]) == pytest.approx(expected_height, abs=0.0001)
        assert set(response.headers["access-control-expose-headers"].split(", ")) == {
            "Content-Disposition", "X-Paper-Width-Pt", "X-Paper-Height-Pt",
        }
        with Image.open(BytesIO(response.content)) as image:
            assert image.size == expected_pixels
            assert image.getpixel((100, 100)) == expected_color

    check("first", 892.9134, first_color, (200, 300))
    check("continuation", 744.0945, next_color, (200, 250))
    assert client.get(f"{url}/preview?slot=pool").status_code == 400
    _paper(client.patch(url, json={"page_mode": "pool"}))
    check("first", 892.9134, first_color, (200, 300))
    check("pool", 744.0945, next_color, (200, 250), index=1)
    check("pool", 892.9134, first_color, (200, 300), index=2)


def test_detect_rectify_preview_raw_and_restore(client):
    """从四角检测到恢复原图，检查拉直配置、空报告和预览。"""
    photo = Image.new("RGB", (480, 360), (56, 42, 28))
    ImageDraw.Draw(photo).rectangle((96, 48, 382, 298), fill=(245, 239, 226))
    paper = _paper(client.post("/api/papers", headers=_BINARY, content=_png(photo), params={
        "filename": "桌面原图.png", "size_mode": "a4_cover",
    }))
    url = f"/api/papers/{paper['paper_id']}"
    initial = client.post(f"{url}/detect-quad", json={})
    assert initial.status_code == 200
    detected = initial.json()
    for point, expected in zip(detected["quad"], [(0.2, 0.133), (0.796, 0.133), (0.796, 0.828), (0.2, 0.828)]):
        assert point == pytest.approx(expected, abs=0.03)
    assert np.asarray(detected["curve_midpoints"]) == pytest.approx(
        np.array(paper_geometry.default_curve_midpoints(detected["quad"]))
    )
    response = client.post(f"{url}/rectify", json={"quad": detected["quad"], "flatten_lighting": True})
    rectified = _paper(response)
    assert response.json()["scan_report"] is None
    assert rectified["geometry_mode"] == "rectified"
    geometry = rectified["first_asset"]["geometry"]
    assert geometry["quad"] == detected["quad"] and geometry["flatten_lighting"] is True
    assert geometry["raw_source"] == paper["first_asset"]
    assert client.post(f"{url}/detect-quad", json={"source": "raw"}).json() == detected
    assert client.post(f"{url}/detect-quad", json={"source": "active"}).json() != detected

    raw = client.get(f"{url}/preview?source=raw&max_width=240")
    active = client.get(f"{url}/preview?max_width=240")
    assert raw.status_code == active.status_code == 200
    for axis in ("width", "height"):
        assert float(raw.headers[f"X-Paper-{axis}-Pt"]) == pytest.approx(
            paper["first_asset"][f"{axis}_pt"], abs=0.0001,
        )
    with Image.open(BytesIO(raw.content)) as original, Image.open(BytesIO(active.content)) as cropped:
        assert original.size == (240, 180) and original.getpixel((0, 0)) == (56, 42, 28)
        assert cropped.width == 240 and cropped.height == pytest.approx(339, abs=1)
        assert cropped.getpixel((120, 140))[0] > 200
    restored = _paper(client.post(f"{url}/restore-raw", json={}))
    assert restored["geometry_mode"] == "flat"
    assert restored["first_asset"]["sha256"] == paper["first_asset"]["sha256"]
    assert restored["first_asset"]["geometry"]["raw_source"] is None
    assert client.get(f"{url}/preview?source=raw").content == client.get(f"{url}/preview").content


def test_electronic_scan_returns_report_and_synchronized_layout(client):
    """通过裁切接口生成扫描母版，校验扫描报告和推荐版式落盘。"""
    with Image.new("RGB", (620, 860), (239, 230, 211)) as photo:
        draw = ImageDraw.Draw(photo)
        for y in range(180, 760, 36):
            draw.line((85, y, 520, y), fill=(174, 44, 53), width=2)
        raw = _png(photo)
    paper = _paper(client.post("/api/papers", json={
        "name": "扫描稿纸", "size_mode": "a4_cover", "recommended_layout": {"header_height_pt": 30},
        "files": [_base64_file("paper.png", raw)],
    }))
    url = f"/api/papers/{paper['paper_id']}/rectify"
    request = {"quad": [[0.07, 0.08], [0.93, 0.08], [0.93, 0.92], [0.07, 0.92]],
               "mode": "electronic_scan", "bleach_strength": 0.8, "redraw_lines": True}
    for options in ({"mode": "flat"}, {"bleach_strength": True}, {"redraw_lines": "true"}, {"straighten_lines": 1}):
        assert client.post(url, json=request | options).status_code == 422
    response = client.post(url, json=request)
    scanned = _paper(response)
    assert scanned["geometry_mode"] == "electronic_scan"
    assert scanned["first_asset"]["filename"] == "electronic-scan.png"
    assert scanned["first_asset"]["geometry"]["bleach_strength"] == 0.8
    report = response.json()["scan_report"]
    assert report["lines_detected"] is True and report["line_count"] == 17
    assert 0 <= report["max_bow_px"] < 1.0 and 0 <= report["spacing_std_px"] < 1.0
    assert report["straightened"] and report["redrawn"] and report["auto_applied_layout"]
    assert report["recommended_layout"]["snap_to_lines"] is True
    assert report["recommended_layout"]["leading_pt"] == pytest.approx(36 * 841.8898 / 722, abs=0.1)
    assert report["reason"]
    assert scanned["recommended_layout"] == report["recommended_layout"] | {"header_height_pt": 30}
    assert client.get("/api/papers").json()["papers"] == [scanned]


@pytest.mark.parametrize(("fmt", "media_type"), [("pdf", "application/pdf"), ("png", "image/png")])
def test_blank_paper_download_headers_and_content(client, fmt, media_type):
    """下载有效的空白 PDF 和 PNG，并正确编码中文名与 ASCII 下载名。"""
    raw = _png(Image.new("RGB", (180, 240), (241, 233, 218)))
    paper = _paper(client.post("/api/papers", json={
        "name": '打印纸" / 表', "size_mode": "a4_contain", "files": [_base64_file("paper.png", raw)],
    }))
    paper_id = paper["paper_id"]
    root = f"/api/papers/{paper_id}"
    quad = [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]
    _paper(client.post(f"{root}/rectify", json={"quad": quad, "mode": "electronic_scan"}))
    response = client.get(f"{root}/blank?format={fmt}&dpi=300", headers={"Origin": _ORIGIN})
    assert response.status_code == 200 and response.headers["content-type"] == media_type
    fallback, utf8_name = response.headers["content-disposition"].split("; filename*=UTF-8''")
    assert fallback == f'attachment; filename="{paper_id}-blank.{fmt}"'
    assert unquote(utf8_name) == f"打印纸-表-blank.{fmt}"
    assert "Content-Disposition" in response.headers["access-control-expose-headers"]
    if fmt == "pdf":
        with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
            assert len(pdf) == 1
            page = pdf[0]
            assert (page.rect.width, page.rect.height) == pytest.approx((595.2756, 841.8898), abs=0.0001)
            assert page.get_pixmap(dpi=72).pixel(10, 10) == (255, 255, 255)
    else:
        with Image.open(BytesIO(response.content)) as png:
            assert png.format == "PNG" and png.size == (2480, 3508)
            assert png.getextrema() == ((255, 255),) * 3


def test_blank_paper_reports_missing_id_and_invalid_query(client):
    """缺失纸张返回 404，查询参数格式和范围错误返回 422。"""
    url = "/api/papers/absent/blank"
    assert client.get(url).status_code == 404
    for query in ("format=jpg", "slot=third", "index=-1", "index=32", "dpi=149", "dpi=301", "dpi=true", "dpi=150.5"):
        assert client.get(f"{url}?{query}").status_code == 422


def test_geometry_routes_report_missing_paper_slot_and_invalid_calibration(client):
    """错误状态区分纸张不存在、槽位缺失和四角或曲线无效。"""
    quad = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]
    paper = _paper(client.post("/api/papers", headers=_BINARY, params={"filename": "paper.png"},
                               content=_png(Image.new("RGB", (80, 100), "white"))))
    url = f"/api/papers/{paper['paper_id']}"
    for endpoint, body in (("detect-quad", {}), ("rectify", {"quad": quad}), ("restore-raw", {})):
        missing = client.post(f"/api/papers/absent/{endpoint}", json=body)
        assert missing.status_code == 404 and "absent" in missing.json()["detail"]
        invalid = client.post(f"{url}/{endpoint}", json=body | {"slot": "pool", "index": 12})
        assert invalid.status_code == 400 and "轮换池槽位索引" in invalid.json()["detail"]
    assert client.post(f"{url}/detect-quad", json={"slot": "continuation"}).status_code == 400
    assert client.post(f"{url}/restore-raw", json={}).status_code == 400
    reversed_quad = client.post(f"{url}/rectify", json={"quad": quad[::-1]})
    assert reversed_quad.status_code == 400 and "顺时针" in reversed_quad.json()["detail"]
    no_corners = client.patch(url, json={"slot_geometries": [{"curve_midpoints": [[0.5, 0.5]] * 4}]})
    assert no_corners.status_code == 400 and "须设置纸张四角" in no_corners.json()["detail"]
    assert client.get("/api/papers").json()["papers"] == [paper]


def test_paper_package_round_trip_and_zip_slip(client):
    """验证中文下载名、两种分享包导入和非法条目响应。"""
    name = "物理实验作业纸"
    original = _paper(client.post("/api/papers", headers=_BINARY, params={"filename": "paper.pdf", "name": name},
                                  content=_pdf(_B5)))
    paper_id = original["paper_id"]
    share = client.get(f"/api/papers/{paper_id}/export")
    assert share.status_code == 200 and share.headers["content-type"] == "application/zip"
    fallback, utf8_name = share.headers["content-disposition"].split("; filename*=UTF-8''", 1)
    assert fallback == f'attachment; filename="{paper_id}.inkpaper.zip"'
    assert unquote(utf8_name) == f"{name}.inkpaper.zip"
    binary = _paper(client.post("/api/papers/import", headers=_BINARY, content=share.content))
    encoded = _paper(client.post("/api/papers/import", json=_base64_file("分享.inkpaper.zip", share.content)))
    assert len({paper["paper_id"] for paper in (original, binary, encoded)}) == 3
    for imported in (binary, encoded):
        assert imported["name"] == original["name"]
        assert imported["fingerprint"] == original["fingerprint"]
        assert imported["first_asset"] == original["first_asset"]

    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("../outside.txt", b"invalid")
    rejected = client.post("/api/papers/import", content=output.getvalue(), headers=_BINARY)
    assert rejected.status_code == 400 and "非法条目路径" in rejected.json()["detail"]
    assert len(client.get("/api/papers").json()["papers"]) == 3


def test_custom_paper_freeform_cache_dimensions_and_exports(client):
    """验收 B5 排版、预览图层对齐、光照缓存失效及多页导出。"""
    paper = _paper(client.post("/api/papers", headers=_BINARY,
                               params={"filename": "b5.pdf", "add_paper_texture": False}, content=_pdf(_B5, shaded=True)))
    paper_id = paper["paper_id"]
    payload = {
        "markdown": "## One\n" + "Step\n" * 38, "body_font_id": "Vera.ttf", "math_font_id": "VeraIt.ttf",
        "realism": {"paper": "custom", "custom_paper_id": paper_id, "imaging": "none"}, "allow_draft": False,
    }
    preflight = client.post("/api/freeform/preflight", json=payload)
    assert preflight.status_code == 200 and preflight.json()["ok"]

    def render(request):
        """提交自由整页渲染并读取实际版式和缓存编号。"""
        response = client.post("/api/freeform/render", json=request)
        assert response.status_code == 200, response.text
        return response.json()

    original = render(payload)
    audit = original["audit"]
    assert (audit["layout"]["page_width_pt"], audit["layout"]["page_height_pt"]) == pytest.approx(_B5, abs=0.001)
    assert audit["custom_paper_name"] == paper["name"] and audit["custom_paper_fingerprint"] == paper["fingerprint"]
    assert preflight.json()["page_count"] == original["page_count"] == 2
    assert render(payload)["render_id"] == original["render_id"]
    for supplied, dimension, inferred, expected in (
        ("page_width_pt", _B5[0] * 0.8, "page_height_pt", _B5[1] * 0.8),
        ("page_height_pt", _B5[1] * 0.8, "page_width_pt", _B5[0] * 0.8),
    ):
        layout = render(payload | {"layout": {supplied: dimension}})["audit"]["layout"]
        assert layout[supplied] == dimension
        assert layout[inferred] == pytest.approx(expected, abs=0.001)

    def page_image(render_id, layer):
        """从实际预览路由读取指定图层的 PNG。"""
        return client.get(f"/api/freeform/renders/{render_id}/pages/1.png",
                          params={"dpi": 150, "layer": layer, "max_width": 640})

    vector = page_image(original["render_id"], "vector")
    realism = page_image(original["render_id"], "realism")
    assert vector.status_code == realism.status_code == 200
    with Image.open(BytesIO(vector.content)) as vector_image, Image.open(BytesIO(realism.content)) as realism_image:
        assert vector_image.size == realism_image.size == (640, 904)

    changed = _paper(client.patch(f"/api/papers/{paper_id}", json={"match_lighting_field": False}))
    updated = render(payload)
    assert updated["render_id"] != original["render_id"]
    assert updated["audit"]["custom_paper_fingerprint"] == changed["fingerprint"] != paper["fingerprint"]
    updated_realism = page_image(updated["render_id"], "realism")
    assert updated_realism.status_code == 200 and realism.content != updated_realism.content

    pdf = client.post("/api/freeform/export/pdf?dpi=96", json=payload)
    assert pdf.status_code == 200, pdf.text
    with pymupdf.open(stream=pdf.content, filetype="pdf") as document:
        assert len(document) == updated["page_count"]
        for page in document:
            assert (page.rect.width, page.rect.height) == pytest.approx(_B5, abs=0.001)
            assert page.get_images()
    png_zip = client.post("/api/freeform/export/png-zip?dpi=96", json=payload)
    assert png_zip.status_code == 200, png_zip.text
    with zipfile.ZipFile(BytesIO(png_zip.content)) as archive:
        assert archive.namelist() == ["page_01.png", "page_02.png"]
        for member in archive.namelist():
            with Image.open(BytesIO(archive.read(member))) as image:
                assert image.size == (688, 972)

    assert client.delete(f"/api/papers/{paper_id}").status_code == 200
    retained = page_image(updated["render_id"], "realism")
    assert retained.status_code == 200 and retained.content == updated_realism.content
    for endpoint in ("preflight", "render", "export/pdf", "export/png-zip"):
        response = client.post(f"/api/freeform/{endpoint}", json=payload)
        assert response.status_code == 404 and paper_id in response.json()["detail"]
    no_id = payload | {"realism": {"paper": "custom"}}
    response = client.post("/api/freeform/preflight", json=no_id)
    assert response.status_code == 400 and "custom_paper_id" in response.json()["detail"]


def test_freeform_scene_warp_uses_each_pool_slots_calibration(client):
    """自由整页渲染逐页使用各自的轮换底图与斜角曲边标定。"""
    size = (240, 320)
    quads = [[(0.06, 0.09), (0.47, 0.18), (0.48, 0.88), (0.04, 0.79)],
             [(0.5, 0.17), (0.94, 0.07), (0.97, 0.79), (0.54, 0.9)]]
    desk_colors = [(52, 38, 25), (31, 43, 65)]
    photos, patches = [], []
    for index, (quad, desk) in enumerate(zip(quads, desk_colors)):
        photo = Image.new("RGB", size, desk)
        ImageDraw.Draw(photo).polygon([(round(x * size[0]), round(y * size[1])) for x, y in quad], fill=(246, 239, 230))
        photos.append(_base64_file(f"scene-{index}.png", _png(photo)))
        midpoints = list(paper_geometry.default_curve_midpoints(quad))
        midpoints[0] = (midpoints[0][0], midpoints[0][1] - 0.02)
        patches.append({"slot": "pool", "index": index, "quad": quad, "curve_midpoints": midpoints})

    paper = _paper(client.post("/api/papers", json={"name": "场景轮换", "page_mode": "pool", "files": photos}))
    url = f"/api/papers/{paper['paper_id']}"
    calibrated = _paper(client.patch(url, json={"geometry_mode": "scene_warp", "slot_geometries": patches,
                                               "recommended_layout": {"snap_to_lines": True, "baseline_offset_pt": 1.5,
                                                                      "header_placement": "first_line"}}))
    assert calibrated["geometry_mode"] == "scene_warp" and calibrated["fingerprint"] != paper["fingerprint"]
    for asset, patch in zip(calibrated["pool_assets"], patches):
        for key in ("quad", "curve_midpoints"):
            assert asset["geometry"][key] == [list(point) for point in patch[key]]
    assert calibrated["recommended_layout"]["baseline_offset_pt"] == 1.5
    detected = client.post(f"{url}/detect-quad", json={"slot": "pool", "index": 1})
    assert detected.status_code == 200
    request = {"markdown": "## One\n" + "Step\n" * 14, "body_font_id": "Vera.ttf", "math_font_id": "VeraIt.ttf",
               "layout": {"page_width_pt": size[0], "page_height_pt": size[1]},
               "realism": {"paper": "custom", "custom_paper_id": paper["paper_id"], "imaging": "none"}}
    response = client.post("/api/freeform/render", json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["page_count"] >= 2 and result["audit"]["custom_paper_fingerprint"] == calibrated["fingerprint"]
    for index, desk in enumerate(desk_colors):
        raster = client.get(f"/api/freeform/renders/{result['render_id']}/pages/{index + 1}.png?dpi=72")
        assert raster.status_code == 200, raster.text
        with Image.open(BytesIO(raster.content)) as image:
            assert image.size == size and image.getpixel((0, 0)) == desk
            levels = np.asarray(image)[:, :, 0]
        # 识别纸面上的墨迹，确认两页分别落在左右不同位置。
        y, x = np.where((levels > 75) & (levels < 185))
        assert len(x) > 20 and y.min() > 15
        assert np.all((x < 120) if index == 0 else (x >= 120))

    edited = _paper(client.patch(url, json={"slot_geometries": [{"slot": "pool", "index": 0, "clear": True}]}))
    assert edited["pool_assets"][0].get("geometry") is None
    assert edited["pool_assets"][1] == calibrated["pool_assets"][1]
    refreshed = client.post("/api/freeform/render", json=request)
    assert refreshed.status_code == 200 and refreshed.json()["render_id"] != result["render_id"]


def test_freeform_lined_paper_preserves_first_page_margin_in_preview_and_exports(client):
    """用横线像素检查首页上边距同时传给预览、PDF 和 PNG 导出。"""
    request = {"markdown": "## One\n" + "Step\n" * 17, "body_font_id": "Vera.ttf", "math_font_id": "VeraIt.ttf",
               "layout": {"page_width_pt": 240, "page_height_pt": 320, "margin_top_pt": 28,
                          "first_page_margin_top_pt": 100},
               "realism": {"paper": "lined-paper", "imaging": "none"}}
    rendered = client.post("/api/freeform/render", json=request)
    assert rendered.status_code == 200, rendered.text
    result = rendered.json()
    assert result["page_count"] >= 2 and result["audit"]["layout"]["first_page_margin_top_pt"] == 100
    dpi = 96

    def check_lines(image, top_pt):
        """找出右侧无墨迹区域的第一条红线，核对它与页边距一致。"""
        pixels = np.asarray(image.convert("RGB")).astype(int)
        stripe = (pixels[:, 210:250, 0] - pixels[:, 210:250, 1]).mean(axis=1)
        assert np.flatnonzero(stripe > 20)[0] == pytest.approx(round((top_pt - 2) * dpi / 72), abs=1)

    for page_number, top in ((1, 100), (2, 28)):
        png = client.get(f"/api/freeform/renders/{result['render_id']}/pages/{page_number}.png?dpi={dpi}")
        assert png.status_code == 200, png.text
        with Image.open(BytesIO(png.content)) as image:
            check_lines(image, top)
    pdf = client.post(f"/api/freeform/export/pdf?dpi={dpi}", json=request)
    assert pdf.status_code == 200, pdf.text
    with pymupdf.open(stream=pdf.content, filetype="pdf") as document:
        for index, top in enumerate((100, 28)):
            pix = document[index].get_pixmap(dpi=dpi)
            check_lines(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), top)
    png_zip = client.post(f"/api/freeform/export/png-zip?dpi={dpi}", json=request)
    assert png_zip.status_code == 200, png_zip.text
    with zipfile.ZipFile(BytesIO(png_zip.content)) as archive:
        for index, top in enumerate((100, 28), start=1):
            with Image.open(BytesIO(archive.read(f"page_{index:02d}.png"))) as image:
                check_lines(image, top)


def test_freeform_preview_keeps_paper_snapshot_after_edit_and_asset_gc(client, tmp_path):
    original = _paper(client.post("/api/papers", headers=_BINARY,
                                  params={"filename": "b5.pdf", "add_paper_texture": False},
                                  content=_pdf(_B5, shaded=True)))
    paper_id = original["paper_id"]
    payload = {
        "markdown": "## One\nStep", "body_font_id": "Vera.ttf", "math_font_id": "VeraIt.ttf",
        "realism": {"paper": "custom", "custom_paper_id": paper_id, "imaging": "none"},
    }

    def render_page_url():
        response = client.post("/api/freeform/render", json=payload)
        assert response.status_code == 200, response.text
        return f"/api/freeform/renders/{response.json()['render_id']}/pages/1.png?dpi=72"

    original_url = render_page_url()
    before = client.get(original_url)
    assert before.status_code == 200, before.text
    with Image.open(BytesIO(before.content)) as image:
        assert image.size == (516, 729)

    paper_url = f"/api/papers/{paper_id}"
    changed = _paper(client.patch(paper_url, json={"size_mode": "a4_contain", "match_lighting_field": False}))
    assert changed["size_mode"] == "a4_contain" and not changed["match_lighting_field"]
    after_edit = client.get(original_url)
    assert after_edit.status_code == 200 and after_edit.content == before.content
    updated_url = render_page_url()
    assert updated_url != original_url
    updated = client.get(updated_url)
    assert updated.status_code == 200, updated.text
    with Image.open(BytesIO(updated.content)) as image:
        assert image.size == (596, 842)

    _paper(client.patch(paper_url, json={"first_file": _base64_file("replacement.pdf", _pdf((500, 600)))}))
    original_asset = tmp_path / "data" / "papers" / "assets" / f"{original['first_asset']['sha256']}.pdf"
    assert not original_asset.exists()
    after_gc = client.get(original_url)
    assert after_gc.status_code == 200 and after_gc.content == before.content


def test_project_opens_after_custom_paper_is_deleted(client, tmp_path):
    """纸张删除后仍可读取工程，并保留磁盘上的原有引用。"""
    paper = _paper(client.post("/api/papers", headers=_BINARY, params={"filename": "paper.pdf"}, content=_pdf(_B5)))
    paper_id = paper["paper_id"]
    saved = client.post("/api/projects", json={
        "project_id": "paper-project", "mode": "freeform", "body_font_id": "Vera.ttf",
        "freeform": {"markdown": "Hello", "realism": {"paper": "custom", "custom_paper_id": paper_id}},
    })
    assert saved.status_code == 200, saved.text
    url = "/api/projects/paper-project"
    before = client.get(url)
    assert before.status_code == 200 and before.json() == saved.json()
    project_file, = (tmp_path / "data" / "projects").glob("*.inkdraft.json")
    original_bytes = project_file.read_bytes()

    assert client.delete(f"/api/papers/{paper_id}").status_code == 200
    reopened = client.get(url)
    assert reopened.status_code == 200
    assert reopened.json() == {
        **before.json(), "warnings": [f"工程引用的自定义纸张「{paper_id}」已删除，可改选其他纸张或重新导入 .inkpaper.zip"],
    }
    assert project_file.read_bytes() == original_bytes


def test_random_pool_first_page_size_matches_seed(client):
    """随机不重复轮换池在相同 seed 下预检、渲染与导出纸幅严格一致。"""
    wide = _png(Image.new("RGB", (600, 800), (244, 240, 232)))
    tall = _png(Image.new("RGB", (700, 1050), (242, 238, 228)))
    paper = _paper(client.post(
        "/api/papers",
        json={
            "name": "随机宽窄池",
            "page_mode": "pool",
            "pool_order": "random_no_repeat",
            "size_mode": "match_source",
            "files": [_base64_file("w.png", wide), _base64_file("t.png", tall)],
        },
    ))
    paper_id = paper["paper_id"]
    for seed in range(100, 112):
        payload = {
            "markdown": "## One\nStep",
            "body_font_id": "Vera.ttf",
            "math_font_id": "VeraIt.ttf",
            "options": {"seed": seed},
            "realism": {"paper": "custom", "custom_paper_id": paper_id},
        }
        res = client.post("/api/freeform/render", json=payload)
        assert res.status_code == 200, res.text
        layout = res.json()["audit"]["layout"]
        render_id = res.json()["render_id"]
        png = client.get(f"/api/freeform/renders/{render_id}/pages/1.png", params={"dpi": 72})
        assert png.status_code == 200
        with Image.open(BytesIO(png.content)) as im:
            assert im.size == pytest.approx((layout["page_width_pt"], layout["page_height_pt"]), abs=1.0)
