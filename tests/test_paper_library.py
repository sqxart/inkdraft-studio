"""验证纸张库、扫描处理、分享包隐私边界和空白打印导出。"""

from __future__ import annotations

import json
import ntpath
import stat
import struct
import zipfile
import zlib
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational
from pydantic import ValidationError

from inkdraft_core import packet_consumer, paper_geometry, paper_library as papers, paper_realism, paper_scan, project_store
from inkdraft_core.schemas import FreeformLayoutOptions, PaperRealismOptions


def _image(fmt: str = "PNG", size: tuple[int, int] = (100, 150), shade: int = 225, **options) -> bytes:
    """在内存中构造可区分的图片底图。"""
    out = BytesIO()
    with Image.new("RGB", size, (shade, shade, shade)) as image:
        image.save(out, format=fmt, **options)
    return out.getvalue()


def _pdf(*sizes: tuple[float, float]) -> bytes:
    """构造具有指定页数和幅面的空白 PDF。"""
    with pymupdf.open() as doc:
        for width, height in sizes:
            doc.new_page(width=width, height=height)
        return doc.tobytes()


def _zip(entries) -> bytes:
    """将指定条目写入内存 ZIP，方便替换清单或构造异常条目。"""
    out = BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in entries:
            archive.writestr(name, raw)
    return out.getvalue()


def test_uniform_png_preserves_original_asset(tmp_path: Path) -> None:
    """单图默认为同底图模式，索引和资产可从磁盘重新读取。"""
    raw = _image()
    profile = papers.create_paper(name="  实验稿纸  ", files=[("实验.png", raw)], data_dir=tmp_path)
    assert profile.name == "实验稿纸"
    assert profile.page_mode == "uniform" and not profile.add_paper_texture
    asset = papers.resolve_paper_page_asset(profile, 3)
    assert (asset.ext, asset.source_kind, asset.pixel_width, asset.pixel_height) == (".png", "image", 100, 150)
    assert papers.load_paper_asset_bytes(asset, tmp_path) == raw
    assert papers.get_paper(profile.paper_id, tmp_path) == profile
    assert papers.list_papers(tmp_path) == [profile]
    stored = json.loads((tmp_path / "papers/index.json").read_bytes())
    assert stored == {"schema": "inkdraft/paper-index", "schema_version": "1.0", "papers": [profile.model_dump()]}


def test_v1_index_and_package_preserve_assets_and_layout(tmp_path: Path) -> None:
    """不含几何或贴线字段的 V1 索引和旧分享包仍可读取。"""
    raw = _image()
    asset = papers.inspect_asset_bytes(raw, "旧纸张.png").model_dump(exclude={"geometry"})
    row = {
        "paper_id": "old-v1", "name": "旧纸张", "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z", "first_asset": asset,
        "recommended_layout": {"leading_pt": 22, "first_page_margin_top_pt": 85},
    }
    directory = papers.get_papers_dir(tmp_path / "old")
    member = f"assets/{asset['sha256']}.png"
    (directory / member).write_bytes(raw)
    (directory / "index.json").write_text(json.dumps({
        "schema": "inkdraft/paper-index", "schema_version": "1.0", "papers": [row],
    }), encoding="utf-8")
    loaded = papers.get_paper("old-v1", tmp_path / "old")
    assert loaded.geometry_mode == "flat" and loaded.first_asset.geometry is None
    assert loaded.recommended_layout.leading_pt == 22 and loaded.recommended_layout.first_page_margin_top_pt == 85
    assert loaded.recommended_layout.snap_to_lines is None
    assert loaded.recommended_layout.baseline_offset_pt is None and loaded.recommended_layout.header_placement is None
    assert papers.load_paper_asset_bytes(loaded.first_asset, tmp_path / "old") == raw
    manifest = {"schema": "inkdraft/paper-package", "schema_version": "1.0", "exported_at": row["updated_at"],
                "profile": row, "assets": [{"sha256": asset["sha256"], "ext": ".png"}]}
    package = _zip([("manifest.json", json.dumps(manifest).encode("utf-8")), (member, raw)])
    assert papers.import_paper_package(package, tmp_path / "restored") == loaded


def test_rectify_recrop_and_restore_preserve_original_bytes(tmp_path: Path) -> None:
    """识别并裁除桌边，多次拉直始终读取原图，恢复后回收拉直母版。"""
    quad = [(0.18, 0.18), (0.82, 0.13), (0.77, 0.86), (0.22, 0.9)]
    size = (640, 480)
    output = BytesIO()
    with Image.new("RGB", size, (61, 40, 25)) as photo:
        ImageDraw.Draw(photo).polygon([(round(x * size[0]), round(y * size[1])) for x, y in quad], fill=(245, 240, 229))
        photo.save(output, format="PNG")
    raw = output.getvalue()
    initial = papers.create_paper(name="拉直用纸", files=[("private-desk.png", raw)], data_dir=tmp_path)
    paper_id = initial.paper_id
    detected = papers.detect_paper_slot_quad(paper_id, data_dir=tmp_path)
    for point, expected in zip(detected, quad):
        assert point == pytest.approx(expected, abs=0.035)

    first = papers.rectify_paper_slot(paper_id, quad, data_dir=tmp_path)
    first_asset = first.first_asset
    assert first.geometry_mode == "rectified" and first_asset.geometry.quad == quad
    assert first_asset.geometry.raw_source.model_dump() == initial.first_asset.model_dump()
    with Image.open(BytesIO(papers.load_paper_asset_bytes(first_asset, tmp_path))) as rectified:
        assert rectified.width < size[0] and rectified.height < size[1]
        assert rectified.getpixel((0, 0))[0] > 180
        assert rectified.getpixel((30, 30)) == (245, 240, 229)
    assert papers.detect_paper_slot_quad(paper_id, data_dir=tmp_path) == detected
    assert papers.detect_paper_slot_quad(paper_id, source="active", data_dir=tmp_path) != detected

    narrower_quad = [(0.28, 0.25), (0.70, 0.25), (0.70, 0.74), (0.28, 0.74)]
    for current_quad in (narrower_quad, quad, narrower_quad):
        updated = papers.rectify_paper_slot(paper_id, current_quad, data_dir=tmp_path)
        asset = updated.first_asset
        assert asset.geometry.raw_source == first_asset.geometry.raw_source
        with Image.open(BytesIO(raw)) as image, paper_geometry.rectify_paper_image(image, current_quad) as expected:
            with Image.open(BytesIO(papers.load_paper_asset_bytes(asset, tmp_path))) as result:
                assert result.size == expected.size and result.tobytes() == expected.tobytes()
        assets = tmp_path / "papers/assets"
        assert {p.stem for p in assets.iterdir()} == {initial.first_asset.sha256, asset.sha256}

    restored = papers.restore_paper_slot_raw(paper_id, data_dir=tmp_path)
    assert restored.geometry_mode == "flat" and restored.first_asset.geometry.raw_source is None
    assert restored.first_asset.geometry.quad == narrower_quad
    assert papers.load_paper_asset_bytes(restored.first_asset, tmp_path) == raw
    assert {p.stem for p in assets.iterdir()} == {initial.first_asset.sha256}
    with pytest.raises(ValueError, match="没有可恢复"):
        papers.restore_paper_slot_raw(paper_id, data_dir=tmp_path)


