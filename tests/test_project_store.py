"""验证 `.inkdraft.json` v1.0 工程持久化、校验、路径安全、脱敏与 Studio API 路由。"""

from __future__ import annotations

import json
import shutil
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient
from PIL import Image

from inkdraft_core import cli, project_store
from studio_app.backend.app import create_app


def _sample_freeform_project(project_id: str = "proj-free-01") -> dict:
    return {
        "schema": "inkdraft/project",
        "schema_version": "1.0",
        "project_id": project_id,
        "title": "高等数学作业一",
        "mode": "freeform",
        "body_font_id": "maoken",
        "math_font_id": "chenyuluoyan",
        "freeform": {
            "markdown": "## 第1题\n求解极限：$$\\lim_{x\\to 0}\\frac{\\sin x}{x}=1$$",
            "layout": {"text_size_pt": 15.0, "leading_pt": 24.5},
            "realism": {"paper": "lined-paper", "imaging": "clean-scan"},
            "tweaks": {
                "p1-b1": {"dx_pt": 2.5, "dy_pt": -1.0, "gap_before_pt": 4.0, "scale": 1.05, "letter_spacing_em": 0.02, "rotate_deg": 0.5}
            },
        },
    }


def _sample_template_project(project_id: str = "proj-tpl-01") -> dict:
    digest = "a" * 64
    return {
        "schema": "inkdraft/project",
        "schema_version": "1.0",
        "project_id": project_id,
        "title": "单摆实验报告",
        "mode": "template",
        "body_font_id": "maoken",
        "math_font_id": "chenyuluoyan",
        "template": {
            "doc": {
                "filename": "pendulum.pdf",
                "source_sha256": digest,
                "source_kind": "pdf",
                "page_count": 1,
                "pages": [{"page": 1, "width_pt": 595.0, "height_pt": 842.0}],
            },
            "template": {
                "source_sha256": digest,
                "page_count": 1,
                "regions": [{"id": "r_ans", "page": 1, "rect": [50, 100, 500, 260], "kind": "text", "size_pt": 14, "leading_pt": 22}],
                "protected_regions": [{"id": "p_hdr", "page": 1, "rect": [50, 40, 500, 80]}],
            },
            "contents": {"r_ans": "周期 $T = 2\\pi\\sqrt{L/g}$"},
            "realism": {"paper": "none", "imaging": "desk-photo"},
        },
    }


def test_project_store_roundtrip_both_modes(tmp_path: Path) -> None:
    """自由整页与模板工程均能以 `.inkdraft.json` v1.0 完整保存、列表、加载与删除。"""
    saved_free = project_store.save_project(_sample_freeform_project(), tmp_path)
    saved_tpl = project_store.save_project(_sample_template_project(), tmp_path)

    assert saved_free["schema"] == "inkdraft/project"
    assert saved_free["schema_version"] == "1.0"
    assert saved_free["freeform"]["view"] == "realism"
    assert (tmp_path / "projects" / "proj-free-01.inkdraft.json").is_file()
    assert (tmp_path / "projects" / "proj-tpl-01.inkdraft.json").is_file()

    listed = project_store.list_projects(tmp_path)
    assert {item["project_id"] for item in listed} == {"proj-free-01", "proj-tpl-01"}

    loaded_free = project_store.load_project("proj-free-01", tmp_path)
    assert loaded_free["freeform"]["tweaks"]["p1-b1"]["dx_pt"] == 2.5
    for view in ("vector", "compare"):
        loaded_free["freeform"]["view"] = view
        project_store.save_project(loaded_free, tmp_path)
        assert project_store.load_project("proj-free-01", tmp_path)["freeform"]["view"] == view
    loaded_tpl = project_store.load_project("proj-tpl-01", tmp_path)
    assert loaded_tpl["template"]["contents"]["r_ans"] == "周期 $T = 2\\pi\\sqrt{L/g}$"
    assert loaded_tpl["template"]["realism"]["imaging"] == "desk-photo"

    assert project_store.delete_project("proj-free-01", tmp_path) is True
    assert project_store.delete_project("proj-free-01", tmp_path) is False


