"""Run the Windows workbench from an existing or freshly provisioned .venv."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
from http.client import HTTPConnection, HTTPException
import importlib
from importlib.metadata import PackageNotFoundError, version
import json
import msvcrt
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
DEPS_STAMP = ROOT / ".venv" / ".examnotebook-deps.stamp"
HOST = "127.0.0.1"
PORTS = (8146, *range(8148, 8156))


def note(message: str) -> None:
    print(message, flush=True)


def run(*args: str) -> None:
    subprocess.run(args, cwd=ROOT, check=True)


def find_dependency_mismatches() -> list[str]:
    importlib.invalidate_caches()
    try:
        from packaging.requirements import Requirement
    except ImportError:
        return ["packaging (未安装)"]

    mismatches: list[str] = []
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        pin = line.partition("#")[0].strip()
        if not pin or pin.startswith(("-r", "--")):
            continue
        req = Requirement(pin)
        if req.marker and not req.marker.evaluate():
            continue
        try:
            installed = version(req.name)
        except PackageNotFoundError:
            mismatches.append(f"{req.name} (未安装，期望 {req.specifier or '任意版本'})")
            continue
        if req.specifier and not req.specifier.contains(installed, prereleases=True):
            mismatches.append(f"{req.name} (当前 {installed}，期望 {req.specifier})")
    return mismatches


def _deps_fingerprint() -> str:
    req_bytes = REQUIREMENTS.read_bytes()
    site_dir = Path(sys.executable).resolve().parents[1] / "Lib" / "site-packages"
    site_sig = "missing"
    if site_dir.is_dir():
        try:
            # Walk non-__pycache__ directories in site-packages so deleting/replacing files inside
            # an installed package (e.g. mypkg/core.py) updates parent dir mtime and invalidates the cache.
            dir_entries: list[str] = []
            stack = [site_dir]
            while stack:
                current = stack.pop()
                with os.scandir(current) as entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name == "__pycache__":
                                continue
                            rel = os.path.relpath(entry.path, site_dir)
                            dir_entries.append(f"{rel}:{entry.stat(follow_symlinks=False).st_mtime_ns}")
                            stack.append(Path(entry.path))
            dir_entries.sort()
            site_sig = f"{site_dir.stat().st_mtime_ns}|{len(dir_entries)}|{'|'.join(dir_entries)}"
        except OSError:
            site_sig = str(site_dir.stat().st_mtime_ns)
    raw = f"{sys.version_info[:3]}|{sys.executable}|{site_sig}|".encode("utf-8") + req_bytes
    return hashlib.sha256(raw).hexdigest()


def python_dependencies_ready() -> bool:
    try:
        if DEPS_STAMP.is_file() and DEPS_STAMP.read_text(encoding="utf-8").strip() == _deps_fingerprint():
            return True
    except (OSError, UnicodeDecodeError):
        pass
    ok = not find_dependency_mismatches()
    if ok:
        try:
            DEPS_STAMP.write_text(_deps_fingerprint(), encoding="utf-8")
        except OSError:
            pass
    return ok


def prepare_python() -> None:
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError("项目需要 Python 3.12，请将现有 .venv 改名后重新启动。")
    if python_dependencies_ready():
        return

    note("正在安装项目所需的 Python 依赖…")
    uv = shutil.which("uv.exe")
    if uv:
        run(uv, "pip", "install", "--python", sys.executable, "-r", str(REQUIREMENTS))
    else:
        try:
            version("pip")
        except PackageNotFoundError:
            run(sys.executable, "-m", "ensurepip")
        run(sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(REQUIREMENTS))
    mismatches = find_dependency_mismatches()
    if mismatches:
        detail = "；".join(mismatches[:5])
        if len(mismatches) > 5:
            detail += f" 等 {len(mismatches)} 项"
        raise RuntimeError(f"Python 依赖与 backend/requirements.txt 不一致：{detail}。")
    try:
        DEPS_STAMP.write_text(_deps_fingerprint(), encoding="utf-8")
    except OSError:
        pass


def _max_mtime_ns(directory: Path) -> int | None:
    """Return latest mtime across directories and non-test source files, or None on scan error."""
    latest = 0
    stack = [directory]
    while stack:
        current = stack.pop()
        try:
            dir_mtime = current.stat().st_mtime_ns
            if dir_mtime > latest:
                latest = dir_mtime
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif not entry.name.endswith((".test.ts", ".test.tsx", ".spec.ts")):
                        mtime = entry.stat(follow_symlinks=False).st_mtime_ns
                        if mtime > latest:
                            latest = mtime
        except OSError:
            return None
    return latest


def frontend_is_current() -> bool:
    index = FRONTEND / "dist/index.html"
    assets = FRONTEND / "dist/assets"
    if not index.is_file() or not assets.is_dir() or not any(assets.glob("*.js")):
        return False
    built_at = index.stat().st_mtime_ns
    for name in ("index.html", "package.json", "package-lock.json", "tsconfig.json", "vite.config.ts"):
        path = FRONTEND / name
        if path.exists() and path.stat().st_mtime_ns > built_at:
            return False
    for path in FRONTEND.glob(".env*"):
        if path.exists() and path.stat().st_mtime_ns > built_at:
            return False
    for folder in (FRONTEND / "src", FRONTEND / "public"):
        if folder.is_dir():
            folder_mtime = _max_mtime_ns(folder)
            if folder_mtime is None or folder_mtime > built_at:
                return False
    return True


def prepare_frontend() -> None:
    if frontend_is_current():
        return
    node = shutil.which("node.exe")
    npm = shutil.which("npm.cmd")
    if not node or not npm:
        raise RuntimeError("构建前端需要 Node.js 22.12 或更新版本和 npm。安装后请重新启动。")
    major, minor, _ = map(int, subprocess.check_output([node, "--version"], text=True).strip()[1:].split("."))
    if (major != 20 or minor < 19) and (major, minor) < (22, 12):
        raise RuntimeError("Node.js 版本过旧，前端需要 Node.js 20.19 或 22.12 及以上的受支持版本。")

    dependencies = FRONTEND / "node_modules"
    installed_lock = dependencies / ".package-lock.json"
    manifests = (FRONTEND / "package.json", FRONTEND / "package-lock.json")
    if (
        not installed_lock.is_file()
        or installed_lock.stat().st_mtime_ns < max(path.stat().st_mtime_ns for path in manifests)
        or not all((dependencies / ".bin" / name).is_file() for name in ("tsc.cmd", "vite.cmd"))
    ):
        note("正在安装前端依赖…")
        run(npm, "--prefix", "frontend", "ci", "--include=dev", "--no-audit", "--no-fund")
    note("正在构建前端…")
    run(npm, "--prefix", "frontend", "run", "build")
    if not frontend_is_current():
        raise RuntimeError("前端构建完成后找不到有效的构建产物，请检查 frontend/dist。")


def _port_is_in_use(port: int) -> bool:
    """Fast sub-millisecond check: if bind succeeds, no server is listening on this port."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((HOST, port))
        return False
    except OSError:
        return True
    finally:
        probe.close()