def test_rectified_package_omits_original_bytes_metadata_and_quad(tmp_path: Path) -> None:
    """分享包只写脱敏后的拉直母版，重新导入后可读取。"""
    source = tmp_path / "source"
    raw = _image(size=(640, 480))
    original = papers.create_paper(name="分享用纸", files=[("private-desk.png", raw)], data_dir=source)
    quad = [(0.15, 0.15), (0.8, 0.15), (0.8, 0.8), (0.15, 0.8)]
    profile = papers.rectify_paper_slot(original.paper_id, quad, flatten_lighting=True, data_dir=source)
    _, package = papers.export_paper_package(profile.paper_id, source)
    active = papers.load_paper_asset_bytes(profile.first_asset, source)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        manifest = archive.read("manifest.json").decode("utf-8")
        for private in ("raw_source", "quad", original.first_asset.filename, original.first_asset.sha256):
            assert private not in manifest
        members = [name for name in archive.namelist() if name.startswith("assets/")]
        assert [archive.read(name) for name in members] == [active] and raw != active
    destination = tmp_path / "destination"
    imported = papers.import_paper_package(package, destination)
    assert imported.geometry_mode == "rectified" and imported.first_asset.geometry is None
    assert papers.load_paper_asset_bytes(imported.first_asset, destination) == active

    # 替换底图后，原图和母版都失去本地引用。
    replacement = papers.update_paper(profile.paper_id, first_file=("new.png", _image()), data_dir=source)
    assert replacement.first_asset.geometry is None
    assert {p.stem for p in (source / "papers/assets").iterdir()} == {replacement.first_asset.sha256}


def test_rectified_export_rejects_shared_raw_bytes(tmp_path: Path) -> None:
    """同一 PDF 的续页使用完整源文件时，禁止通过续页夹带原图字节。"""
    raw = _pdf((400, 500), (450, 520))
    profile = papers.create_paper(name="两页试卷", files=[("private.pdf", raw)], data_dir=tmp_path)
    quad = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
    papers.rectify_paper_slot(profile.paper_id, quad, data_dir=tmp_path)
    with pytest.raises(ValueError, match="激活槽位仍使用未裁切原图"):
        papers.export_paper_package(profile.paper_id, tmp_path)
    papers.rectify_paper_slot(profile.paper_id, quad, slot="continuation", data_dir=tmp_path)
    _, package = papers.export_paper_package(profile.paper_id, tmp_path)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        assert all(archive.read(name) != raw for name in archive.namelist())
    restored = papers.restore_paper_slot_raw(profile.paper_id, slot="continuation", data_dir=tmp_path)
    assert restored.geometry_mode == "rectified" and restored.continuation_asset.page_index == 2
    assert papers.load_paper_asset_bytes(restored.continuation_asset, tmp_path) == raw
    assert papers.delete_paper(profile.paper_id, tmp_path)
    assert list((tmp_path / "papers/assets").iterdir()) == []