@pytest.mark.parametrize("bad_id", ["../evil", "a/b", "CON", "COM1.txt", ".hidden", "bad id"])
def test_project_id_traversal_and_reserved_names_rejected(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(ValueError):
        project_store.save_project(_sample_freeform_project(bad_id), tmp_path)


def test_project_rejects_plaintext_secrets(tmp_path: Path) -> None:
    bad_key_field = _sample_freeform_project()
    bad_key_field["api_key"] = "plain"
    with pytest.raises(ValueError, match="敏感字段"):
        project_store.save_project(bad_key_field, tmp_path)

    bad_secret_val = _sample_freeform_project()
    bad_secret_val["title"] = "sk-1234567890abcdef123456"
    with pytest.raises(ValueError, match="明文密钥"):
        project_store.save_project(bad_secret_val, tmp_path)


def test_studio_projects_api_endpoints(tmp_path: Path) -> None:
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    data_dir = tmp_path / "app_data"
    app = create_app(fonts_dir=fonts_dir, data_dir=data_dir)
    with TestClient(app) as client:
        res_save = client.post("/api/projects", json=_sample_freeform_project("api-proj-1"))
        assert res_save.status_code == 200
        assert res_save.json()["project"]["project_id"] == "api-proj-1"

        res_list = client.get("/api/projects")
        assert res_list.status_code == 200
        assert [row["project_id"] for row in res_list.json()["projects"]] == ["api-proj-1"]

        res_get = client.get("/api/projects/api-proj-1")
        assert res_get.status_code == 200
        assert res_get.json()["project"]["title"] == "高等数学作业一"

        res_val = client.post("/api/projects/validate", json=_sample_template_project("api-tpl-1"))
        assert res_val.status_code == 200
        assert res_val.json()["valid"] is True

        res_missing = client.get("/api/projects/non-existent-id")
        assert res_missing.status_code == 404

        res_del = client.delete("/api/projects/api-proj-1")
        assert res_del.status_code == 200 and res_del.json()["deleted"] is True


@pytest.mark.parametrize(("filename", "ext"), [("sheet.pdf", ".pdf"), ("sheet.png", ".png"), ("sheet.jpeg", ".jpg")])
def test_project_and_draft_restore_original_asset_after_restart(tmp_path: Path, filename: str, ext: str) -> None:
    """验证底图原始字节去重、工程重开和草稿附件恢复均跨工作区生效。"""
    if ext == ".pdf":
        with pymupdf.open() as pdf:
            pdf.new_page(width=595, height=842)
            raw = pdf.tobytes()
    else:
        output = BytesIO()
        Image.new("RGB", (1240, 1754), "white").save(output, "JPEG" if ext == ".jpg" else "PNG")
        raw = output.getvalue()
    data = tmp_path / "data"
    with TestClient(create_app(data_dir=data)) as client:
        upload = client.post(f"/api/documents/upload?filename={filename}", content=raw,
                             headers={"Content-Type": "application/octet-stream"})
        assert upload.is_success, upload.text
        info = upload.json()
        payload = _sample_template_project()
        payload["template"]["doc"] = {key: info[key] for key in ("doc_id", "filename", "source_sha256", "source_kind", "page_count", "pages")}
        payload["template"]["template"]["source_sha256"] = info["source_sha256"]
        saved = client.post("/api/projects", json=payload)
        assert saved.is_success, saved.text
        asset = saved.json()["project"]["template"]["asset"]
        assert client.post(f"/api/documents/{info['doc_id']}/persist").json()["asset"] == asset
    folder = data / "projects" / "assets"
    assert asset == {"sha256": sha256(raw).hexdigest(), "filename": filename, "source_kind": info["source_kind"], "ext": ext}
    assert [path.read_bytes() for path in folder.iterdir()] == [raw]

    with TestClient(create_app(data_dir=data)) as client:
        assert client.get(f"/api/documents/{info['doc_id']}").status_code == 404
        opened = client.get(f"/api/projects/{payload['project_id']}").json()["project"]["template"]
        assert opened["doc"]["doc_id"] != info["doc_id"]
        assert opened["doc"]["pages"] == info["pages"]
        assert opened["contents"] == payload["template"]["contents"]
        assert client.get(f"/api/documents/{opened['doc']['doc_id']}/pages/1.png").is_success
        restored = client.post("/api/documents/restore", json=asset)
        assert restored.is_success, restored.text
        assert restored.json()["source_sha256"] == info["source_sha256"]


def test_preset_migration_preserves_collisions_and_is_shared(tmp_path: Path) -> None:
    """验证两个入口共享预设，同 ID 迁移冲突可安全重试，同名记录均保留。"""
    with TestClient(create_app(data_dir=tmp_path)) as web, TestClient(create_app(data_dir=tmp_path)) as desktop:
        assert web.get("/api/presets").json() == {"presets": []}
        preset = {"id": "shared", "name": "笔记", "options": {"naturalness": 0.7}, "math_font_id": ""}
        assert web.post("/api/presets", json=preset).is_success
        migration = {"migrate": True, "presets": [{**preset, "mode": "freeform", "options": {"naturalness": 1.3}}]}
        for _ in range(2):
            response = desktop.post("/api/presets", json=migration)
            assert response.is_success, response.text
        rows = web.get("/api/presets", params={"name": "笔记"}).json()["presets"]
        assert [row["options"]["naturalness"] for row in rows] == [0.7, 1.3]
        assert rows[0]["id"] == "shared" and rows[0]["math_font_id"] == ""
        assert [row["mode"] for row in rows] == [None, "freeform"]
        assert rows[0]["created_at"] and rows[0]["updated_at"]
        assert desktop.delete("/api/presets/shared").json()["presets"] == rows[1:]
    assert (tmp_path / "style_presets.json").is_file()


@pytest.mark.parametrize("extension", [".pdf", ".png"])
def test_cli_template_project_opens_and_rerenders_in_studio(tmp_path: Path, capsys, extension: str) -> None:
    """CLI 保存纯模板工程后，Studio 可立即恢复底图、框区、字体和填答。"""
    data_dir = tmp_path / "data"
    fonts = data_dir / "fonts"
    fonts.mkdir(parents=True)
    for name in ("Vera.ttf", "VeraIt.ttf"):
        shutil.copy2(Path(reportlab.__file__).parent / "fonts" / name, fonts / name)
    sheet = tmp_path / f"sheet{extension}"
    if extension == ".pdf":
        with pymupdf.open() as pdf:
            pdf.new_page(width=595, height=842)
            pdf.save(sheet)
    else:
        Image.new("RGB", (1240, 1754), "white").save(sheet)
    raw = sheet.read_bytes()
    template = _sample_template_project()["template"]["template"]
    del template["source_sha256"]
    template_path = tmp_path / "template.json"
    template_path.write_text(json.dumps(template), encoding="utf-8")
    contents = {"r_ans": "Period $T = 2x$."}
    content_path = tmp_path / "answers.json"
    content_path.write_text(json.dumps(contents), encoding="utf-8")
    out = tmp_path / "filled.pdf"
    args = ["render", "--input", str(content_path), "--template", str(template_path), "--pdf", str(sheet),
            "--out", str(out), "--data-dir", str(data_dir), "--style", "Vera.ttf", "--math-style", "VeraIt.ttf",
            "--paper", "white-paper", "--seed", "17", "--json", "--save-project"]
    with TestClient(create_app(data_dir=data_dir)) as client:
        assert cli.main([*args, "../outside"]) == 2
        assert "project_id" in json.loads(capsys.readouterr().out)["error"]["message"]
        assert not out.exists()
        code = cli.main([*args, "my-hw"])
        result = json.loads(capsys.readouterr().out)
        assert code == 0, result
        assert out.read_bytes().startswith(b"%PDF-")
        assert result["data"]["project_path"] == "projects/my-hw.inkdraft.json"
        assert result["data"]["project_id"] == "my-hw"
        assert client.get("/api/projects").json()["projects"][0]["project_id"] == "my-hw"
        project = client.get("/api/projects/my-hw").json()["project"]
        assert project["mode"] == "template" and project["freeform"] is None
        assert project["options"]["seed"] == 17
        assert (project["body_font_id"], project["math_font_id"]) == ("Vera.ttf", "VeraIt.ttf")
        state = project["template"]
        assert state["contents"] == contents
        assert state["realism"] == {"paper": "white-paper", "imaging": "none"}
        assert state["template"] == {**template, "source_sha256": state["doc"]["source_sha256"]}
        asset = state["asset"]
        assert (data_dir / "projects" / "assets" / f"{sha256(raw).hexdigest()}{extension}").read_bytes() == raw
        doc_id = state["doc"]["doc_id"]
        assert client.get(f"/api/documents/{doc_id}/pages/1.png").is_success
        restored = client.post("/api/documents/restore", json=asset)
        assert restored.is_success and restored.json()["source_sha256"] == state["doc"]["source_sha256"]
        render = client.post("/api/render", json={
            "doc_id": doc_id, "template": state["template"], "contents": state["contents"], "realism": state["realism"],
            **{key: project[key] for key in ("body_font_id", "math_font_id", "options")},
        })
        assert render.is_success, render.text
