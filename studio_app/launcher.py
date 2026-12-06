"""定位运行资源、启动本地服务，并在健康检查通过后打开浏览器。"""

import argparse
import json
import os
import socket
import sys
import threading
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic, sleep


def exe_dir() -> Path:
    """返回可执行文件所在目录（源码态返回仓库根目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    """返回随包只读资源根目录（PyInstaller 6 冻结态为 `_internal/` 即 `sys._MEIPASS`）。"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", exe_dir())).resolve()
    return Path(__file__).resolve().parents[1]


def resolve_runtime_paths(fonts_dir: Path | None = None, static_dir: Path | None = None,
                          data_dir: Path | None = None) -> tuple[Path, Path]:
    """返回字体目录与前端构建目录，兼容源码和 PyInstaller 6 `_internal/` 结构。"""
    from inkdraft_core.font_registry import get_fonts_dir

    package = Path(__file__).resolve().parent
    root = exe_dir()
    bundle = resource_root()
    if getattr(sys, "frozen", False):
        candidates = (
            bundle / "studio_app" / "frontend" / "dist",
            bundle / "frontend" / "dist",
            root / "studio_app" / "frontend" / "dist",
        )
    else:
        candidates = (package / "frontend" / "dist",)

    static = Path(static_dir) if static_dir is not None else next(
        (path for path in candidates if (path / "index.html").is_file()), candidates[0])
    return get_fonts_dir(fonts_dir, data_dir=data_dir), static.resolve()


def _bind_listener(host: str, preferred_port: int, max_tries: int = 35) -> socket.socket:
    """保留第一个可用监听套接字，传入 0 时由系统分配端口。"""
    if not 0 <= preferred_port <= 65535 or max_tries < 1:
        raise ValueError("端口须在 0 到 65535 之间，尝试次数须为正整数")
    bind_host = "127.0.0.1" if host.lower() == "localhost" else host
    for port in range(preferred_port, min(preferred_port + max_tries, 65536)):
        addresses = socket.getaddrinfo(bind_host, port, type=socket.SOCK_STREAM)
        for family, kind, protocol, _, address in addresses:
            server = socket.socket(family, kind, protocol)
            try:
                if os.name == "nt":
                    server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                server.bind(address)
                server.listen()
                return server
            except OSError:
                server.close()
    raise OSError(f"从端口 {preferred_port} 开始未找到可用端口")


def find_available_port(host: str, preferred_port: int, max_tries: int = 35) -> int:
    """查询当前可用端口。启动服务时直接持有监听套接字。"""
    with _bind_listener(host, preferred_port, max_tries) as server:
        return server.getsockname()[1]


def _open_when_ready(host: str, port: int, url: str) -> None:
    deadline = monotonic() + 15
    while monotonic() < deadline:
        connection = HTTPConnection(host, port, timeout=0.5)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            if response.status == 200:
                detail = json.loads(response.read())
                if isinstance(detail, dict) and detail.get("status") == "ok" and detail.get("app") == "InkDraft Studio":
                    webbrowser.open(url)
                    return
        except (OSError, HTTPException, ValueError):
            pass
        finally:
            connection.close()
        sleep(0.15)


def main(argv: list[str] | None = None) -> None:
    """解析命令行参数并运行桌面工作室。"""
    parser = argparse.ArgumentParser(description="启动 InkDraft Studio 本地工作室")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8775, help="首选端口，默认 8775")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--fonts-dir", type=Path, help="覆盖工作室字体目录")
    parser.add_argument("--static-dir", type=Path, help="覆盖前端构建目录")
    parser.add_argument("--data-dir", type=Path, help="覆盖用户数据目录")
    args = parser.parse_args(argv)

    import uvicorn

    from .backend.app import create_app

    try:
        listener = _bind_listener(args.host, args.port)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

    with listener:
        bound_host, port = listener.getsockname()[:2]
        try:
            app = create_app(args.fonts_dir, args.static_dir, data_dir=args.data_dir, allowed_ports=(port,))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        probe_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bound_host, bound_host)
        browser_host = "localhost" if probe_host == "::1" else probe_host
        url_host = f"[{browser_host}]" if ":" in browser_host else browser_host
        url = f"http://{url_host}:{port}"
        print(f"InkDraft Studio 已选择本地地址 {url}，按 Ctrl+C 退出。", flush=True)
        if not args.no_browser:
            threading.Thread(target=_open_when_ready, args=(probe_host, port, url), daemon=True).start()
        config = uvicorn.Config(app, host=args.host, port=port, log_level="info")
        uvicorn.Server(config).run(sockets=[listener])