def test_scene_pool_geometry_roundtrip_and_reject_raw_reference(tmp_path: Path) -> None:
    """轮换池的四角与曲边独立往返，指纹只受可渲染字段影响。"""
    profile = papers.create_paper(name="场景轮换", page_mode="pool", data_dir=tmp_path,
                                  files=[("scene-a.png", _image(shade=230)), ("scene-b.png", _image(shade=190))])
    quads = [[(0.1, 0.12), (0.82, 0.2), (0.85, 0.84), (0.12, 0.91)],
             [(0.23, 0.22), (0.93, 0.1), (0.8, 0.91), (0.22, 0.88)]]
    patches = []
    for index, quad in enumerate(quads):
        midpoints = list(paper_geometry.default_curve_midpoints(quad))
        midpoints[0] = (midpoints[0][0], midpoints[0][1] - 0.03)
        patches.append(dict(slot="pool", index=index, quad=quad, curve_midpoints=midpoints))
    calibrated = papers.update_paper(profile.paper_id, geometry_mode="scene_warp", slot_geometries=patches,
                                    data_dir=tmp_path)
    fingerprint = papers.compute_paper_fingerprint(calibrated)
    assert fingerprint != papers.compute_paper_fingerprint(profile)
    for patch, asset in zip(patches, calibrated.pool_assets):
        assert asset.geometry.quad == patch["quad"] and asset.geometry.curve_midpoints == patch["curve_midpoints"]
    fake_local = calibrated.model_copy(deep=True)
    fake_local.pool_assets[0].geometry.raw_source = papers.RawSourceRef.model_validate(profile.pool_assets[1].model_dump())
    assert papers.compute_paper_fingerprint(fake_local) == fingerprint
    fake_local.pool_assets[0].geometry.flatten_lighting = True
    assert papers.compute_paper_fingerprint(fake_local) != fingerprint
    _, package = papers.export_paper_package(profile.paper_id, tmp_path)
    imported = papers.import_paper_package(package, tmp_path / "imported")
    assert imported.pool_assets == calibrated.pool_assets
    assert papers.compute_paper_fingerprint(imported) == fingerprint
    with zipfile.ZipFile(BytesIO(package)) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(contents["manifest.json"])
    geometry = manifest["profile"]["pool_assets"][1]["geometry"]
    assert "raw_source" not in geometry
    for value in (fake_local.pool_assets[0].geometry.raw_source.model_dump(), None, {"malformed": True}):
        geometry["raw_source"] = value
        contents["manifest.json"] = json.dumps(manifest).encode("utf-8")
        with pytest.raises(ValueError, match="纸张分享包不得包含未裁切原图引用"):
            papers.import_paper_package(_zip(contents.items()), tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_jpeg_orientation_and_dpi(tmp_path: Path) -> None:
    """JPEG 保留原始字节，并按 EXIF 转向交换像素边长和对应 DPI。"""
    exif = Image.Exif()
    exif[274] = 6
    raw = _image("JPEG", (1200, 900), exif=exif, dpi=(144, 120))
    profile = papers.create_paper(name="扫描件", files=[("scan.jpeg", raw)], data_dir=tmp_path)
    asset = profile.first_asset
    assert asset.ext == ".jpg" and asset.filename == "scan.jpeg"
    assert (asset.pixel_width, asset.pixel_height) == (900, 1200)
    assert papers.resolve_paper_page_size_pt(profile) == pytest.approx((540, 600))
    assert papers.load_paper_asset_bytes(asset, tmp_path) == raw


@pytest.mark.parametrize("fmt,ext", [("WEBP", ".webp"), ("BMP", ".bmp")])
def test_image_format_comes_from_decoded_bytes(fmt: str, ext: str, tmp_path: Path) -> None:
    """支持的解码格式决定资产扩展名，原始显示名随配置保留。"""
    profile = papers.create_paper(name="图像纸张", files=[("scan", _image(fmt))], data_dir=tmp_path)
    assert profile.first_asset.ext == ext and profile.first_asset.filename == "scan"


def test_b5_pdf_and_a4_modes(tmp_path: Path) -> None:
    """单页 PDF 默认添加纹理，并可在真实 B5 幅面和两种 A4 模式间切换。"""
    profile = papers.create_paper(name="B5", files=[("b5.pdf", _pdf((515.9, 728.5)))], data_dir=tmp_path)
    assert profile.page_mode == "uniform" and profile.add_paper_texture
    assert profile.first_asset.page_count == profile.first_asset.page_index == 1
    assert papers.resolve_paper_page_size_pt(profile) == pytest.approx((515.9, 728.5), abs=0.001)
    for mode in ("a4_contain", "a4_cover"):
        updated = papers.update_paper(profile.paper_id, size_mode=mode, data_dir=tmp_path)
        assert papers.resolve_paper_page_size_pt(updated) == (papers.A4_WIDTH_PT, papers.A4_HEIGHT_PT)


def test_two_page_pdf_resolves_distinct_source_pages(tmp_path: Path) -> None:
    """两页 PDF 自动映射首页和续页，底图文件只保存一份。"""
    raw = _pdf((510, 700), (550, 750))
    profile = papers.create_paper(name="双页纸", files=[("two.pdf", raw)], data_dir=tmp_path)
    assert profile.page_mode == "first_and_continuation"
    first, continuation = [papers.resolve_paper_page_asset(profile, page) for page in (1, 2)]
    assert first.sha256 == continuation.sha256 and first.page_count == continuation.page_count == 2
    assert (first.page_index, continuation.page_index) == (1, 2)
    assert papers.resolve_paper_page_asset(profile, 50) == continuation
    assert papers.resolve_paper_page_size_pt(profile, 2) == (550, 750)
    assert len(list((tmp_path / "papers/assets").iterdir())) == 1
    _, package = papers.export_paper_package(profile.paper_id, tmp_path)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        assert len(archive.namelist()) == 2
    assert papers.import_paper_package(package, tmp_path / "blank") == profile


def test_pdf_page_limits_and_pool_expansion(tmp_path: Path) -> None:
    """纸张库接受 500 页源 PDF，轮换池最多展开前 32 页。"""
    raw = _pdf(*([(200, 300)] * 500))
    profile = papers.create_paper(name="多页纸", files=[("pool.pdf", raw)], page_mode="pool", data_dir=tmp_path)
    assert [asset.page_index for asset in profile.pool_assets] == list(range(1, 33))
    assert all(asset.page_count == 500 for asset in profile.pool_assets)
    assert papers.inspect_asset_bytes(raw, "pool.pdf", pdf_page=500).page_index == 500
    with pytest.raises(ValueError, match="页码"):
        papers.inspect_asset_bytes(raw, "pool.pdf", pdf_page=501)
    with pytest.raises(ValueError, match="500"):
        papers.inspect_asset_bytes(_pdf(*([(200, 300)] * 501)), "large.pdf")


def test_pool_order_is_cyclic_or_deterministic_without_adjacent_repeats(tmp_path: Path) -> None:
    """三张图片自动组成轮换池，顺序轮换和随机轮换各自遵循页序规则。"""
    files = [(f"{index}.png", _image(shade=200 + index)) for index in range(3)]
    profile = papers.create_paper(name="轮换纸", files=files, data_dir=tmp_path)
    assert profile.page_mode == "pool"
    assert [papers.resolve_paper_page_asset(profile, page) for page in range(1, 10)] == profile.pool_assets * 3
    randomized = papers.update_paper(profile.paper_id, pool_order="random_no_repeat", data_dir=tmp_path)
    sequence = [papers.resolve_paper_page_asset(randomized, page, seed=42) for page in range(1, 80)]
    assert all(left != right for left, right in zip(sequence, sequence[1:]))
    stored = papers.get_paper(profile.paper_id, tmp_path)
    assert [papers.resolve_paper_page_asset(stored, page, seed=42) for page in range(79, 0, -1)] == sequence[::-1]
    assert [papers.resolve_paper_page_asset(stored, page, seed=43) for page in range(1, 80)] != sequence
    single = papers.update_paper(profile.paper_id, pool_files=files[:1], data_dir=tmp_path)
    assert papers.resolve_paper_page_asset(single, 2) == single.pool_assets[0]
    with pytest.raises(ValueError, match="页码"):
        papers.resolve_paper_page_asset(profile, 0)


@pytest.mark.parametrize("paper_id", ["../evil", "CON", "NUL", "LPT9.txt", "a..b", "a" * 65])
def test_rejects_unsafe_ids(paper_id: str, tmp_path: Path) -> None:
    """创建和查询均拒绝路径穿越、设备名和超长编号。"""
    with pytest.raises(ValueError, match="paper_id"):
        papers.create_paper(name="路径校验", files=[("a.png", _image())], paper_id=paper_id, data_dir=tmp_path)
    with pytest.raises(ValueError, match="paper_id"):
        papers.get_paper(paper_id, tmp_path)
    assert not (tmp_path / "papers").exists()


@pytest.mark.parametrize("filename,raw", [
    ("fake.png", b"not an image"), ("fake.pdf", b"not a PDF"), ("broken.pdf", b"%PDF-1.7\nnot a PDF"),
    ("broken.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"), ("unsupported.png", b"GIF89a"),
])
def test_rejects_fake_or_damaged_assets(filename: str, raw: bytes, tmp_path: Path) -> None:
    """伪造扩展名和损坏文件头不能进入索引。"""
    with pytest.raises(ValueError):
        papers.create_paper(name="无效纸张", files=[(filename, raw)], data_dir=tmp_path)
    assert not (tmp_path / "papers").exists()


def test_rejects_large_png_before_decoding(tmp_path: Path) -> None:
    """带合法 IHDR 校验码的过大 PNG 在解码像素前被拦截（资产校验限 4000 万，上传入口限 2.2 亿）。"""
    base = _image()

    def fake_png(w: int, h: int) -> bytes:
        ihdr = b"IHDR" + struct.pack(">II", w, h) + base[24:29]
        return base[:12] + ihdr + struct.pack(">I", zlib.crc32(ihdr)) + base[33:]

    with pytest.raises(ValueError, match="4000 万"):
        papers.inspect_asset_bytes(fake_png(10_000, 5_000), "large.png")

    with pytest.raises(ValueError, match="2.2 亿"):
        papers.create_paper(name="超大图", files=[("large.png", fake_png(20_000, 12_000))], data_dir=tmp_path)


def test_updates_slots_with_mode_changes_and_collects_only_unused_assets(tmp_path: Path) -> None:
    """更新、换页和删除时，仍被引用的原始字节继续可读。"""
    original, new = ("original.png", _image()), ("new.png", _image(shade=220))
    profile = papers.create_paper(name="原稿纸", files=[original], data_dir=tmp_path)
    paper_id = profile.paper_id
    shared = papers.create_paper(name="共享纸", files=[original], data_dir=tmp_path)
    renamed = papers.update_paper(paper_id, name="改名稿纸", data_dir=tmp_path)
    assert papers.compute_paper_fingerprint(renamed) == papers.compute_paper_fingerprint(profile)
    assert papers.list_papers(tmp_path)[0] == renamed
    updated = papers.update_paper(paper_id, recommended_layout={"margin_top_pt": 70},
                                  page_mode="first_and_continuation", data_dir=tmp_path)
    assert updated.first_asset == updated.continuation_asset
    assert papers.compute_paper_fingerprint(updated) != papers.compute_paper_fingerprint(profile)
    updated = papers.update_paper(paper_id, continuation_file=new,
                                  recommended_layout={"margin_right_pt": 52}, data_dir=tmp_path)
    assert updated.recommended_layout.margin_top_pt == 70 and updated.recommended_layout.margin_right_pt == 52
    pooled = papers.update_paper(paper_id, page_mode="pool", data_dir=tmp_path)
    assert pooled.pool_assets == [updated.first_asset, updated.continuation_asset]
    one = papers.update_paper(paper_id, page_mode="uniform", data_dir=tmp_path)
    assert one.first_asset == profile.first_asset
    with pytest.raises(FileNotFoundError):
        papers.load_paper_asset_bytes(updated.continuation_asset, tmp_path)
    assert papers.delete_paper(paper_id, tmp_path)
    assert papers.load_paper_asset_bytes(shared.first_asset, tmp_path) == original[1]
    assert not papers.delete_paper(paper_id, tmp_path)
    assert papers.delete_paper(shared.paper_id, tmp_path)
    assert list((tmp_path / "papers/assets").iterdir()) == []
    with pytest.raises(FileNotFoundError):
        papers.get_paper(paper_id, tmp_path)


def test_update_uniform_pdf_selects_second_page(tmp_path: Path) -> None:
    """单一 PDF 从同底图切换到首页和续页时自动使用源文件第二页。"""
    raw = _pdf((500, 700), (510, 710))
    profile = papers.create_paper(name="两页同底图", files=[("two.pdf", raw)], page_mode="uniform", data_dir=tmp_path)
    updated = papers.update_paper(profile.paper_id, page_mode="first_and_continuation", data_dir=tmp_path)
    assert updated.continuation_asset.page_index == 2
    assert papers.resolve_paper_page_size_pt(updated, 2) == (510, 710)


def test_capacity_and_index_write_failure_leave_existing_library_intact(tmp_path: Path, monkeypatch) -> None:
    """容量拒绝和写盘失败均保留原索引，且不会留下新增孤立资产。"""
    profile = papers.create_paper(name="已有纸张", files=[("one.png", _image())], data_dir=tmp_path)
    files = [("two.png", _image(shade=221))]
    with monkeypatch.context() as patch:
        patch.setattr(papers, "MAX_PAPER_COUNT", 1)
        with pytest.raises(ValueError, match="最多"):
            papers.create_paper(name="超出容量", files=files, data_dir=tmp_path)

    write_bytes = papers._atomic_write_bytes

    def fail_write(path, data) -> None:
        """模拟索引原子写入时发生的文件系统错误。"""
        if path.name == "index.json":
            raise OSError("模拟索引写入失败")
        write_bytes(path, data)

    monkeypatch.setattr(papers, "_atomic_write_bytes", fail_write)
    with pytest.raises(OSError, match="模拟索引写入失败"):
        papers.update_paper(profile.paper_id, first_file=files[0], data_dir=tmp_path)
    assert papers.list_papers(tmp_path) == [profile]
    assert len(list((tmp_path / "papers/assets").iterdir())) == 1


def test_package_roundtrip_and_id_collision(tmp_path: Path) -> None:
    """分享包完整恢复元数据和原图，重复导入生成安全且唯一的短编号。"""
    raw = _image()
    profile = papers.create_paper(name="CON", paper_id="x" * 64, files=[("底图.png", raw)],
                                  size_mode="a4_cover", match_lighting_field=False,
                                  recommended_layout={"first_page_margin_top_pt": 95}, data_dir=tmp_path)
    filename, package = papers.export_paper_package(profile.paper_id, tmp_path)
    assert filename == "paper-CON.inkpaper.zip"
    for index in (1, 2):
        copied = papers.import_paper_package(package, tmp_path)
        assert len(copied.paper_id) == 64 and copied.paper_id.endswith(f"-import-{index}")
        assert copied.model_copy(update={"paper_id": profile.paper_id}) == profile
    assert papers.get_paper(profile.paper_id, tmp_path) == profile
    assert len(list((tmp_path / "papers/assets").iterdir())) == 1
    blank = tmp_path / "blank"
    recovered = papers.import_paper_package(package, blank)
    assert recovered == profile
    assert papers.load_paper_asset_bytes(recovered.first_asset, blank) == raw


def test_import_collision_with_existing_suffix_at_id_limit(tmp_path: Path) -> None:
    paper_id = "a" * 55 + "-import-1"
    original = papers.create_paper(name="分享用纸", paper_id=paper_id, files=[("paper.png", _image())], data_dir=tmp_path)
    _, package = papers.export_paper_package(paper_id, tmp_path)
    current = papers.update_paper(paper_id, name="本地修改", data_dir=tmp_path)

    imported_ids = set()
    for index in (2, 3):
        imported = papers.import_paper_package(package, tmp_path)
        assert imported.paper_id == "a" * 55 + f"-import-{index}"
        assert len(papers.validate_paper_id(imported.paper_id)) <= 64
        assert imported.model_copy(update={"paper_id": paper_id}) == original
        assert papers.get_paper(paper_id, tmp_path) == current
        imported_ids.add(imported.paper_id)
    assert {profile.paper_id for profile in papers.list_papers(tmp_path)} == imported_ids | {paper_id}


@pytest.mark.parametrize("name", ["COM\u00b9", "LPT\u00b2"])
def test_export_avoids_windows_superscript_device_names(tmp_path: Path, name: str) -> None:
    profile = papers.create_paper(name=name, files=[("paper.png", _image())], data_dir=tmp_path)
    filename, _ = papers.export_paper_package(profile.paper_id, tmp_path)
    assert filename == f"paper-{name}.inkpaper.zip"
    if hasattr(ntpath, "isreserved"):
        assert not ntpath.isreserved(filename)


def test_package_manifest_rejects_unpaired_surrogate(tmp_path: Path) -> None:
    source = tmp_path / "source"
    profile = papers.create_paper(name="分享用纸", files=[("paper.png", _image())], data_dir=source)
    _, package = papers.export_paper_package(profile.paper_id, source)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    payload = json.loads(contents["manifest.json"])
    payload["profile"]["name"] = "\ud800"
    contents["manifest.json"] = json.dumps(payload).encode("utf-8")

    destination = tmp_path / "destination"
    with pytest.raises(ValueError, match="manifest.json.*UTF-8") as error:
        papers.import_paper_package(_zip(contents.items()), destination)
    assert isinstance(error.value.__cause__, ValidationError)
    assert error.value.__cause__.errors()[0]["type"] == "json_invalid"
    assert not destination.exists()


@pytest.mark.parametrize("name", ["../../evil.txt", "assets\\evil.png", "C:" + "/evil.txt", "/evil.txt", "asset-link"])
def test_rejects_unsafe_zip_entries(name: str, tmp_path: Path) -> None:
    """拒绝跨目录条目、绝对路径和 ZIP 符号链接。"""
    entry = zipfile.ZipInfo(name)
    entry.filename = name
    if name == "asset-link":
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    package = _zip([(entry, b"invalid")])
    with pytest.raises(ValueError, match="路径或符号链接"):
        papers.import_paper_package(package, tmp_path)
    assert not (tmp_path / "papers").exists()


def test_rejects_zip_entry_and_declared_size_limits(tmp_path: Path, monkeypatch) -> None:
    """条目数和声明的解压体积超限会在解析清单前被拒绝。"""
    entries = [(str(index), b"") for index in range(papers.MAX_PACKAGE_ENTRIES + 1)]
    with pytest.raises(ValueError, match="条目数"):
        papers.import_paper_package(_zip(entries), tmp_path)
    monkeypatch.setattr(papers, "MAX_PACKAGE_UNCOMPRESSED_BYTES", 8192)
    bomb = _zip([("manifest.json", b"0" * 16_384)])
    assert len(bomb) < papers.MAX_PACKAGE_UNCOMPRESSED_BYTES
    with pytest.raises(ValueError, match="声明的解压大小"):
        papers.import_paper_package(bomb, tmp_path)


def test_rejects_zip_with_falsified_uncompressed_size(tmp_path: Path, monkeypatch) -> None:
    """真实解压超过预算时，即使 ZIP 目录伪报小尺寸也会中止。"""
    monkeypatch.setattr(papers, "MAX_PACKAGE_UNCOMPRESSED_BYTES", 8192)
    package = bytearray(_zip([("manifest.json", b"0" * 24_576)]))
    central = package.index(b"PK\x01\x02")
    struct.pack_into("<I", package, 22, 1)
    struct.pack_into("<I", package, central + 24, 1)
    with pytest.raises(ValueError, match="实际解压大小"):
        papers.import_paper_package(bytes(package), tmp_path)


@pytest.mark.parametrize("tamper", ["digest", "secret", "page_metadata"])
def test_rejects_tampered_share_package(tamper: str, tmp_path: Path) -> None:
    """资产摘要、敏感字段和虚报元数据均在写入纸张库前校验。"""
    source = tmp_path / "source"
    profile = papers.create_paper(name="原始纸张", files=[("scan.png", _image())], data_dir=source)
    _, package = papers.export_paper_package(profile.paper_id, source)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    payload = json.loads(contents["manifest.json"])
    if tamper == "digest":
        asset_name = next(name for name in contents if name.startswith("assets/"))
        contents[asset_name] = _image(shade=100)
        message = "SHA-256"
    elif tamper == "secret":
        payload["profile"]["api_key"] = "plain"
        message = "敏感字段"
    else:
        payload["profile"]["first_asset"]["width_pt"] += 1
        message = "与清单不一致"
    contents["manifest.json"] = json.dumps(payload).encode("utf-8")
    destination = tmp_path / "destination"
    with pytest.raises(ValueError, match=message):
        papers.import_paper_package(_zip(contents.items()), destination)
    assert not destination.exists()


def test_project_payload_accepts_old_and_custom_paper_options(tmp_path: Path) -> None:
    """旧工程保持默认值，自定义纸张和新增版式字段可正常保存和加载。"""
    payload = {"project_id": "old-paper", "freeform": {"markdown": "纸张测试", "realism": {"paper": "lined-paper"}}}
    old = project_store.validate_project_payload(payload)["freeform"]
    assert old["realism"]["paper"] == "lined-paper" and old["realism"].get("custom_paper_id") is None
    assert all(old["layout"][key] is None for key in ("margin_right_pt", "first_page_margin_top_pt", "page_width_pt", "page_height_pt"))
    layout = dict(margin_x_pt=120.0, margin_right_pt=75.0, margin_top_pt=240.0, margin_bottom_pt=180.0,
                  first_page_margin_top_pt=300.0, page_width_pt=500.0, page_height_pt=800.0)
    payload["freeform"].update(layout=layout, realism={"paper": "custom", "custom_paper_id": "xxx"})
    saved = project_store.save_project(payload, tmp_path)
    assert project_store.load_project("old-paper", tmp_path) == saved
    assert saved["freeform"]["realism"]["custom_paper_id"] == "xxx"
    assert saved["freeform"]["realism"]["paper"] == "custom"
    assert {key: saved["freeform"]["layout"][key] for key in layout} == layout


def test_packet_freeform_accepts_serialized_realism_options(monkeypatch) -> None:
    """作业包解包默认纸张选项时可直接调用现有渲染入口。"""

    def render(*args, **kwargs):
        """返回完成一页渲染所需的最小报告。"""
        return b"pdf", {"preflight": {"page_count": 1}}

    monkeypatch.setattr(packet_consumer.freeform_renderer, "render_freeform_pdf", render)
    realism = PaperRealismOptions(paper="none", imaging="none").model_dump()
    raw, count, _ = packet_consumer._render_freeform_bytes(
        "正文", None, {}, layout=FreeformLayoutOptions().model_dump(), **realism,
    )
    assert raw == b"pdf" and count == 1


def test_accepts_mpo_multiframe_jpeg_and_renders(tmp_path: Path) -> None:
    """手机实拍 MPO 多帧 JPEG 应保留原字节并以主帧渲染。"""
    main_buf, thumb_buf = BytesIO(), BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (800, 600), (242, 238, 230)).save(main_buf, format="JPEG", exif=exif)
    Image.new("RGB", (320, 240), (200, 200, 200)).save(thumb_buf, format="JPEG")
    mpo_buf = BytesIO()
    with Image.open(BytesIO(main_buf.getvalue())) as main_im, Image.open(BytesIO(thumb_buf.getvalue())) as thumb_im:
        main_im.save(mpo_buf, format="MPO", save_all=True, append_images=[thumb_im], exif=exif)
    mpo_raw = mpo_buf.getvalue()
    with Image.open(BytesIO(mpo_raw)) as check_im:
        assert check_im.format == "MPO"

    profile = papers.create_paper(name="手机实拍MPO", files=[("photo.jpg", mpo_raw)], data_dir=tmp_path)
    assert profile.first_asset is not None
    assert profile.first_asset.ext == ".jpg"
    assert (profile.first_asset.pixel_width, profile.first_asset.pixel_height) == (600, 800)
    assert papers.load_paper_asset_bytes(profile.first_asset, tmp_path) == mpo_raw

    bg = paper_realism.generate_custom_paper_background(300, 400, profile, data_dir=tmp_path)
    assert bg.shape == (400, 300, 3)


