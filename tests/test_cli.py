"""统一 CLI `inkdraft` 子进程实跑测试：覆盖退出码 0/2/6/7、UTF-8 无 BOM 信封与安全门禁。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
import reportlab
from fastapi.testclient import TestClient

from inkdraft_core.contracts import CONTRACTS_DIR, validate_schema
from studio_app.backend.app import create_app

ROOT = Path(__file__).resolve().parents[1]
INKDRAFT_BIN = Path(sys.executable).with_name("inkdraft.exe" if sys.platform == "win32" else "inkdraft")


def _run_cli(*args: str) -> tuple[subprocess.CompletedProcess[bytes], dict]:
    cmd = [str(INKDRAFT_BIN) if INKDRAFT_BIN.is_file() else sys.executable]
    if not INKDRAFT_BIN.is_file():
        cmd.extend(["-m", "inkdraft_core.cli"])
    cmd.extend(args)
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True)
    raw_out = proc.stdout
    assert not raw_out.startswith(b"\xef\xbb\xbf"), "stdout 不得包含 UTF-8 BOM"
    text = raw_out.decode("utf-8").strip()
    envelope = json.loads(text)
    validate_schema(envelope, "cli-envelope.schema.json")
    assert envelope["exit_code"] == proc.returncode
    return proc, envelope


def _stage_vera_fonts(tmp_path: Path) -> Path:
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    shutil.copy2(vera, fonts_dir / "Vera.ttf")
    return fonts_dir


@pytest.mark.parametrize("lookup", ["  课堂笔记  ", "class-notes"])
def test_cli_renders_studio_style_preset_and_explicit_overrides(tmp_path: Path, lookup: str) -> None:
    """从 Studio 写入风格，经 CLI 渲染后核对工程与实际 PDF 参数。"""
    fonts = _stage_vera_fonts(tmp_path)
    shutil.copy2(Path(reportlab.__file__).parent / "fonts" / "VeraIt.ttf", fonts / "VeraIt.ttf")
    markdown = "## Notes\nA sample with $x^2$.\n"
    source = tmp_path / "notes.md"
    source.write_text(markdown, encoding="utf-8")
    out = tmp_path / "notes.pdf"
    with TestClient(create_app(data_dir=tmp_path)) as client:
        response = client.post("/api/presets", json={
            "id": "class-notes", "name": "课堂笔记", "body_font_id": "VeraIt.ttf", "math_font_id": "Vera.ttf",
            "options": {"preset": "screen", "ink_color": "ink-navy", "seed": 55, "naturalness": 0.65,
                        "glyph_style": {"body_outline_em": 0.009}, "rhythm": {"lean_deg": 1.4}},
            "layout": {"text_size_pt": 18, "leading_pt": 28},
            "realism": {"paper": "grid-paper", "imaging": "clean-scan"},
        })
        assert response.is_success, response.text
        cmd = ("render", "--input", str(source), "--out", str(out), "--data-dir", str(tmp_path),
               "--preset", lookup, "--save-project", "--json")
        proc, result = _run_cli(*cmd)
        assert proc.returncode == 0, result
        summary = result["data"]
        assert summary["body_font"] == "VeraIt.ttf" and summary["math_font"] == "Vera.ttf"
        assert (tmp_path / summary["project_path"]).is_file()
        assert [row["project_id"] for row in client.get("/api/projects").json()["projects"]] == [summary["project_id"]]
        project = client.get(f"/api/projects/{summary['project_id']}").json()["project"]
        assert project["mode"] == "freeform" and project["freeform"]["markdown"] == markdown
        assert project["options"] == response.json()["presets"][0]["options"]
        assert project["freeform"]["layout"]["text_size_pt"] == 18
        assert project["freeform"]["layout"]["leading_pt"] == 28
        assert project["freeform"]["realism"] == {"paper": "grid-paper", "imaging": "clean-scan"}
        with pymupdf.open(out) as pdf:
            assert pdf[0].get_images()  # 扫描仿真已经合入 PDF。

        proc, result = _run_cli(*cmd, "--style", "Vera.ttf", "--math-style", "VeraIt.ttf", "--paper", "none",
                                "--imaging", "none", "--ink-color", "ink-black", "--seed", "20261202")
        assert proc.returncode == 0, result
        project = client.get(f"/api/projects/{result['data']['project_id']}").json()["project"]
        assert project["body_font_id"] == "Vera.ttf" and project["math_font_id"] == "VeraIt.ttf"
        assert project["options"]["seed"] == 20261202 and project["options"]["ink_color"] == "ink-black"
        assert project["freeform"]["realism"] == {"paper": "none", "imaging": "none"}
        with pymupdf.open(out) as pdf:
            assert not pdf[0].get_images()


@pytest.mark.parametrize("preset", ["screen", "print", "不存在的预设"])
def test_cli_render_builtin_and_unknown_presets(tmp_path: Path, preset: str) -> None:
    """保留内置预设并为未知名称返回参数错误。"""
    _stage_vera_fonts(tmp_path)
    source = tmp_path / "notes.md"
    source.write_text("Answer.\n", encoding="utf-8")
    out = tmp_path / "notes.pdf"
    proc, result = _run_cli("render", "--input", str(source), "--out", str(out), "--data-dir", str(tmp_path),
                            "--preset", preset, "--save-project", "builtin", "--json")
    if preset in {"screen", "print"}:
        assert proc.returncode == 0, result
        saved = json.loads((tmp_path / result["data"]["project_path"]).read_text(encoding="utf-8"))
        assert out.is_file() and saved["options"]["preset"] == preset
    else:
        assert proc.returncode == 2 and not out.exists()
        assert "找不到渲染预设" in result["error"]["message"] and preset in result["error"]["message"]


def _solved_freeform_packet() -> dict:
    return {
        "schema": "coursekit/assignment-packet",
        "schema_version": "1.0",
        "packet_id": "pkt-33333333-2222-4333-8444-555555555555",
        "stage": "solved",
        "course_name": "Calculus I",
        "course_slug": "calculus-1",
        "assignment_id": "chaoxing:work:1002",
        "title": "Derivative Check",
        "deadline_at": "2026-12-20T23:59:00+08:00",
        "questions": [
            {
                "qid": "1",
                "type": "calc",
                "stem_markdown": "Find $f'(x)$ for $f(x)=x^2+1$.",
                "assets": [],
                "answer_markdown": "Solution: $f'(x) = 2x$.",
            }
        ],
        "solution_markdown": "## 1.\nSolution: $$f'(x) = 2x$$",
        "render_hint": {
            "mode": "freeform",
            "template_asset": None,
            "paper": "A4",
        },
        "review": {
            "human_confirmed": True,
            "confirmed_at": "2026-12-03T18:00:00+08:00",
        },
        "provenance": {
            "producer": "coursehub",
            "source_item_ids": ["chaoxing:assignment:1002"],
        },
    }


def test_cli_styles_exit_0(tmp_path: Path) -> None:
    """inkdraft styles --json 返回退出码 0 与合法信封。"""
    fonts_dir = _stage_vera_fonts(tmp_path)
    proc, env = _run_cli("styles", "--fonts-dir", str(fonts_dir), "--json")
    assert proc.returncode == 0
    assert env["status"] == "ok"
    assert env["data"]["installed"][0]["id"] == "Vera.ttf"
    assert "lined-paper" in env["data"]["paper_presets"]


def test_cli_prompt_render_exit_0_and_6(tmp_path: Path) -> None:
    """prompt-render 对合法样例输出逐字节一致的 Markdown（退出码 0），对含私钥负例返回退出码 6。"""
    valid_env = CONTRACTS_DIR / "fixtures" / "valid" / "prompt_explain.json"
    out_md = tmp_path / "rendered.md"
    proc, env = _run_cli("prompt-render", "--envelope", str(valid_env), "--out", str(out_md), "--json")
    assert proc.returncode == 0
    assert env["status"] == "ok"
    expected = (CONTRACTS_DIR / "fixtures" / "prompt-envelope" / "prompt_explain.expected.md").read_bytes()
    assert out_md.read_bytes() == expected

    invalid_env = CONTRACTS_DIR / "fixtures" / "invalid" / "prompt_contains_api_key.json"
    proc_bad, env_bad = _run_cli("prompt-render", "--envelope", str(invalid_env), "--json")
    assert proc_bad.returncode == 6
    assert env_bad["status"] == "error"
    assert env_bad["error"]["type"] == "CONTRACT_INVALID"


def test_cli_usage_error_exit_2() -> None:
    """argparse 参数错误在 --json 模式下也必须返回退出码 2 与 USAGE 信封。"""
    proc, env = _run_cli("render", "--unknown-flag", "--json")
    assert proc.returncode == 2
    assert env["status"] == "error"
    assert env["error"]["type"] == "USAGE"


def test_cli_render_packet_exit_0_6_7(tmp_path: Path) -> None:
    """AssignmentPacket 渲染须通过契约门禁（6）、人工确认门禁（7）与成功渲染（0）。"""
    fonts_dir = _stage_vera_fonts(tmp_path)

    # 1. 成功渲染（stage='solved' 且 human_confirmed=True） -> exit 0
    pkt_ok = tmp_path / "pkt_ok"
    pkt_ok.mkdir()
    (pkt_ok / "packet.json").write_text(json.dumps(_solved_freeform_packet(), ensure_ascii=False), encoding="utf-8")
    out_ok = tmp_path / "out_ok.pdf"
    proc_ok, env_ok = _run_cli(
        "render",
        "--packet",
        str(pkt_ok),
        "--out",
        str(out_ok),
        "--fonts-dir",
        str(fonts_dir),
        "--style",
        "Vera.ttf",
        "--json",
    )
    assert proc_ok.returncode == 0
    assert env_ok["status"] == "ok"
    assert out_ok.is_file()
    with pymupdf.open(out_ok) as doc:
        assert len(doc) == env_ok["data"]["page_count"] >= 1
    assert "overflow_check" in env_ok["data"]

    # 2. questions_only 必须拒绝 -> exit 7
    pkt_q = tmp_path / "pkt_q"
    pkt_q.mkdir()
    q_data = json.loads((CONTRACTS_DIR / "fixtures" / "valid" / "assignment_questions_only.json").read_text(encoding="utf-8"))
    (pkt_q / "packet.json").write_text(json.dumps(q_data, ensure_ascii=False), encoding="utf-8")
    out_q = tmp_path / "out_q.pdf"
    proc_q, env_q = _run_cli("render", "--packet", str(pkt_q), "--out", str(out_q), "--fonts-dir", str(fonts_dir), "--json")
    assert proc_q.returncode == 7
    assert env_q["error"]["type"] == "PACKET_NOT_READY"
    assert not out_q.exists()

    # 3. solved 但 human_confirmed=False 必须拒绝 -> exit 7
    pkt_unconf = tmp_path / "pkt_unconf"
    pkt_unconf.mkdir()
    unconf = _solved_freeform_packet()
    unconf["review"] = {"human_confirmed": False, "confirmed_at": None}
    (pkt_unconf / "packet.json").write_text(json.dumps(unconf, ensure_ascii=False), encoding="utf-8")
    out_unconf = tmp_path / "out_unconf.pdf"
    proc_u, env_u = _run_cli("render", "--packet", str(pkt_unconf), "--out", str(out_unconf), "--fonts-dir", str(fonts_dir), "--json")
    assert proc_u.returncode == 7
    assert env_u["error"]["type"] == "PACKET_NOT_READY"
    assert not out_unconf.exists()

    # 4. Schema 非法或含路径穿越 -> exit 6
    pkt_bad = tmp_path / "pkt_bad"
    pkt_bad.mkdir()
    bad_data = json.loads((CONTRACTS_DIR / "fixtures" / "invalid" / "assignment_bad_confirmed.json").read_text(encoding="utf-8"))
    (pkt_bad / "packet.json").write_text(json.dumps(bad_data, ensure_ascii=False), encoding="utf-8")
    out_bad = tmp_path / "out_bad.pdf"
    proc_b, env_b = _run_cli("render", "--packet", str(pkt_bad), "--out", str(out_bad), "--fonts-dir", str(fonts_dir), "--json")
    assert proc_b.returncode == 6
    assert env_b["error"]["type"] == "CONTRACT_INVALID"
    assert not out_bad.exists()

    # 5. 路径穿越资产与 `.` / `./` 段必须被拦截 -> exit 6
    for bad_rel in ("assets/../../escape.png", "./assets/ok.png", "."):
        pkt_trav = tmp_path / f"pkt_trav_{abs(hash(bad_rel))}"
        pkt_trav.mkdir()
        trav_data = _solved_freeform_packet()
        trav_data["questions"][0]["assets"] = [bad_rel]
        (pkt_trav / "packet.json").write_text(json.dumps(trav_data, ensure_ascii=False), encoding="utf-8")
        out_trav = tmp_path / "out_trav.pdf"
        proc_t, env_t = _run_cli("render", "--packet", str(pkt_trav), "--out", str(out_trav), "--fonts-dir", str(fonts_dir), "--json")
        assert proc_t.returncode == 6
        assert env_t["error"]["type"] == "CONTRACT_INVALID"
        assert not out_trav.exists()


def test_cli_help_json_and_overwrite_guards(tmp_path: Path) -> None:
    """--json --help 须输出合法信封；--out 自覆盖与 --input 绕过门禁须被拒绝（退出码 2）。"""
    proc_h, env_h = _run_cli("--json", "--help")
    assert proc_h.returncode == 0
    assert env_h["status"] == "ok" and "help" in env_h["data"]

    fonts_dir = _stage_vera_fonts(tmp_path)
    content_json = tmp_path / "content.json"
    content_json.write_text(json.dumps({"markdown": "## 1.\nTest"}, ensure_ascii=False), encoding="utf-8")
    proc_self, env_self = _run_cli(
        "render", "--input", str(content_json), "--out", str(content_json),
        "--fonts-dir", str(fonts_dir), "--style", "Vera.ttf", "--json",
    )
    assert proc_self.returncode == 2
    assert env_self["error"]["type"] == "USAGE"

    pkt_json = tmp_path / "pkt_bypass.json"
    pkt_json.write_text(json.dumps(_solved_freeform_packet(), ensure_ascii=False), encoding="utf-8")
    proc_bypass, env_bypass = _run_cli(
        "render", "--input", str(pkt_json), "--out", str(tmp_path / "out.pdf"),
        "--fonts-dir", str(fonts_dir), "--style", "Vera.ttf", "--json",
    )
    assert proc_bypass.returncode == 2
    assert env_bypass["error"]["type"] == "USAGE"


def test_cli_render_direct_input_exit_0(tmp_path: Path) -> None:
    """inkdraft render --input <content_json> --out <pdf> 正常渲染返回退出码 0。"""
    fonts_dir = _stage_vera_fonts(tmp_path)
    content_json = tmp_path / "content.json"
    content_json.write_text(json.dumps({"markdown": "## 1.\nHello InkDraft $x^2 + y^2 = z^2$"}, ensure_ascii=False), encoding="utf-8")
    out_pdf = tmp_path / "direct.pdf"
    proc, env = _run_cli(
        "render",
        "--input",
        str(content_json),
        "--out",
        str(out_pdf),
        "--fonts-dir",
        str(fonts_dir),
        "--style",
        "Vera.ttf",
        "--json",
    )
    assert proc.returncode == 0
    assert env["status"] == "ok"
    assert out_pdf.is_file()
    assert env["data"]["page_count"] >= 1
