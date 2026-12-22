"""Opt-in Windows acceptance. Run with project Python and psutil. Never reuse real profiles."""
import ctypes
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time

import httpx
from PIL import Image
import win32con
import win32gui
import win32process
import win32ui
import psutil

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

ROOT = Path(__file__).resolve().parents[2]
BIN = "bin/Release/net10.0-windows/win-x64"
DEV = ROOT / "desktop" / BIN / "ExamNotebook.exe"
CHECKS = ROOT / "desktop/tests" / BIN / "DesktopChecks.exe"


def until(check, label, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(.1)
    raise TimeoutError(label)


def windows(pid):
    result = []
    def collect(hwnd, arg):
        if win32process.GetWindowThreadProcessId(hwnd)[1] == pid and win32gui.IsWindowVisible(hwnd):
            result.append(hwnd)
        return True
    win32gui.EnumWindows(collect, None)
    return result


def capture(hwnd, path):
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    handle = win32gui.GetWindowDC(hwnd)
    dc = win32ui.CreateDCFromHandle(handle)
    target = dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(dc, w, h)
    target.SelectObject(bmp)
    ctypes.windll.user32.PrintWindow(hwnd, target.GetSafeHdc(), 2)
    Image.frombuffer("RGB", (w, h), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1).save(path)
    win32gui.DeleteObject(bmp.GetHandle())
    target.DeleteDC()
    dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, handle)