def test_normalizes_tiff_and_avif_with_ifdrational_dpi(tmp_path: Path) -> None:
    """TIFF（含 IFDRational DPI）与 AVIF 应自动规范化入库并正确换算幅面。"""
    tiff_buf = BytesIO()
    with Image.new("RGB", (2400, 3000), (250, 249, 246)) as im:
        im.save(tiff_buf, format="TIFF", dpi=(IFDRational(300, 1), IFDRational(300, 1)))
    tiff_profile = papers.create_paper(name="高分扫描TIFF", files=[("scan.tiff", tiff_buf.getvalue())], data_dir=tmp_path)
    assert tiff_profile.first_asset is not None and tiff_profile.first_asset.ext == ".jpg"
    assert papers.resolve_paper_page_size_pt(tiff_profile) == pytest.approx((576.0, 720.0), abs=0.5)

    avif_buf = BytesIO()
    with Image.new("RGBA", (600, 800), (255, 255, 255, 180)) as im:
        im.save(avif_buf, format="AVIF")
    avif_profile = papers.create_paper(name="透明AVIF", files=[("sheet.avif", avif_buf.getvalue())], data_dir=tmp_path)
    assert avif_profile.first_asset is not None and avif_profile.first_asset.ext == ".png"
    bg = paper_realism.generate_custom_paper_background(300, 400, avif_profile, data_dir=tmp_path)
    assert bg.shape == (400, 300, 3)


