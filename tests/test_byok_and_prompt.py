"""验证双轨 AI（PromptEnvelope v1.0 复制流 + 可选 BYOK keyring/httpx mock 与密钥脱敏）。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import keyring
import pytest
from fastapi.testclient import TestClient

from inkdraft_core import byok_client
from inkdraft_core.contracts import validate_schema
from studio_app.backend.app import create_app


class _MemoryKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise keyring.errors.PasswordDeleteError("missing")
        del self.store[(service, username)]


@pytest.fixture()
def mock_keyring(monkeypatch):
    mem = _MemoryKeyring()
    monkeypatch.setattr(byok_client.keyring, "set_password", mem.set_password)
    monkeypatch.setattr(byok_client.keyring, "get_password", mem.get_password)
    monkeypatch.setattr(byok_client.keyring, "delete_password", mem.delete_password)
    return mem


def test_prompt_envelope_formula_and_condense_match_schema() -> None:
    res_norm = byok_client.render_task_prompt("formula_normalize", "设 f(x)=√x + 1/2")
    validate_schema(res_norm["envelope"], "prompt-envelope.schema.json")
    assert res_norm["envelope"]["task"]["kind"] == "formula_normalize"
    assert res_norm["envelope"]["delivery"] == {"mode": "clipboard", "provider": None, "model": None}
    assert "# 任务指令（formula_normalize）" in res_norm["prompt_markdown"]

    res_cond = byok_client.render_task_prompt(
        "condense_overflow",
        "## 第1题\n这里有很多冗余的过渡说明。\n$$x=1$$",
        overflow_summary="第2页超出 18.5pt",
        max_chars=500,
    )
    validate_schema(res_cond["envelope"], "prompt-envelope.schema.json")
    assert res_cond["envelope"]["task"]["kind"] == "condense_overflow"
    assert len(res_cond["envelope"]["context"]) == 2
    assert "预检超页与溢出诊断" in res_cond["prompt_markdown"]


def test_parse_ai_reply_strips_fence_and_normalizes() -> None:
    reply = "```markdown\n**第1题**：当 \\(x>0\\) 时，√x = 3/2。\n```"
    parsed = byok_client.parse_ai_reply(reply, auto_convert_plain_math=True)
    assert "```" not in parsed["markdown"]
    assert "**" not in parsed["markdown"]
    assert "$x>0$" in parsed["markdown"]
    assert "$\\sqrt{x}$" in parsed["markdown"]
    assert "$\\frac{3}{2}$" in parsed["markdown"]


def test_byok_config_never_writes_key_to_disk_and_masks_errors(tmp_path: Path, mock_keyring, monkeypatch) -> None:
    secret_key = "sk-testsecret9999888877776666"
    saved = byok_client.save_byok_config(
        {
            "enabled": True,
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "model": "gpt-test",
        },
        api_key=secret_key,
        data_dir=tmp_path,
    )
    assert saved["has_api_key"] is True
    assert "api_key" not in saved
    assert (byok_client.KEYRING_SERVICE, "byok_api_key:openai_compatible") in mock_keyring.store

    cfg_text = (tmp_path / "byok_config.json").read_text(encoding="utf-8")
    assert secret_key not in cfg_text
    assert "api_key" not in json.loads(cfg_text)

    # 模拟 OpenAI 兼容返回，确保 PromptEnvelope 不含 Key 且回复被自动规范化
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "```markdown\n## 第1题\n解得 \\(x = 2\\)。\n```"}}]},
        )

    orig_client = httpx.Client

    class _MockClient(orig_client):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(byok_client.httpx, "Client", _MockClient)
    result = byok_client.run_byok_task("formula_normalize", "解方程 x=2", data_dir=tmp_path)
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["auth"] == f"Bearer {secret_key}"
    assert secret_key not in json.dumps(result["envelope"])
    assert "$x = 2$" in result["parsed"]["markdown"]

    # 模拟上游返回含 Key 的错误信息，必须被脱敏成 ***
    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"invalid key {secret_key}")

    class _ErrClient(orig_client):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(err_handler), **kwargs)

    monkeypatch.setattr(byok_client.httpx, "Client", _ErrClient)
    with pytest.raises(ValueError) as exc_info:
        byok_client.run_byok_task("formula_normalize", "x=1", data_dir=tmp_path)
    assert secret_key not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_byok_gemini_header_and_url_safety(tmp_path: Path, mock_keyring, monkeypatch) -> None:
    secret_key = "AIzaSyTestSecretKey1234567890"
    byok_client.save_byok_config(
        {
            "enabled": True,
            "provider": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "model": "gemini-2.5-flash",
        },
        api_key=secret_key,
        data_dir=tmp_path,
    )
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["header_key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "## 第1题\n解得 $y=3$"}]}}]},
        )

    class _GeminiClient(httpx.Client):
        def __init__(self, *args, **kwargs):
            super().__init__(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(byok_client.httpx, "Client", _GeminiClient)
    res = byok_client.run_byok_task("condense_overflow", "## 第1题\n文字较长。\n$$y=3$$", data_dir=tmp_path)
    assert secret_key not in captured["url"]
    assert captured["header_key"] == secret_key
    assert "$y=3$" in res["parsed"]["markdown"]

    with pytest.raises(ValueError, match="仅允许 https"):
        byok_client.validate_byok_base_url("http://remote-host.example/v1")

    with pytest.raises(ValueError, match="非法字符或路径片段"):
        byok_client.ByokConfig(
            enabled=True,
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="../evil?key=leak",
        )


def test_ai_api_endpoints_end_to_end(tmp_path: Path, mock_keyring) -> None:
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    app = create_app(fonts_dir=fonts_dir, data_dir=tmp_path / "data")
    with TestClient(app) as client:
        r_env = client.post(
            "/api/ai/prompt-envelope",
            json={"task_kind": "formula_normalize", "source_text": "x^2 + 1 = 0"},
        )
        assert r_env.status_code == 200
        assert "# 任务指令（formula_normalize）" in r_env.json()["prompt_markdown"]

        r_parse = client.post(
            "/api/ai/parse-reply",
            json={"raw_reply": "\\[a/b\\]", "auto_convert_plain_math": False},
        )
        assert r_parse.status_code == 200
        assert "$$\na/b\n$$" in r_parse.json()["markdown"]

        r_save = client.post(
            "/api/ai/byok/config",
            json={
                "enabled": True,
                "provider": "openai_compatible",
                "base_url": "http://127.0.0.1:8080/v1",
                "model": "local-llm",
                "api_key": "sk-local-demo-1234567890",
            },
        )
        assert r_save.status_code == 200
        assert r_save.json()["has_api_key"] is True
        assert "api_key" not in r_save.json()

        r_get = client.get("/api/ai/byok/config")
        assert r_get.status_code == 200
        assert r_get.json()["has_api_key"] is True

        r_del = client.delete("/api/ai/byok/key?provider=openai_compatible")
        assert r_del.status_code == 200 and r_del.json()["deleted"] is True
        assert client.get("/api/ai/byok/config").json()["has_api_key"] is False