class Instance:
    def __init__(self, path, exe, *args, workspace=None, preview=False):
        path.mkdir(parents=True, exist_ok=preview)
        self.path = path
        self.cmd = [exe, *args]
        self.data = workspace or path / "data"
        self.env = dict(os.environ, LOCALAPPDATA=str(path/"local"), EXAMNOTEBOOK_CONFIG_DIR=str(path/"config"),
                        EXAMNOTEBOOK_DATA_DIR=str(self.data), EXAMNOTEBOOK_SECRET_KEY="isolated-smoke",
                        EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW="0",
                        EXAMNOTEBOOK_DISABLE_EMBEDDINGS="1", HF_HUB_OFFLINE="1",
                        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=0 --no-first-run --disable-background-networking --proxy-server=127.0.0.1:1 --proxy-bypass-list=127.0.0.1;localhost")
        if preview or "--window" in args:
            self.env.pop("EXAMNOTEBOOK_WORKSPACE_RESPONSES", None)
        else:
            self.env["EXAMNOTEBOOK_WORKSPACE_RESPONSES"] = "0"
        self.title = "ExamNotebook · C3.1 开发体验版" if preview else "ExamNotebook"
        self.config = path / "config"
        if preview:
            # The preview must ignore the existing environment's ordinary locations.
            isolated = path / "local/ExamNotebook-C31-Dev"
            self.config = isolated / "config"
            self.data = workspace or isolated / "workspace"
        self.app = subprocess.Popen(self.cmd, env=self.env, cwd=path)
        self.proc = psutil.Process(self.app.pid)
        print("launch", path.name, self.app.pid, flush=True)

    def ready(self):
        self.hwnd = until(lambda: next((h for h in windows(self.app.pid)
                           if win32gui.GetWindowText(h) == self.title), None), "window", 15)
        self.http = httpx.Client(trust_env=False, timeout=3)
        def discover():
            for file in self.config.glob("desktop/**/DevToolsActivePort"):
                try:
                    self.debug = int(file.read_text().splitlines()[0])
                    pages = self.http.get(f"http://127.0.0.1:{self.debug}/json/list").json()
                    for page in pages:
                        if page["type"] == "page" and page["url"].startswith("http://127.0.0.1:"):
                            return page["url"]
                except (OSError, ValueError, httpx.HTTPError, IndexError):
                    pass
            return None
        try:
            self.url = until(discover, "workspace load", 40)
        except TimeoutError:
            capture(self.hwnd, self.path/"failure.png")
            raise
        self.port = int(self.url.rstrip("/").split(":")[-1])
        self.workers = self.python()
        self.worker = next(p for p in self.workers if any(
            c.laddr.port == self.port for c in p.net_connections(kind="tcp") if c.status == psutil.CONN_LISTEN))
        self.wait_handle = ctypes.windll.kernel32.OpenProcess(0x100000 | 0x1000, False, self.worker.pid)
        assert self.wait_handle
        if (self.cmd[0].parent / "portable.json").is_file():
            assert Path(self.worker.exe()).resolve() == (self.cmd[0].parent/"runtime/python/python.exe").resolve()
        assert self.http.get(self.url + "api/v1/health").json()["status"] == "ready"
        assert self.http.get(self.url + "_desktop/identity").status_code == 503
        assert not any(windows(p.pid) for p in self.workers)
        assert not any(p.name().lower() == "conhost.exe" and windows(p.pid)
                       for p in self.proc.children(recursive=True) if p.is_running())
        print("ready", self.path.name, self.port, self.worker.pid, "visible consoles=0", flush=True)
        capture(self.hwnd, self.path/"window.png")

    def python(self):
        return [p for p in self.proc.children(recursive=True) if p.is_running() and p.name().lower() == "python.exe"]

    def activate(self):
        win32gui.ShowWindow(self.hwnd, win32con.SW_MINIMIZE)
        assert win32gui.IsIconic(self.hwnd)
        assert subprocess.run(self.cmd, cwd=self.path, env=self.env, timeout=12).returncode == 0
        until(lambda: not win32gui.IsIconic(self.hwnd), "restore")
        assert self.workers == self.python()
        print("restore", self.app.pid, "foreground", win32gui.GetForegroundWindow() == self.hwnd, flush=True)

    def scenario(self, action):
        if action == "routes":
            import typst
            from pptx import Presentation
            source = self.path / "input"
            source.mkdir()
            (source / "exam.pdf").write_bytes(typst.compile(b"= Synthetic Exam\nQuestion 1", format="pdf"))
            slides = Presentation()
            slide = slides.slides.add_slide(slides.slide_layouts[0])
            slide.shapes.title.text = "Example"
            slides.save(source / "teaching.pptx")
            (source / "audio.mp3").write_bytes((bytes.fromhex("fffb9064") + bytes(413)) * 35)
            (source / "lesson.html").write_bytes(b"<!doctype html><button>Offline</button>")
            (source / "notes.md").write_text("# 合成笔记", "utf8")
        proc = subprocess.Popen(["node", ROOT/"desktop/tests/webview.mjs", str(self.debug), action, self.path],
                                env=self.env, cwd=self.path, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        for line in proc.stdout:
            label = line.strip()
            print("browser", label, flush=True)
            if label.startswith("dialog-") or label == "native-save":
                kind = label.split("-")[-1]
                name = "exam-smoke.md" if label == "native-save" else "复习导图." + kind
                popup = until(lambda: next((h for h in windows(self.app.pid)
                    if win32gui.GetWindowText(h) == "导出文件"), None), "save dialog", 10)
                if kind == "cancel":
                    win32gui.PostMessage(popup, win32con.WM_CLOSE, 0, 0)
                    continue
                def find_name():
                    edits = []
                    def visit(hwnd, unused):
                        if win32gui.GetClassName(hwnd) == "Edit":
                            value = ctypes.create_unicode_buffer(1024)
                            ctypes.windll.user32.SendMessageW(hwnd, win32con.WM_GETTEXT, len(value), value)
                            if value.value in (name, Path(name).stem):
                                edits.append(hwnd)
                        return True
                    win32gui.EnumChildWindows(popup, visit, None)
                    return edits[0] if len(edits) == 1 else None
                edit = until(find_name, "filename", 5)
                dest = str(self.path/name if label == "native-save" else self.path/"exports"/name)
                win32gui.SendMessage(edit, win32con.WM_SETTEXT, 0, dest)
                value = ctypes.create_unicode_buffer(1024)
                ctypes.windll.user32.SendMessageW(edit, win32con.WM_GETTEXT, len(value), value)
                assert value.value == dest and not Path(dest).exists()
                win32gui.PostMessage(win32gui.GetDlgItem(popup, win32con.IDOK), win32con.BM_CLICK, 0, 0)
            if action == "map-native" and label.endswith(tuple("0123456789")) and " Completed " in label:
                capture(self.hwnd, self.path/(kind+"-shell.png"))
                self.saved = [(p.name, p.stat().st_mtime_ns, p.read_bytes()) for p in sorted((self.path/"exports").iterdir())]
            if label.startswith("cancel-"):
                win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
                popup = until(lambda: next((h for h in windows(self.app.pid)
                    if win32gui.GetClassName(h) == "#32770"), None), "prompt", 6)
                capture(popup, self.path/(label+".png"))
                btn = win32gui.GetDlgItem(popup, win32con.IDNO)
                win32gui.PostMessage(btn, win32con.BM_CLICK, 0, 0)
                until(lambda: not win32gui.IsWindow(popup), "cancel")
                (self.path / label).touch()
        assert proc.wait(timeout=10) == 0

    def close(self, crash=False):
        if crash:
            self.app.kill()
        else:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        exit_code = self.app.wait(timeout=18)
        assert ctypes.windll.kernel32.WaitForSingleObject(self.wait_handle, 3500) == 0
        code = ctypes.c_ulong()
        assert ctypes.windll.kernel32.GetExitCodeProcess(self.wait_handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(self.wait_handle)
        print("exit", self.path.name, "shell", exit_code, "python", code.value, flush=True)
        if not crash:
            assert exit_code == 0 and code.value == 0
        with socket.socket() as s:
            s.settimeout(.4)
            assert s.connect_ex(("127.0.0.1", self.port)) != 0
        db = self.data / "workspace.sqlite3"
        assert db.is_file()
        conn = sqlite3.connect(db, timeout=.5)
        conn.execute("BEGIN EXCLUSIVE")
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        conn.rollback()
        conn.close()
        self.http.close()
        print("released", self.port, "SQLite OK", flush=True)


def run(out, portable):
    launched = []
    def launch(name, exe, *args, **options):
        item = Instance(out/name, exe, *args, **options)
        launched.append(item)
        item.ready()
        return item
    try:
        dev = launch("dev", DEV)
        dev.activate()
        release = launch("portable", portable/"ExamNotebook.exe")
        release.scenario("native-save")
        release.activate()
        assert dev.port != release.port
        dev.scenario("drafts")
        capture(dev.hwnd, dev.path/"native.png")
        dev.close()
        assert release.http.get(release.url + "api/v1/health").is_success
        upgrade = launch("upgrade", portable/"ExamNotebook.exe", workspace=dev.data)
        upgrade.scenario("ready")
        courses = upgrade.http.get(upgrade.url + "api/v1/notebooks").json()
        course = next(c for c in courses if c["title"] == "桌面验收")
        notes = upgrade.http.get(upgrade.url + "api/v1/notebooks/" + course["id"] + "/notes").json()
        assert {"原文来源修改", "另一份草稿"} <= {n["markdown"] for n in notes}
        print("portable reopened dev workspace OK", flush=True)
        release.close(crash=True)
        assert upgrade.http.get(upgrade.url + "api/v1/health").is_success
        upgrade.close()
        fixture = launch("handoff", CHECKS, "--window", ROOT, out/"handoff")
        fixture.scenario("routes")
        fixture.close()
    finally:
        for item in launched:
            if item.app.poll() is None:
                item.app.kill()
                item.app.wait(10)


def preview_smoke(out, exe):
    # Both scopes live under the temporary test root, including the nominal
    # daily paths. A regression cannot accidentally write to a real profile.
    item = Instance(out / "launch", exe, preview=True)
    try:
        item.ready()
        assert Path(item.proc.exe()) == exe
        assert item.data.joinpath("workspace.sqlite3").is_file()
        assert not (item.path / "config").exists() and not (item.path / "data").exists()
        assert item.http.get(item.url + "api/v1/notebooks").json() == []
        assert item.http.get(item.url + "api/v1/health").json()["subscription_ready"] is False
        page = item.http.get(item.url)
        page.raise_for_status()
        # Local HTTP filters can insert markup into HTML. Compare the actual
        # Vite entry and its served bytes instead of assuming byte-identical HTML.
        dist = ROOT / "frontend/dist"
        entry = re.search(r'src="/(assets/index-[^"]+\.js)"', (dist / "index.html").read_text("utf-8"))[1]
        assert f'src="/{entry}"' in page.text
        assert item.http.get(item.url + entry).content == (dist / entry).read_bytes()
        # HTTP readiness can precede React installing its draft guard. Wait for
        # the visible workspace before exercising restore and clean shutdown.
        item.scenario("preview-ready")
        item.activate()
    finally:
        if hasattr(item, "wait_handle"):
            item.close()
        elif item.app.poll() is None:
            item.app.kill()
            item.app.wait(timeout=12)

    bad = Instance(out / "missing", exe, "--dev", out / "missing", preview=True)
    try:
        hwnd = until(lambda: next((h for h in windows(bad.app.pid)
                                   if win32gui.GetWindowText(h) == bad.title), None), "failure window", 15)
        def diagnostic():
            labels = []
            def collect(child, _):
                if win32gui.IsWindowVisible(child):
                    value = ctypes.create_unicode_buffer(1024)
                    ctypes.windll.user32.SendMessageW(child, win32con.WM_GETTEXT, len(value), value)
                    labels.append(value.value)
                return True
            win32gui.EnumChildWindows(hwnd, collect, None)
            return any("Python" in text and "EN-" in text for text in labels) and "复制诊断信息" in labels
        until(diagnostic, "missing Python diagnostic", 8)
        capture(hwnd, out / "diagnostic.png")
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        assert bad.app.wait(timeout=12) == 0
    finally:
        if bad.app.poll() is None:
            bad.app.kill()
            bad.app.wait(timeout=12)
    print("Preview isolation, served frontend, shutdown and missing dependency OK")


def preview_preferences(out, exe):
    ports = []
    for action in ("preferences-write", "preferences-preset", "preferences-read", "preferences-reset"):
        item = Instance(out / "preferences", exe, preview=True)
        try:
            item.ready()
            assert item.port not in ports, "Need distinct WebView origins for this regression"
            ports.append(item.port)
            item.scenario(action)
        finally:
            if hasattr(item, "wait_handle"):
                item.close()
            elif item.app.poll() is None:
                item.app.kill()
                item.app.wait(timeout=12)
    print("Desktop preference restart and reset OK", ports)


def preview_workspaces(out, exe):
    """Exercise three separate WebView origins and two workspace profiles."""
    sys.path.insert(0, str(ROOT))
    from backend.workspace.db import WorkspaceStore

    old = WorkspaceStore(out / "switch/legacy")
    old.initialize()
    with old.transaction(write=True) as conn:
        conn.execute("INSERT INTO notebooks(id,title,created_at,updated_at) VALUES(?,?,?,?)",
                     ("ac9ff32b-dd8a-4677-9802-bdafd7ee2107", "旧课程样本", "2026-01-01", "2026-01-01"))
    ports = []
    for action in ("workspace-copy", "workspace-back", "workspace-original"):
        item = Instance(out / "switch", exe, preview=True)
        try:
            item.ready()
            ports.append(item.port)
            expected = item.path / "independent" if action == "workspace-back" else item.data
            current = item.http.get(item.url + "api/v1/settings/storage").json()
            assert Path(current["path"]) == expected and not current.get("switch_error"), current
            assert item.http.get(item.url + "api/v1/health").json()["subscription_ready"] is False
            courses = item.http.get(item.url + "api/v1/notebooks").json()
            assert [c["title"] for c in courses] == (["旧课程样本"] if action == "workspace-back" else [])
            item.scenario(action)
        finally:
            if hasattr(item, "wait_handle"):
                item.close()
            elif item.app.poll() is None:
                item.app.kill()
                item.app.wait(timeout=12)
    assert len(list((item.config / "desktop").iterdir())) == 2
    assert len(set(ports)) == 3
    print("Workspace copy, restart, switch back OK", ports)

    # Verify pre-existing ExamNotebook-C31-Dev config (workspace-location.json + master.key)
    # opens the existing custom workspace directly with readable credentials while leaving ordinary
    # LOCALAPPDATA\ExamNotebook untouched.
    reopen_root = out / "reopen"
    reopen_cfg = reopen_root / "local/ExamNotebook-C31-Dev/config"
    reopen_cfg.mkdir(parents=True, exist_ok=True)
    custom_ws = reopen_root / "custom-ws"
    custom_store = WorkspaceStore(custom_ws)
    custom_store.initialize()
    from backend.workspace.providers.crypto import encrypt_secret
    prev_cfg_env = os.environ.get("EXAMNOTEBOOK_CONFIG_DIR")
    prev_secret_env = os.environ.get("EXAMNOTEBOOK_SECRET_KEY")
    try:
        os.environ["EXAMNOTEBOOK_CONFIG_DIR"] = str(reopen_cfg)
        os.environ.pop("EXAMNOTEBOOK_SECRET_KEY", None)
        encrypted = encrypt_secret("synthetic-c31-key")
    finally:
        if prev_cfg_env is None:
            os.environ.pop("EXAMNOTEBOOK_CONFIG_DIR", None)
        else:
            os.environ["EXAMNOTEBOOK_CONFIG_DIR"] = prev_cfg_env
        if prev_secret_env is None:
            os.environ.pop("EXAMNOTEBOOK_SECRET_KEY", None)
        else:
            os.environ["EXAMNOTEBOOK_SECRET_KEY"] = prev_secret_env
    with custom_store.transaction(write=True) as conn:
        conn.execute("INSERT INTO notebooks(id,title,created_at,updated_at) VALUES(?,?,?,?)",
                     ("0b52800f-3e53-42cf-88c7-783e544bf3b4", "既有自定义课程", "2026-01-01", "2026-01-01"))
        conn.execute("""INSERT INTO provider_configs(id,preset_id,name,protocol,api_key_encrypted,created_at,updated_at)
                        VALUES('c31-fixture','openai','SyntheticPreview','openai_compat',?,'2026-01-01','2026-01-01')""",
                     (encrypted,))
    sibling_ws = reopen_root / "sibling-ws"
    sibling_store = WorkspaceStore(sibling_ws)
    sibling_store.initialize()
    with sibling_store.transaction(write=True) as conn:
        conn.execute("INSERT INTO notebooks(id,title,created_at,updated_at) VALUES(?,?,?,?)",
                     ("a49b2f45-0b36-4f08-9e1b-d9b120e12d60", "同配置旁路课程", "2026-01-01", "2026-01-01"))
        conn.execute("""INSERT INTO provider_configs(id,preset_id,name,protocol,api_key_encrypted,created_at,updated_at)
                        VALUES('c31-sibling','openai','SiblingPreview','openai_compat',?,'2026-01-01','2026-01-01')""",
                     (encrypted,))
    import json
    (reopen_cfg / "workspace-location.json").write_text(
        json.dumps({"path": str(custom_ws)}), encoding="utf-8"
    )
    reopen_item = Instance(reopen_root, exe, workspace=custom_ws, preview=True)
    try:
        reopen_item.ready()
        assert not (reopen_root / "local/ExamNotebook").exists()
        storage_info = reopen_item.http.get(reopen_item.url + "api/v1/settings/storage").json()
        assert Path(storage_info["path"]) == custom_ws and not storage_info.get("switch_error"), storage_info
        courses = reopen_item.http.get(reopen_item.url + "api/v1/notebooks").json()
        assert [c["title"] for c in courses] == ["既有自定义课程"]
        provs = reopen_item.http.get(reopen_item.url + "api/v1/providers").json()["providers"]
        fixture_prov = next(p for p in provs if p["id"] == "c31-fixture")
        assert fixture_prov["has_api_key"] is True and "需重新保存" not in fixture_prov["api_key_masked"], fixture_prov
        headers = {"Origin": reopen_item.url.rstrip("/"), "X-ExamNotebook-Action": "workspace"}
        check_resp = reopen_item.http.post(
            reopen_item.url + "api/v1/settings/storage/existing/preview",
            headers=headers,
            json={"action": "copy", "source": str(sibling_ws), "target": str(reopen_root / "copy-probe")},
        )
        assert check_resp.status_code == 200, check_resp.text
        payload = check_resp.json()
        assert payload["keys_readable"] == 1 and payload["keys_locked"] == 0, payload
    finally:
        if hasattr(reopen_item, "wait_handle"):
            reopen_item.close()
        elif reopen_item.app.poll() is None:
            reopen_item.app.kill()
            reopen_item.app.wait(timeout=12)
    print("Existing ExamNotebook-C31-Dev workspace & master.key reopen OK", reopen_item.port)


if __name__ == "__main__":
    if sys.argv[1] == "--maps":
        import uuid
        import xml.etree.ElementTree as ET
        for mode in ("injected", "native"):
            out = Path(sys.argv[2]).resolve() / mode
            dest = out / "exports"
            item = Instance(out, Path(sys.argv[3]).resolve(), "--exports", ROOT, sys.executable,
                            "native" if mode == "native" else dest)
            try:
                dest.mkdir()
                item.ready()
                response = item.http.post(item.url + "api/v1/notebooks", json={"title": "导出验证"},
                    headers={"Origin": item.url.rstrip("/"), "X-ExamNotebook-Action": "workspace"})
                response.raise_for_status()
                with sqlite3.connect(item.data/"workspace.sqlite3") as db:
                    db.execute("""INSERT INTO forge_assets
                        (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
                        VALUES (?,?,'mindmap','复习导图',?,'{}',datetime('now'),datetime('now'))""",
                        (str(uuid.uuid4()), response.json()["id"], "# 关系模式\n## 约束\n- 候选码\n- 主键\n## 范式\n- 第一范式"))
                item.scenario("map-" + mode)
                files = sorted(dest.iterdir())
                assert [f.suffix for f in files] == [".png", ".svg"]
                if mode == "native":
                    assert item.saved == [(p.name, p.stat().st_mtime_ns, p.read_bytes()) for p in files]
                    capture(item.hwnd, out/"cancel-shell.png")
                assert files[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
                with Image.open(files[0]) as png:
                    png.load()
                    assert png.width > 50 and png.height > 50 and png.getcolors(2) is None
                    print("PNG decoded", png.size, files[0].stat().st_size)
                svg = ET.parse(files[1]).getroot()
                assert svg.tag == "{http://www.w3.org/2000/svg}svg" and "候选码" in "".join(svg.itertext())
                print("SVG parsed with node text", files[1].stat().st_size)
            finally:
                if hasattr(item, "wait_handle"):
                    item.close()
                elif item.app.poll() is None:
                    item.app.kill()
                    item.app.wait(timeout=12)
    elif sys.argv[1] == "--siwc":
        import tempfile
        out = Path(tempfile.mkdtemp(prefix="examnotebook-siwc-")) / "handoff"
        print(out, flush=True)
        item = Instance(out, CHECKS, "--window", ROOT, out)
        try:
            item.ready()
            item.scenario("siwc")
        finally:
            if hasattr(item, "wait_handle"):
                item.close()
            elif item.app.poll() is None:
                item.app.kill()
                item.app.wait(timeout=12)
    elif sys.argv[1] in ("--preview", "--preview-preferences", "--preview-workspaces"):
        import tempfile
        out = Path(tempfile.mkdtemp(prefix="examnotebook-preview-"))
        print(out, flush=True)
        check = {"--preview-preferences": preview_preferences, "--preview-workspaces": preview_workspaces}.get(sys.argv[1], preview_smoke)
        check(out, Path(sys.argv[2]).resolve())
    else:
        run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