def test_downscales_over_40mp_and_rejects_bomb_heic_or_corrupt(tmp_path: Path) -> None:
    """超过 4000 万像素的大图自动等比缩图入库；图片炸弹、HEIC 与坏图仍返回明确错误。"""
    huge_raw = _image("PNG", (7200, 6000), shade=248)
    profile = papers.create_paper(name="50MP原图", files=[("huge.png", huge_raw)], data_dir=tmp_path)
    asset = profile.first_asset
    assert asset is not None and max(asset.pixel_width or 0, asset.pixel_height or 0) <= 4096
    assert (asset.pixel_width or 0) * (asset.pixel_height or 0) <= 40_000_000
    bg = paper_realism.generate_custom_paper_background(400, 333, profile, data_dir=tmp_path)
    assert bg.shape == (333, 400, 3)

    bomb_raw = _image("PNG", (26_000, 20), shade=255)
    with pytest.raises(ValueError, match="25000|上限"):
        papers.create_paper(name="超宽炸弹", files=[("bomb.png", bomb_raw)], data_dir=tmp_path)

    heic_raw = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1"
    with pytest.raises(ValueError, match="HEIC"):
        papers.create_paper(name="苹果实拍", files=[("IMG_0001.heic", heic_raw)], data_dir=tmp_path)

    with pytest.raises(ValueError, match="无法解码"):
        papers.create_paper(name="损坏文件", files=[("broken.jpg", b"not-an-image-payload")], data_dir=tmp_path)


