"""InkDraft Studio 独立桌面窗口启动器（pywebview + 单实例 Mutex + 冻结安全日志与优雅退出）。"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import logging
import os
import sys
import threading
import webbrowser
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Literal
from urllib.parse import urlsplit

from inkdraft_core.project_store import MAX_PROJECT_BYTES, get_user_data_dir

_MAX_BINARY_SAVE_BYTES = 64 * 1024 * 1024
_LOG_STREAM = None
_MUTEX_NAME = "Local\\InkDraftStudioSingleInstanceMutex"


def redirect_frozen_stdio(data_dir: Path | str | None = None) -> Path | None:
    """在 `console=False` 冻结运行且 stdio 为 None 时重定向到 `%LOCALAPPDATA%\\InkDraft\\logs\\app.log`。"""
    global _LOG_STREAM
    if sys.stdout is not None and sys.stderr is not None and not getattr(sys, "frozen", False):
        return None
    logs_dir = get_user_data_dir(data_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "app.log"
    try:
        if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
            backup = logs_dir / "app.log.1"
            log_path.replace(backup)
    except OSError:
        pass
    stream = log_path.open("a", encoding="utf-8", errors="replace", buffering=1)
    _LOG_STREAM = stream
    if sys.stdout is None or getattr(sys, "frozen", False):
        sys.stdout = stream
    if sys.stderr is None or getattr(sys, "frozen", False):
        sys.stderr = stream
    return log_path


_LOG = logging.getLogger("inkdraft.desktop")


def _show_message_box(title: str, text: str, flags: int = 0x40) -> None:
    """Windows 原生提示弹窗（无控制台模式下友好反馈）。"""
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, text, title, flags)
            return
        except Exception:
            pass
    print(f"[{title}] {text}", file=sys.stderr)


@contextmanager
def single_instance_mutex(name: str = _MUTEX_NAME, *, enabled: bool = True):
    """Windows Named Mutex 单实例保护，防重复双击同时写入同一用户目录。"""
    if not enabled or os.name != "nt":
        yield True
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateMutexW(None, False, name)
    already_exists = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    if not handle:
        yield None
        return
    try:
        yield not already_exists
    finally:
        kernel32.CloseHandle(handle)


def detect_webview2_runtime() -> str | None:
    """检测本机是否已安装 Microsoft Edge WebView2 Runtime（只读注册表，不捆绑安装包）。"""
    if os.name != "nt":
        return None
    import winreg

    client_guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{client_guid}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{client_guid}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{client_guid}"),
    )
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                version, _ = winreg.QueryValueEx(key, "pv")
                if isinstance(version, str) and version.strip() and version.strip() != "0.0.0.0":
                    return version.strip()
        except OSError:
            continue
    return None


def wait_for_health(host: str, port: int, timeout_s: float = 15.0) -> bool:
    """轮询本地 FastAPI `/api/health` 直到返回 200 OK。"""
    deadline = monotonic() + timeout_s
    while monotonic() < deadline:
        conn = HTTPConnection(host, port, timeout=0.6)
        try:
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            if resp.status == 200:
                payload = json.loads(resp.read())
                if isinstance(payload, dict) and payload.get("status") == "ok":
                    return True
        except (OSError, HTTPException, ValueError):
            pass
        finally:
            conn.close()
        sleep(0.1)
    return False


def route_webview_url(
    url: str, port: int, *, new_window: bool = False, subframe: bool = False,
) -> Literal["allow", "external", "block"]:
    """决定请求可留在桌面窗口、交给系统浏览器，还是直接拦截。"""
    if subframe and not new_window and url == "about:srcdoc":
        return "allow"
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return "block"
        target_port = parsed.port
        if target_port is None:
            target_port = 80 if parsed.scheme == "http" else 443
        if parsed.username is not None or parsed.password is not None:
            return "block"
        if not new_window and parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and target_port == port:
            return "allow"
    except ValueError:
        return "block"
    return "external"


def build_launch_url(
    base_url: str,
    static_dir: Path | None = None,
    *,
    fonts_dir: Path | None = None,
    data_dir: Path | None = None,
) -> str:
    """构造带版本号与前端构建指纹的启动 URL，防止 WebView2 或浏览器命中历史磁盘缓存。"""
    from inkdraft_core import __version__

    from .launcher import resolve_runtime_paths

    root = base_url.rstrip("/")
    try:
        if static_dir is not None:
            resolved_static = Path(static_dir).resolve()
        else:
            _, resolved_static = resolve_runtime_paths(fonts_dir, static_dir, data_dir=data_dir)
        index_path = resolved_static / "index.html"
        if index_path.is_file():
            digest = hashlib.sha256(index_path.read_bytes()).hexdigest()[:8]
            return f"{root}/?v={__version__}-{digest}"
    except (OSError, ValueError):
        pass
    return f"{root}/?v={__version__}"


def _install_webview2_guards(native: Any, port: int) -> None:
    """在 WinForms 的界面线程中接管 WebView2 导航与新窗口事件。"""
    control = native.webview

    def navigate(_sender, args, *, subframe=False):
        url = str(args.Uri)
        route = route_webview_url(url, port, subframe=subframe)
        if route != "allow":
            args.Cancel = True
            if route == "external":
                webbrowser.open(url)

    def navigate_frame(sender, args):
        navigate(sender, args, subframe=True)

    def open_window(_sender, args):
        args.Handled = True
        url = str(args.Uri)
        if route_webview_url(url, port, new_window=True) == "external":
            webbrowser.open(url)

    def attach(core):
        # pywebview 的默认回调会把任意 URI 传给浏览器，须移除后再挂载。
        core.NewWindowRequested -= native.browser.on_new_window_request
        core.NewWindowRequested += open_window
        core.FrameNavigationStarting += navigate_frame

    def on_initialized(sender, args):
        if args.IsSuccess:
            attach(sender.CoreWebView2)

    control.NavigationStarting += navigate
    if control.CoreWebView2 is None:
        control.CoreWebView2InitializationCompleted += on_initialized
    else:
        attach(control.CoreWebView2)


class DesktopApi:
    """暴露给前端 `window.pywebview.api` 的原生系统文件对话框桥接。"""

    def __init__(self) -> None:
        # 使用下划线前缀避免 pywebview 序列化 js_api 时反射遍历 WinForms Window 对象。
        self._window: Any = None

    def _dialog_enum(self, webview_mod: Any, kind: str) -> Any:
        fd = getattr(webview_mod, "FileDialog", None)
        if fd is not None and hasattr(fd, kind):
            return getattr(fd, kind)
        return getattr(webview_mod, f"{kind}_DIALOG")

    @staticmethod
    def _file_error(action: str, error: str) -> dict[str, Any]:
        return {action: False, "cancelled": False, "error": error}

    def save_project_file(self, filename: str, content_json: str) -> dict[str, Any]:
        import webview

        if self._window is None:
            return self._file_error("saved", "桌面保存窗口尚未就绪。")
        if not isinstance(filename, str) or not isinstance(content_json, str):
            return self._file_error("saved", "工程文件名或内容格式无效。")
        safe_name = Path(filename).name or "project.inkdraft.json"
        if not safe_name.endswith(".inkdraft.json"):
            safe_name += ".inkdraft.json"
        try:
            content = content_json.encode("utf-8")
            if len(content) > MAX_PROJECT_BYTES:
                return self._file_error("saved", f"工程文件超过 {MAX_PROJECT_BYTES // (1024 * 1024)} MB 上限。")
            result = self._window.create_file_dialog(
                self._dialog_enum(webview, "SAVE"),
                save_filename=safe_name,
                file_types=("InkDraft 工程 (*.inkdraft.json;*.json)", "所有文件 (*.*)"),
            )
            if not result:
                return {"saved": False, "cancelled": True}
            target = Path(result[0] if isinstance(result, (list, tuple)) else result)
            target.write_bytes(content)
        except UnicodeEncodeError:
            return self._file_error("saved", "工程内容无法编码为 UTF-8。")
        except OSError as exc:
            return self._file_error("saved", f"无法保存工程文件：{exc.strerror or exc}")
        return {"saved": True, "path": str(target)}

    def open_project_file(self) -> dict[str, Any]:
        import webview

        if self._window is None:
            return self._file_error("opened", "桌面文件窗口尚未就绪。")
        try:
            result = self._window.create_file_dialog(
                self._dialog_enum(webview, "OPEN"),
                allow_multiple=False,
                file_types=("InkDraft 工程 (*.inkdraft.json;*.json)", "所有文件 (*.*)"),
            )
            if not result:
                return {"opened": False, "cancelled": True}
            target = Path(result[0] if isinstance(result, (list, tuple)) else result)
            with target.open("rb") as file:
                raw = file.read(MAX_PROJECT_BYTES + 1)
            if len(raw) > MAX_PROJECT_BYTES:
                return self._file_error("opened", f"工程文件超过 {MAX_PROJECT_BYTES // (1024 * 1024)} MB 上限。")
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return self._file_error("opened", "工程文件必须使用 UTF-8 编码。")
        except OSError as exc:
            return self._file_error("opened", f"无法打开工程文件：{exc.strerror or exc}")
        return {
            "opened": True,
            "filename": target.name,
            "content": content,
        }

    def save_binary_file(self, filename: str, base64_data: str, kind_label: str = "") -> dict[str, Any]:
        import binascii
        import webview

        if self._window is None:
            return self._file_error("saved", "桌面保存窗口尚未就绪。")
        if not isinstance(filename, str) or not isinstance(base64_data, str):
            return self._file_error("saved", "导出文件名或内容格式无效。")
        size_error = f"导出文件超过桌面保存上限（{_MAX_BINARY_SAVE_BYTES // (1024 * 1024)} MB），请降低分辨率或拆分文档。"
        max_b64_len = 4 * ((_MAX_BINARY_SAVE_BYTES + 2) // 3)
        if len(base64_data) > max_b64_len:
            return self._file_error("saved", size_error)
        try:
            raw_bytes = base64.b64decode(base64_data, validate=True)
        except (binascii.Error, ValueError):
            return self._file_error("saved", "导出内容的 Base64 编码无效。")
        if len(raw_bytes) > _MAX_BINARY_SAVE_BYTES:
            return self._file_error("saved", size_error)
        safe_name = Path(filename).name or "export.bin"
        file_filter = {
            ".pdf": "PDF 文档 (*.pdf)",
            ".zip": "ZIP 压缩包 (*.zip)",
            ".md": "Markdown 文档 (*.md)",
            ".json": "JSON 数据 (*.json)",
        }.get(Path(safe_name).suffix.lower())
        file_types = (file_filter, "所有文件 (*.*)") if file_filter else ("所有文件 (*.*)",)
        try:
            result = self._window.create_file_dialog(
                self._dialog_enum(webview, "SAVE"),
                save_filename=safe_name,
                file_types=file_types,
            )
            if not result:
                return {"saved": False, "cancelled": True}
            target = Path(result[0] if isinstance(result, (list, tuple)) else result)
            target.write_bytes(raw_bytes)
        except OSError as exc:
            return self._file_error("saved", f"无法保存导出文件：{exc.strerror or exc}")
        return {"saved": True, "path": str(target)}


def _write_smoke_health(path_str: str | None, payload: dict[str, Any]) -> None:
    if not path_str:
        return
    try:
        out = Path(path_str)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    """桌面壳主入口：单实例锁 -> 重定向日志 -> 启动内嵌 FastAPI -> 打开 pywebview 窗口 -> 优雅退出。"""
    parser = argparse.ArgumentParser(description="启动 InkDraft Studio 桌面客户端")
    parser.add_argument("--host", default="127.0.0.1", help="本地监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, help="指定监听端口，0 由系统分配；省略时从 8775 顺延")
    parser.add_argument("--fonts-dir", type=Path, help="覆盖字体目录")
    parser.add_argument("--static-dir", type=Path, help="覆盖前端构建目录")
    parser.add_argument("--data-dir", type=Path, help="覆盖用户数据目录")
    parser.add_argument("--browser-fallback", action="store_true", help="强制使用系统浏览器降级启动")
    parser.add_argument("--allow-multi", action="store_true", help="跳过单实例互斥锁（仅限测试）")
    args = parser.parse_args(argv)
    data_dir = get_user_data_dir(args.data_dir)
    redirect_frozen_stdio(data_dir)

    with single_instance_mutex(enabled=not args.allow_multi) as acquired:
        if acquired is None:
            _show_message_box("InkDraft Studio 启动失败", "无法建立单实例锁。请检查系统权限后重试。")
            return 1
        if acquired is False:
            _show_message_box(
                "InkDraft Studio",
                "InkDraft Studio 已经在运行中。\n如需多开请先关闭现有窗口。",
            )
            return 0

        import uvicorn

        from .backend.app import create_app
        from .launcher import _bind_listener

        # 默认优先保留浏览器源地址，显式端口由调用方决定。
        listener = _bind_listener(args.host, 8775 if args.port is None else args.port,
                                  max_tries=35 if args.port is None else 1)
        bound_host, bound_port = listener.getsockname()[:2]
        try:
            app_instance = create_app(
                fonts_dir=args.fonts_dir,
                static_dir=args.static_dir,
                data_dir=data_dir,
                allowed_ports=(bound_port,),
            )
        except BaseException:
            listener.close()
            raise
        url = f"http://{bound_host}:{bound_port}"

        config = uvicorn.Config(
            app_instance,
            host=bound_host,
            port=bound_port,
            log_config=None,
            access_log=False,
            timeout_keep_alive=2,
            timeout_graceful_shutdown=1,
        )
        server = uvicorn.Server(config)
        # 在独立线程中接管信号处理以免干扰主 GUI 线程
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        def _serve() -> None:
            with listener:
                server.run(sockets=[listener])

        server_thread = threading.Thread(target=_serve, name="InkDraftFastAPI", daemon=False)
        server_thread.start()

        try:
            if not wait_for_health(bound_host, bound_port, timeout_s=15.0):
                _LOG.error("内嵌服务在 15 秒内未通过健康检查：%s", url)
                _show_message_box("InkDraft Studio 启动失败", f"本地渲染服务启动超时（{url}）。请检查日志。")
                return 1

            print(f"[InkDraftDesktop] ready url={url} pid={os.getpid()}", flush=True)
            _write_smoke_health(
                os.environ.get("INKDRAFT_HEALTH_FILE"),
                {"status": "ok", "url": url, "port": bound_port, "pid": os.getpid()},
            )
            launch_url = build_launch_url(
                url,
                args.static_dir,
                fonts_dir=args.fonts_dir,
                data_dir=data_dir,
            )

            webview_ver = detect_webview2_runtime() if os.name == "nt" else "system"
            use_browser = args.browser_fallback or (os.name == "nt" and webview_ver is None)
            if not use_browser:
                try:
                    import webview
                except ImportError:
                    use_browser = True

            if use_browser:
                if os.name == "nt" and webview_ver is None and not args.browser_fallback:
                    _show_message_box(
                        "InkDraft Studio 提示",
                        "未检测到 Microsoft Edge WebView2 Runtime。\n"
                        "将改用系统默认浏览器打开工作台（可从微软官网免费安装 WebView2 获取独立窗口体验）。",
                    )
                webbrowser.open(launch_url)
                smoke_ms = os.environ.get("INKDRAFT_SMOKE_CLOSE_AFTER_MS")
                if smoke_ms:
                    sleep(max(0.2, int(smoke_ms) / 1000.0))
                else:
                    try:
                        while server_thread.is_alive():
                            server_thread.join(timeout=0.5)
                    except KeyboardInterrupt:
                        pass
                return 0

            import webview

            webview.settings["ALLOW_DOWNLOADS"] = True
            api_bridge = DesktopApi()
            window = webview.create_window(
                "InkDraft Studio",
                url=launch_url,
                js_api=api_bridge,
                width=1360,
                height=860,
                min_size=(960, 640),
            )
            api_bridge._window = window

            if os.name == "nt":
                def _before_show() -> None:
                    _install_webview2_guards(window.native, bound_port)

                window.events.before_show += _before_show

            def _on_closed() -> None:
                server.should_exit = True

            window.events.closed += _on_closed

            smoke_ms = os.environ.get("INKDRAFT_SMOKE_CLOSE_AFTER_MS")
            if smoke_ms:
                delay_s = max(0.3, int(smoke_ms) / 1000.0)

                def _auto_close() -> None:
                    sleep(delay_s)
                    try:
                        window.destroy()
                    except Exception:
                        server.should_exit = True

                threading.Thread(target=_auto_close, name="InkDraftSmokeClose", daemon=True).start()

            # 使用同一用户目录保存 WebView2 配置和浏览器存储。
            storage = data_dir / "webview2"
            storage.mkdir(parents=True, exist_ok=True)
            webview.start(gui="edgechromium" if os.name == "nt" else None,
                          private_mode=False, storage_path=str(storage))
            print("[InkDraftDesktop] window closed, stopping server", flush=True)
            return 0
        finally:
            server.should_exit = True
            server_thread.join(timeout=2.0)
            if server_thread.is_alive():
                server.force_exit = True
                server_thread.join(timeout=2.0)
            print("[InkDraftDesktop] shutdown complete", flush=True)
            logging.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
