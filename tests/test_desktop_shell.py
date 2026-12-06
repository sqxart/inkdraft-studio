"""验证桌面壳资源定位、无控制台 stdio 重定向、单实例互斥锁与随机端口内嵌服务生命周期。"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from studio_app import desktop_shell, launcher


def test_resource_root_and_frozen_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("INKDRAFT_FONTS_DIR", raising=False)
    root = Path(__file__).resolve().parents[1]
    assert launcher.resource_root() == root
    assert launcher.exe_dir() == root

    install_dir = tmp_path / "InkDraft"
    internal = install_dir / "_internal"
    dist = internal / "studio_app" / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "InkDraftStudio.exe"))

    assert launcher.exe_dir() == install_dir
    assert launcher.resource_root() == internal
    fonts_dir, static_dir = launcher.resolve_runtime_paths(data_dir=tmp_path / "user")
    assert fonts_dir == tmp_path / "user" / "fonts"
    assert static_dir == dist


def test_redirect_frozen_stdio_when_streams_are_none(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    log_path = desktop_shell.redirect_frozen_stdio(tmp_path)
    try:
        assert log_path == (tmp_path / "logs" / "app.log").resolve()
        print("frozen-stdout-ok")
        print("frozen-stderr-ok", file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        content = log_path.read_text(encoding="utf-8")
        assert "frozen-stdout-ok" in content
        assert "frozen-stderr-ok" in content
    finally:
        if desktop_shell._LOG_STREAM is not None:
            desktop_shell._LOG_STREAM.close()
            desktop_shell._LOG_STREAM = None


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
def test_single_instance_mutex_blocks_duplicate_and_releases() -> None:
    mutex_name = "Local\\InkDraftStudioTestMutex_" + str(id(test_single_instance_mutex_blocks_duplicate_and_releases))
    with desktop_shell.single_instance_mutex(mutex_name) as first:
        assert first is True
        with desktop_shell.single_instance_mutex(mutex_name) as second:
            assert second is False
    with desktop_shell.single_instance_mutex(mutex_name) as after_release:
        assert after_release is True


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
def test_mutex_creation_failure_stops_desktop_startup(tmp_path, monkeypatch) -> None:
    kernel32 = SimpleNamespace(CreateMutexW=Mock(return_value=None), CloseHandle=Mock())
    load_dll = Mock(return_value=kernel32)
    last_error = Mock(return_value=5)
    monkeypatch.setattr(desktop_shell.ctypes, "WinDLL", load_dll)
    monkeypatch.setattr(desktop_shell.ctypes, "get_last_error", last_error)
    show_message = Mock()
    monkeypatch.setattr(desktop_shell, "_show_message_box", show_message)

    assert desktop_shell.main(["--data-dir", str(tmp_path)]) == 1
    assert "无法建立单实例锁" in show_message.call_args.args[1]
    load_dll.assert_called_once_with("kernel32", use_last_error=True)
    last_error.assert_called_once_with()
    kernel32.CloseHandle.assert_not_called()


def test_desktop_shell_random_port_and_clean_exit(tmp_path: Path, monkeypatch) -> None:
    from urllib.parse import urlsplit

    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    data_dir = tmp_path / "data"
    health_file = tmp_path / "health.json"
    monkeypatch.setenv("INKDRAFT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("INKDRAFT_HEALTH_FILE", str(health_file))
    monkeypatch.setenv("INKDRAFT_SMOKE_CLOSE_AFTER_MS", "350")
    origin_check = Mock()
    opened_urls: list[str] = []

    def open_browser(opened_url):
        from urllib.request import Request, urlopen

        opened_urls.append(opened_url)
        parts = urlsplit(opened_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        request = Request(origin + "/api/health", headers={"Origin": origin})
        with urlopen(request, timeout=2) as response:
            origin_check(response.headers["Access-Control-Allow-Origin"])

    monkeypatch.setattr(desktop_shell.webbrowser, "open", open_browser)

    code = desktop_shell.main([
        "--allow-multi",
        "--browser-fallback",
        "--port", "0",
        "--fonts-dir", str(fonts_dir),
        "--data-dir", str(data_dir),
    ])
    assert code == 0
    health = json.loads(health_file.read_text(encoding="utf-8"))
    assert health["status"] == "ok"
    assert isinstance(health["port"], int) and health["port"] > 0
    assert len(opened_urls) == 1 and opened_urls[0].startswith(health["url"] + "/?v=")
    origin_check.assert_called_once_with(health["url"])


def test_build_launch_url_with_and_without_frontend_index(tmp_path: Path, monkeypatch) -> None:
    """验证启动 URL 在存在和缺失前端 index.html 时分别生成构建指纹或版本号回退。"""
    from hashlib import sha256
    from inkdraft_core import __version__

    dist = tmp_path / "dist"
    dist.mkdir()
    index_html = dist / "index.html"
    index_html.write_text("<html><body>v2</body></html>", encoding="utf-8")
    expected_digest = sha256(index_html.read_bytes()).hexdigest()[:8]
    assert desktop_shell.build_launch_url("http://127.0.0.1:8775/", dist) == (
        f"http://127.0.0.1:8775/?v={__version__}-{expected_digest}"
    )

    missing_dist = tmp_path / "missing-dist"
    assert desktop_shell.build_launch_url("http://127.0.0.1:8775", missing_dist) == (
        f"http://127.0.0.1:8775/?v={__version__}"
    )

    monkeypatch.setattr(launcher, "resolve_runtime_paths", lambda *_a, **_kw: (tmp_path / "fonts", dist))
    assert desktop_shell.build_launch_url("http://127.0.0.1:8775", data_dir=tmp_path / "data") == (
        f"http://127.0.0.1:8775/?v={__version__}-{expected_digest}"
    )


def test_desktop_defaults_to_stable_port_with_persistent_webview(tmp_path: Path, monkeypatch) -> None:
    """验证默认首选端口、数据目录优先级与 WebView2 持久化参数。"""
    from studio_app.backend import app as backend

    data_dir = tmp_path / "user"
    monkeypatch.setenv("INKDRAFT_DATA_DIR", str(tmp_path / "ignored"))
    monkeypatch.delenv("INKDRAFT_SMOKE_CLOSE_AFTER_MS", raising=False)
    monkeypatch.setattr(desktop_shell, "detect_webview2_runtime", lambda: "test")
    monkeypatch.setattr(desktop_shell, "wait_for_health", lambda *args, **kwargs: True)
    redirect = Mock()
    monkeypatch.setattr(desktop_shell, "redirect_frozen_stdio", redirect)
    create_app = Mock(wraps=backend.create_app)
    monkeypatch.setattr(backend, "create_app", create_app)
    original_bind = launcher._bind_listener
    bind = Mock(side_effect=lambda host, port, max_tries: original_bind(host, 0, max_tries=1))
    monkeypatch.setattr(launcher, "_bind_listener", bind)
    # 模拟 pywebview 的事件订阅，不创建实际窗口。
    event = type("WindowEvent", (), {"__iadd__": lambda self, handler: self})()
    window = SimpleNamespace(events=SimpleNamespace(closed=event, before_show=event))
    start = Mock()
    settings = {}
    create_window = Mock(side_effect=lambda *args, **kwargs: window if settings["ALLOW_DOWNLOADS"] else None)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=create_window, start=start, settings=settings))

    from urllib.parse import urlsplit
    from inkdraft_core import __version__

    assert desktop_shell.main(["--allow-multi", "--data-dir", str(data_dir)]) == 0
    bind.assert_called_once_with("127.0.0.1", 8775, max_tries=35)
    redirect.assert_called_once_with(data_dir.resolve())
    assert create_app.call_args.kwargs["data_dir"] == data_dir.resolve()
    launched_url = create_window.call_args.kwargs["url"]
    parsed_url = urlsplit(launched_url)
    assert parsed_url.scheme == "http" and parsed_url.hostname == "127.0.0.1"
    assert parsed_url.path == "/" and parsed_url.query.startswith(f"v={__version__}")
    assert desktop_shell.route_webview_url(launched_url, parsed_url.port) == "allow"
    assert (data_dir / "fonts").is_dir()
    assert (data_dir / "webview2").is_dir()
    assert settings["ALLOW_DOWNLOADS"] is True
    start.assert_called_once_with(gui="edgechromium" if desktop_shell.os.name == "nt" else None,
                                  private_mode=False, storage_path=str(data_dir.resolve() / "webview2"))


@pytest.mark.parametrize(("url", "options", "expected"), [
    ("http://127.0.0.1:8775/app", {}, "allow"),
    ("http://127.0.0.1:8775/?v=1.0.6-abcd1234", {}, "allow"),
    ("http://127.0.0.1:8775/frame", {"subframe": True}, "allow"),
    ("http://127.0.0.1:8775/app", {"new_window": True}, "external"),
    ("http://127.0.0.1:8776/app", {}, "external"),
    ("http://localhost:8775/app", {}, "external"),
    ("https://127.0.0.1:8775/app", {}, "external"),
    ("https://example.org", {"new_window": True}, "external"),
    ("http://127.0.0.1:bad/app", {}, "block"),
    ("http://127.0.0.1@example.org/", {}, "block"),
    ("about:srcdoc", {"subframe": True}, "allow"),
    ("about:srcdoc", {}, "block"),
    ("about:blank", {"new_window": True}, "block"),
    ("blob:http://127.0.0.1:8775/resource", {}, "block"),
    ("data:text/plain,example", {"subframe": True}, "block"),
    ("javascript:void(0)", {"new_window": True}, "block"),
])
def test_webview_url_routes(url, options, expected):
    assert desktop_shell.route_webview_url(url, 8775, **options) == expected


@pytest.mark.parametrize("initialized", [False, True])
def test_webview2_events_replace_default_popup_handler(initialized, monkeypatch):
    class Handlers(list):
        def __iadd__(self, handler):
            self.append(handler)
            return self

        def __isub__(self, handler):
            self.remove(handler)
            return self

    default_popup = Mock()
    open_browser = Mock()
    monkeypatch.setattr(desktop_shell.webbrowser, "open", open_browser)
    core = SimpleNamespace(NewWindowRequested=Handlers([default_popup]), FrameNavigationStarting=Handlers())
    control = SimpleNamespace(CoreWebView2=core if initialized else None, NavigationStarting=Handlers(),
                              CoreWebView2InitializationCompleted=Handlers())
    native = SimpleNamespace(webview=control, browser=SimpleNamespace(on_new_window_request=default_popup))
    desktop_shell._install_webview2_guards(native, 8775)
    if not initialized:
        control.CoreWebView2 = core
        control.CoreWebView2InitializationCompleted[0](control, SimpleNamespace(IsSuccess=True))

    local_frame = SimpleNamespace(Uri="about:srcdoc", Cancel=False)
    core.FrameNavigationStarting[0](core, local_frame)
    assert not local_frame.Cancel
    popup = SimpleNamespace(Uri="blob:http://127.0.0.1:8775/resource", Handled=False)
    core.NewWindowRequested[0](core, popup)
    assert popup.Handled
    outside = SimpleNamespace(Uri="https://example.org", Cancel=False)
    control.NavigationStarting[0](control, outside)
    assert outside.Cancel
    open_browser.assert_called_once_with(outside.Uri)
    default_popup.assert_not_called()


@pytest.fixture
def desktop_api(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(FileDialog=SimpleNamespace(SAVE=1, OPEN=2)))
    api = desktop_shell.DesktopApi()
    api._window = SimpleNamespace(create_file_dialog=Mock())
    return api, api._window.create_file_dialog


def test_desktop_native_file_results_and_json_filter(tmp_path, desktop_api):
    api, dialog = desktop_api
    path = tmp_path / "homework.inkdraft.json"
    dialog.return_value = (str(path),)
    assert api.save_project_file("homework", '{"标题":"作业"}') == {"saved": True, "path": str(path)}
    assert dialog.call_args.kwargs["save_filename"] == path.name
    assert api.open_project_file() == {"opened": True, "filename": path.name, "content": '{"标题":"作业"}'}
    dialog.return_value = str(path)
    assert api.save_binary_file("styles.json", "W10=") == {"saved": True, "path": str(path)}
    assert path.read_bytes() == b"[]"
    assert dialog.call_args.kwargs["file_types"] == ("JSON 数据 (*.json)", "所有文件 (*.*)")

    dialog.return_value = None
    assert api.save_project_file("homework", "{}") == {"saved": False, "cancelled": True}
    assert api.save_binary_file("styles.json", "W10=") == {"saved": False, "cancelled": True}
    assert api.open_project_file() == {"opened": False, "cancelled": True}


def test_desktop_native_file_errors_are_reported(tmp_path, desktop_api, monkeypatch):
    api, dialog = desktop_api
    dialog.return_value = (str(tmp_path),)

    def check(result, status, error):
        assert result[status] is False and result["cancelled"] is False and error in result["error"]

    check(api.save_project_file("homework", "{}"), "saved", "无法保存工程文件")
    check(api.save_binary_file("styles.json", "W10="), "saved", "无法保存导出文件")
    check(api.open_project_file(), "opened", "无法打开工程文件")
    dialog.side_effect = OSError("对话框故障")
    check(api.open_project_file(), "opened", "对话框故障")
    check(api.save_project_file("homework", "{}"), "saved", "对话框故障")
    check(api.save_binary_file("styles.json", "W10="), "saved", "对话框故障")
    dialog.side_effect = None

    monkeypatch.setattr(desktop_shell, "_MAX_BINARY_SAVE_BYTES", 4)
    monkeypatch.setattr(desktop_shell, "MAX_PROJECT_BYTES", 4)
    dialog.reset_mock()
    for payload in (b"12345", b"1234567"):
        data = base64.b64encode(payload).decode("ascii")
        check(api.save_binary_file("export.pdf", data), "saved", "超过桌面保存上限")
    check(api.save_binary_file("export.pdf", "!"), "saved", "Base64")
    check(api.save_project_file("homework", '"纸"'), "saved", "超过")
    dialog.assert_not_called()
    oversized = tmp_path / "too-large.json"
    oversized.write_bytes(b"12345")
    dialog.return_value = str(oversized)
    check(api.open_project_file(), "opened", "超过")
    oversized.write_bytes(b"\xff")
    check(api.open_project_file(), "opened", "UTF-8")


def test_frozen_source_sha_fallback_and_sqrt_render(tmp_path: Path, monkeypatch) -> None:
    """PyInstaller 冻结态下缺少磁盘 .py 源码时，哈希回退与 √ 渲染均应正常完成。"""
    import re
    from fastapi.testclient import TestClient

    from inkdraft_core import math_weight, native_root, style_loader, template
    from studio_app.backend.app import create_app

    missing_py = tmp_path / "_internal" / "inkdraft_core" / "missing.py"
    for mod in (native_root, style_loader, math_weight, template):
        monkeypatch.setattr(mod, "__file__", str(missing_py))
    math_weight.implementation.cache_clear()
    try:
        sha_pattern = re.compile(r"^[0-9a-f]{64}$")
        assert sha_pattern.match(native_root._implementation_sha())
        assert sha_pattern.match(style_loader._implementation()["sha256"])
        assert sha_pattern.match(math_weight.implementation()["sha256"])
        assert sha_pattern.match(template._module_sha(tmp_path / "missing_renderer.py"))

        mirror = Path(__file__).resolve().parents[1] / "assets" / "hardpen_sources"
        if (mirror / "MaokenYingBiKaiShuJ_0.20.ttf").is_file() and (mirror / "ChenYuluoyan-2.0-Thin.ttf").is_file():
            monkeypatch.setenv("INKDRAFT_OFL_MIRROR_DIRS", str(mirror))
            with TestClient(create_app(tmp_path / "fonts", tmp_path / "missing-dist", tmp_path / "data")) as api:
                assert api.post("/api/fonts/catalog/maoken/download").status_code == 200
                assert api.post("/api/fonts/catalog/chenyuluoyan/download").status_code == 200
                resp = api.post("/api/freeform/render", json={
                    "markdown": "# 姓名：测试\n\n## 1. 根式验证\n计算 $\\sqrt{x + 1}$ 的值。",
                    "body_font_id": "maoken",
                    "math_font_id": "chenyuluoyan",
                })
                assert resp.status_code == 200, resp.text
                assert resp.json()["page_count"] >= 1
    finally:
        math_weight.implementation.cache_clear()


def test_app_file_not_found_distinguishes_fonts_from_other_files(tmp_path: Path) -> None:
    """区分缺失字体文件与缺失其他运行文件，且不向客户端泄露本机绝对路径。"""
    from fastapi.testclient import TestClient

    from studio_app.backend.app import create_app

    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    app = create_app(fonts_dir, tmp_path / "missing-dist", tmp_path / "data")

    @app.get("/api/_test-raise-font-missing")
    def _raise_font():
        raise FileNotFoundError(2, "No such file", str(fonts_dir / "ChenYuluoyan-2.0-Thin.ttf"))

    @app.get("/api/_test-raise-internal-missing")
    def _raise_internal():
        raise FileNotFoundError(2, "No such file", str(tmp_path / "secret_dir" / "native_root.py"))

    with TestClient(app) as api:
        font_resp = api.get("/api/_test-raise-font-missing")
        assert font_resp.status_code == 404
        assert font_resp.json()["detail"] == "工作室字体文件不存在"

        other_resp = api.get("/api/_test-raise-internal-missing")
        assert other_resp.status_code == 404
        detail = other_resp.json()["detail"]
        assert "工作室运行所需文件不存在" in detail
        assert "native_root.py" in detail
        assert "secret_dir" not in detail
        assert str(tmp_path) not in detail