@pytest.mark.parametrize("mode", ["rectified", "electronic_scan"])
def test_profile_privacy_guards_block_partial_pool_and_quad_leak(tmp_path: Path, mode: str) -> None:
    """校验两种裁切模式的切换、部分处理时的分享限制和回退脱敏。"""
    raw_a = _image(size=(360, 480), shade=235)
    raw_b = _image(size=(360, 480), shade=210)
    named = papers.create_paper(name="同名测试", files=[("rectified-paper.png", raw_a)], data_dir=tmp_path)
    with pytest.raises(ValueError, match="拉直接口"):
        papers.update_paper(named.paper_id, geometry_mode=mode, data_dir=tmp_path)

    pool = papers.create_paper(
        name="轮换池隐私测试",
        page_mode="pool",
        files=[("slot-a.png", raw_a), ("slot-b.png", raw_b)],
        data_dir=tmp_path,
    )
    quad = [(0.12, 0.12), (0.88, 0.12), (0.88, 0.88), (0.12, 0.88)]
    papers.rectify_paper_slot(pool.paper_id, quad, slot="pool", slot_index=0, mode=mode, data_dir=tmp_path)
    with pytest.raises(ValueError, match="完成所有槽位的拉直"):
        papers.export_paper_package(pool.paper_id, tmp_path)

    papers.rectify_paper_slot(pool.paper_id, quad, slot="pool", slot_index=1, mode=mode, data_dir=tmp_path)
    _, package = papers.export_paper_package(pool.paper_id, tmp_path)
    imported = papers.import_paper_package(package, tmp_path / "cropped")
    assert imported.geometry_mode == mode and all(asset.geometry is None for asset in imported.pool_assets)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        manifest = archive.read("manifest.json").decode("utf-8")
        assert "quad" not in manifest and "raw_source" not in manifest
        assert all(archive.read(name) not in (raw_a, raw_b) for name in archive.namelist())
    switched = papers.update_paper(pool.paper_id, geometry_mode="flat", data_dir=tmp_path)
    assert switched.geometry_mode == "flat"
    _, package = papers.export_paper_package(pool.paper_id, tmp_path)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        manifest = archive.read("manifest.json").decode("utf-8")
        assert "quad" not in manifest and "raw_source" not in manifest
        assert all(archive.read(name) not in (raw_a, raw_b) for name in archive.namelist())
    dest = tmp_path / "dest"
    imported = papers.import_paper_package(package, dest)
    assert all(asset.geometry is None for asset in imported.pool_assets)

    papers.update_paper(pool.paper_id, geometry_mode=mode, data_dir=tmp_path)
    replaced = papers.update_paper(pool.paper_id, pool_files=[("new.png", raw_a)], data_dir=tmp_path)
    assert replaced.geometry_mode == "flat"