def running_url(port: int) -> str | None:
    if not _port_is_in_use(port):
        return None
    with closing(HTTPConnection(HOST, port, timeout=0.5)) as client:
        try:
            client.request("GET", "/api/v1/health")
            response = client.getresponse()
            if response.status != 200:
                return None
            health = json.loads(response.read(4096))
        except (OSError, HTTPException, ValueError):
            return None
    if (
        isinstance(health, dict)
        and (health.get("status") == "ready" or health.get("demo") == "ready")
        and "subscription_ready" in health
    ):
        return f"http://{HOST}:{port}/"
    return None


def announce(url: str, open_browser: bool) -> None:
    note(f"工作台地址 {url}")
    if open_browser and not webbrowser.open(url):
        note("未能自动打开浏览器，可以点击终端中的工作台地址。")


def acquire_launch_lock(lock, open_browser: bool) -> bool:
    deadline = time.monotonic() + 120
    while True:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError as error:
            for port in PORTS:
                if url := running_url(port):
                    announce(url, open_browser)
                    return False
            if time.monotonic() >= deadline:
                raise RuntimeError("另一个启动窗口仍在准备工作台，请查看该窗口。") from error
            time.sleep(0.5)


def bind_local_port() -> socket.socket:
    for port in PORTS:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((HOST, port))
            listener.listen()
            return listener
        except OSError:
            listener.close()
    raise RuntimeError("工作台的本机端口均被占用，请关闭一个占用进程后重新启动。")


def configure_local_features() -> None:
    from backend.workspace.common import WorkspaceError
    from backend.workspace.knowledge.provider import (
        WORKSPACE_RESPONSES_ENV,
        is_responses_available,
        is_visual_review_available,
    )
    from backend.workspace.knowledge.vision import (
        WORKSPACE_VISION_MODEL_ENV,
        WORKSPACE_VISUAL_REVIEW_ENV,
    )
    from backend.workspace.office_preview import discover_soffice

    os.environ.setdefault(WORKSPACE_RESPONSES_ENV, "1")
    if is_responses_available():
        os.environ.setdefault(WORKSPACE_VISUAL_REVIEW_ENV, "1")
        os.environ.setdefault(WORKSPACE_VISION_MODEL_ENV, "gpt-6-luna")
        mode = "订阅回答和按轮视觉复核" if is_visual_review_available() else "订阅回答"
        note(f"{mode}可在会话中选择。")
    else:
        note("启动离线工作台。")
    def _probe_soffice_bg() -> None:
        try:
            discover_soffice()
        except WorkspaceError as error:
            note(f"Office 分页预览暂不可用。{error.message}")

    threading.Thread(target=_probe_soffice_bg, daemon=True).start()


def serve(listener: socket.socket, open_browser: bool) -> None:
    import uvicorn

    port = listener.getsockname()[1]
    url = f"http://{HOST}:{port}/"
    server = uvicorn.Server(uvicorn.Config("backend.app:app", host=HOST, port=port, access_log=False))
    stopped = threading.Event()

    def open_when_ready() -> None:
        while not stopped.wait(0.1):
            if server.started:
                announce(url, open_browser)
                return

    note("正在启动工作台。可在此窗口按 Ctrl+C 停止服务。")
    threading.Thread(target=open_when_ready, daemon=True).start()
    try:
        server.run(sockets=[listener])
    finally:
        stopped.set()
    if not server.started:
        raise RuntimeError("工作台启动失败，请查看上方日志。")


def main(open_browser: bool) -> None:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    with (ROOT / ".venv/.examnotebook-launch.lock").open("a+b") as lock:
        lock.seek(0)
        if not acquire_launch_lock(lock, open_browser):
            return
        for port in PORTS:
            if url := running_url(port):
                announce(url, open_browser)
                return
        prepare_python()
        prepare_frontend()
        configure_local_features()
        with bind_local_port() as listener:
            serve(listener, open_browser)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="start the service without opening a browser")
    args = parser.parse_args()
    try:
        main(open_browser=not args.no_browser)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"启动失败：{error}")