@pytest.mark.parametrize(("field", "value"), [
    ("bleach_strength", True), ("bleach_strength", float("inf")), ("bleach_strength", float("nan")),
    ("straighten_lines", 1), ("redraw_lines", "false"),
])
def test_scan_geometry_rejects_invalid_options(field, value):
    """拒绝非有限强度、冒充强度的布尔值和非布尔横线选项。"""
    with pytest.raises(ValidationError):
        papers.AssetGeometry.model_validate({field: value})


def test_scan_geometry_defaults_serialize_like_legacy_geometry():
    """旧标定往返保留原有字段，仅保存改动过的扫描设置。"""
    old = dict(quad=None, curve_midpoints=None, flatten_lighting=False, raw_source=None)
    geometry = papers.AssetGeometry.model_validate(old)
    assert geometry.model_dump() == old
    assert (geometry.bleach_strength, geometry.straighten_lines, geometry.redraw_lines) == (0.65, True, False)
    changed = papers.AssetGeometry(bleach_strength=0.4, redraw_lines=True).model_dump()
    assert changed == old | dict(bleach_strength=0.4, straighten_lines=True, redraw_lines=True)


def test_electronic_scan_reuses_raw_source_and_applies_layout(tmp_path):
    """用同一原图重扫和重绘横线，并按实际裁切纸幅同步推荐版式。"""
    size = (700, 970)
    quad = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
    with Image.new("RGB", size, (58, 41, 25)) as photo, BytesIO() as stream:
        draw = ImageDraw.Draw(photo)
        draw.rectangle((62, 89, 640, 885), fill=(244, 235, 222))
        for y in range(220, 831, 36):
            draw.line((110, y, 590, y), fill=(186, 43, 58), width=2)
        photo.save(stream, format="JPEG", quality=96, subsampling=0)
        raw = stream.getvalue()
    paper = papers.create_paper(
        name="横线扫描稿", files=[("desk.jpg", raw)], recommended_layout={"header_height_pt": 32}, data_dir=tmp_path,
    )
    paper_id = paper.paper_id
    scanned, report = papers.rectify_paper_slot_with_report(
        paper_id, quad, mode="electronic_scan", flatten_lighting=True, data_dir=tmp_path,
    )
    assert scanned.geometry_mode == "electronic_scan"
    assert report["lines_detected"] and report["line_count"] == 17 and report["straightened"]
    assert report["auto_applied_layout"] and report["recommended_layout"]["snap_to_lines"] is True
    assert scanned.recommended_layout.model_dump(exclude_none=True) == report["recommended_layout"] | {"header_height_pt": 32}
    assert scanned.first_asset.filename == "electronic-scan.png"
    assert scanned.first_asset.geometry.flatten_lighting is False
    assert scanned.first_asset.geometry.raw_source.model_dump() == paper.first_asset.model_dump()
    assert papers.resolve_paper_page_size_pt(scanned) == pytest.approx(
        (scanned.first_asset.width_pt, scanned.first_asset.height_pt)
    )
    assert report["max_bow_px"] < 1.0 and report["spacing_std_px"] < 1.0
    assert report["recommended_layout"]["leading_pt"] == pytest.approx(
        36 * scanned.first_asset.height_pt / 776, abs=0.1,
    )
    with Image.open(BytesIO(papers.load_paper_asset_bytes(scanned.first_asset, tmp_path))) as white:
        assert white.getpixel((35, 55)) == (255, 255, 255)

    # 电子扫描版导出与导入分享包保持往返一致，且剥离所有原图和四角坐标。
    _, exported_zip = papers.export_paper_package(paper_id, tmp_path)
    dest_dir = tmp_path / "imported-escan"
    imported = papers.import_paper_package(exported_zip, dest_dir)
    assert imported.geometry_mode == "electronic_scan"
    assert imported.first_asset.geometry is None
    assert imported.recommended_layout == scanned.recommended_layout

    updated, report = papers.rectify_paper_slot_with_report(
        paper_id, quad, mode="electronic_scan", bleach_strength=0.85, straighten_lines=False,
        redraw_lines=True, auto_apply_layout=False, data_dir=tmp_path,
    )
    assert report["redrawn"] and not report["straightened"]
    assert not report["auto_applied_layout"] and report["recommended_layout"] == {}
    assert updated.recommended_layout == scanned.recommended_layout
    geometry = papers.get_paper(paper_id, tmp_path).first_asset.geometry
    assert (geometry.bleach_strength, geometry.straighten_lines, geometry.redraw_lines) == (0.85, False, True)
    assert geometry.raw_source == scanned.first_asset.geometry.raw_source
    with Image.open(BytesIO(raw)) as original, paper_geometry.rectify_paper_image(original, quad) as cropped:
        expected = paper_scan.build_electronic_scan(cropped, bleach_strength=0.85, straighten_lines=False, redraw_lines=True)
        with expected.image as scan, Image.open(BytesIO(papers.load_paper_asset_bytes(updated.first_asset, tmp_path))) as image:
            assert image.size == cropped.size and image.tobytes() == scan.tobytes()
    restored = papers.restore_paper_slot_raw(paper_id, data_dir=tmp_path)
    assert restored.geometry_mode == "flat"
    assert papers.load_paper_asset_bytes(restored.first_asset, tmp_path) == raw


def test_electronic_scan_package_omits_uncropped_spare_slot(tmp_path):
    """裁切模式可切换到仅使用已裁切底图，分享包丢弃未处理的备用图。"""
    original = _image(size=(640, 800), shade=210)
    spare = _image(size=(640, 800), shade=160)
    paper = papers.create_paper(name="备用纸张", files=[("first.png", original)], data_dir=tmp_path)
    quad = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
    papers.rectify_paper_slot(paper.paper_id, quad, data_dir=tmp_path)
    papers.update_paper(paper.paper_id, geometry_mode="electronic_scan", data_dir=tmp_path,
                        continuation_file=("private-spare.png", spare))
    _, package = papers.export_paper_package(paper.paper_id, tmp_path)
    with zipfile.ZipFile(BytesIO(package)) as archive:
        manifest = archive.read("manifest.json").decode("utf-8")
        assert all(field not in manifest for field in ("raw_source", "quad", "private-spare"))
        assert all(archive.read(name) not in (original, spare) for name in archive.namelist())


@pytest.mark.parametrize(("mode", "page_sizes"), [
    ("uniform", [(271.25, 362.625)]),
    ("first_and_continuation", [(271.25, 362.625), (310.5, 390.125)]),
    ("pool", [(271.25, 362.625), (310.5, 390.125), (402.75, 300.25)]),
])
def test_export_blank_pdf_preserves_slot_order_and_physical_sizes(tmp_path, mode, page_sizes):
    """每个激活槽位各占一页，保留物理尺寸和源页上的图案。"""
    with pymupdf.open() as source:
        for index, (width, height) in enumerate(page_sizes, 1):
            page = source.new_page(width=width, height=height)
            y = 24 * index
            page.draw_line((15, y), (width - 15, y), color=(0.18, 0.38, 0.75), width=2)
        raw = source.tobytes()
    profile = papers.create_paper(name="LPT¹.打印", files=[("ruled.pdf", raw)], page_mode=mode,
                                  pool_order="random_no_repeat", add_paper_texture=False, data_dir=tmp_path)
    filename, data = papers.export_blank_paper(profile.paper_id, fmt="pdf", dpi=150, data_dir=tmp_path)
    assert filename == "paper-LPT¹.打印-blank.pdf"
    with pymupdf.open(stream=data, filetype="pdf") as exported:
        assert len(exported) == len(page_sizes)
        for index, (page, size) in enumerate(zip(exported, page_sizes), 1):
            assert (page.rect.width, page.rect.height) == pytest.approx(size, abs=0.0001)
            pixels = page.get_pixmap(dpi=72)
            red, _, blue = pixels.pixel(30, 24 * index)
            assert blue - red > 80
            assert pixels.pixel(30, 24 * index + 8) == (255, 255, 255)


def test_blank_png_selects_pool_slot_and_bounds_actual_resolution(tmp_path):
    """最大幅面在像素预算内导出，选中的池槽位保留其纯白及印刷色。"""
    width, height = papers.MAX_PAGE_WIDTH_PT, papers.MAX_PAGE_HEIGHT_PT
    with pymupdf.open() as source:
        for color in ((0.8, 0.1, 0.2), (0.1, 0.2, 0.8)):
            page = source.new_page(width=width, height=height)
            page.draw_rect((100, 100, 250, 250), color=None, fill=color)
        raw = source.tobytes()
    profile = papers.create_paper(name="大幅白纸", page_mode="pool", geometry_mode="electronic_scan",
                                  files=[("large.pdf", raw)], add_paper_texture=False, data_dir=tmp_path)
    _, data = papers.export_blank_paper(profile.paper_id, fmt="png", slot="pool", slot_index=1, data_dir=tmp_path)
    with Image.open(BytesIO(data)) as png:
        actual_dpi = round(png.info["dpi"][0])
        assert 0 < actual_dpi < 300
        assert png.size == (round(width * actual_dpi / 72), round(height * actual_dpi / 72))
        assert png.width * png.height <= paper_realism._MAX_REALISM_PIXELS
        assert png.getpixel((40, 40)) == (255, 255, 255)
        red, _, blue = png.getpixel((round(png.width / 8), round(png.height / 10)))
        assert blue - red > 130
    for options in ({"dpi": True}, {"dpi": 150.0}, {"dpi": 149}, {"dpi": 301}, {"fmt": "jpg"}):
        with pytest.raises(ValueError):
            papers.export_blank_paper(profile.paper_id, data_dir=tmp_path, **options)
