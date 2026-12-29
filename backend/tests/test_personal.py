"""Single-owner profile integration. Only temporary roots and offline fixtures."""

import asyncio
import io
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from backend.tests.test_cloud import API, MODEL, NB, PRO, Cluster, ok, wait_for

DESKTOP = API + "/settings/desktop-preferences"
TOOLS = API + "/settings/forge-tools"
WELCOME = API + "/settings/welcome"


def desktop_seed(*, composer="hub", user="alice"):
    from fastapi.testclient import TestClient

    from backend.app import app

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"origin": "http://127.0.0.1", "x-examnotebook-action": "workspace"},
    ) as a:
        nb = NB + "/" + ok(a.post(NB, json={"title": "Biology"}))["id"]
        pid = ok(
            a.post(
                PRO,
                json={
                    "preset_id": "custom_openai",
                    "name": "Desktop API",
                    "base_url": "https://models.example/v1",
                    "api_key": "synthetic-" + user,
                    "models": [
                        {
                            "id": MODEL,
                            "display_name": "Google: Gemini 3.5 Flash",
                            "web_search_mode": "optional",
                        },
                        {"id": "fixture-second", "display_name": "Fixture Second"},
                    ],
                },
            )
        )["id"]
        ok(
            a.put(
                PRO + "/slots",
                json={
                    "slots": [{"slot": "chat", "provider_id": pid, "model_id": MODEL}]
                },
            )
        )
        ok(
            a.put(
                PRO + "/web-search/config",
                json={
                    "preset": "tavily",
                    "endpoint": "https://search.example/query",
                    "api_key": "synthetic-search",
                },
            )
        )
        prefs = {
            "composerModel": {
                "provider": "hub",
                "providerId": pid,
                "model": MODEL,
                "reasoningEffort": None,
            },
            "forgeModel": {"key": f"hub:{pid}:{MODEL}"},
            "themeMode": "dark",
            "accentColor": "custom",
            "customAccentHex": "#316abc",
            "readingWidth": "wide",
            "readingSize": 20.5,
            "readingSpacing": 2.1,
            "readingPaper": "warm",
            "instantGrade": False,
            "uiScale": 1,
            "courseArt": False,
            "forgeNewTab": False,
            "leftWidth": 270,
            "rightWidth": 320,
            "leftCollapsed": False,
            "rightCollapsed": False,
        }
        if composer == "responses":
            prefs["composerModel"] = {"provider": "responses", "model": None}
        elif composer is None:
            del prefs["composerModel"]
        ok(
            a.put(
                DESKTOP,
                json={
                    "scope": ok(a.get(DESKTOP))["scope"],
                    "revision": 1,
                    "preferences": prefs,
                },
            )
        )
        ok(a.put(TOOLS, json={"tools": ["mindmap", "quiz", "exam-paper"]}))
        ok(a.put(WELCOME, json={"status": "completed"}))
        ok(a.put(nb + "/skills", json={"discipline_enabled": True}))
        ok(a.post(nb + "/conversations", json={"title": "Biology chat"}))
        ok(
            a.post(
                nb + "/forge/flashcards",
                json={"front": "Photosynthesis", "back": "Light"},
            )
        )
        ok(
            a.post(
                nb + "/sources",
                files={
                    "file": (
                        "biology.txt",
                        ("Photosynthesis produces oxygen. " * 30).encode(),
                    )
                },
            )
        )
        buf = io.BytesIO()
        image = Image.new("RGB", (600, 740), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((20, 20, 580, 132), fill="#16594e")
        pen.text((50, 46), "Biology / 01", font_size=46, fill="white")
        pen.text((50, 192), "Photosynthesis", font_size=38, fill="#16594e")
        image.save(buf, format="PDF")
        ok(a.post(nb + "/sources", files={"file": ("biology.pdf", buf.getvalue())}))


class Personal(Cluster):
    def __init__(self, base, user="alice"):
        super().__init__(base / "cloud")
        self.base = base
        self.config = base / "config"
        self.data = base / "workspace"
        del self.ports["bob"], self.urls["bob"]
        self.clients.pop("bob").close()
        self.user = user
        if user != "alice":
            for table in (self.ports, self.urls, self.clients, self.pw):
                table[user] = table.pop("alice")

    def env(self):
        env = super().env()
        for k in ("EXAM_MODEL_BASES", "EXAM_MODEL_RULES", "EXAM_SEARCH_ENDPOINTS"):
            del env[k]
        return dict(
            env,
            EXAMNOTEBOOK_CONFIG_DIR=str(self.config),
            EXAMNOTEBOOK_DATA_DIR=str(self.data),
            EXAM_CLOUD_PROFILE="personal",
            EXAMNOTEBOOK_DISABLE_EMBEDDINGS="1",
            EXAM_ACCOUNT=self.user,
            EXAM_BACKENDS=json.dumps({self.user: self.urls[self.user]}),
        )

    def run(self, *args, env=None, success=True):
        result = subprocess.run(
            [sys.executable, *args],
            env=env or self.env(),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf8",
            timeout=35,
        )
        if success:
            assert not result.returncode, result.stderr[-1500:]
        else:
            assert result.returncode
        return result.stderr

    def local(self):
        env = self.env()
        env.pop("EXAM_CLOUD_PROFILE")
        env["EXAMNOTEBOOK_CLOUD"] = "0"
        return env


@pytest.fixture
def personal(tmp_path, request):
    if sqlite3.sqlite_version_info < (3, 51, 3):
        pytest.skip("use cloud-compatible Python")
    c = Personal(tmp_path)
    c.seed_composer = getattr(request, "param", "hub")
    try:
        c.run(
            "-c",
            "from backend.tests.test_personal import desktop_seed;"
            f"desktop_seed(composer={c.seed_composer!r})",
            env=c.local(),
        )
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        yield c
    finally:
        c.stop()
        for a in c.clients.values():
            a.close()


def test_personal_access(personal):
    c = personal
    c.start()
    a = c.clients["alice"]
    update = "/api/v1/system/check-update"
    assert a.get(update).status_code in (401, 403)
    c.login("alice")
    assert ok(a.get(update))["tag"] == "v0.9.0-pre"
    me = ok(a.get("/auth/me"))
    assert me["allow_web_search"] == 1
    c.admin("policy", "alice", search=False)
    assert not ok(a.get("/auth/me"))["allow_web_search"]
    assert me["profile"] == "personal" and "forge" in me["capabilities"]
    assert a.get(NB, headers={"x-profile": "strict"}).status_code == 403
    assert a.get(NB + "?profile=strict").status_code == 403
    nb = NB + "/" + ok(a.get(NB))[0]["id"]
    provider = a.get(PRO)
    assert "synthetic-" not in provider.text
    info = ok(provider)
    assert info["providers"][0]["has_api_key"]
    pid = info["providers"][0]["id"]
    assert (
        a.patch(
            PRO + "/" + pid,
            json={"base_url": "https://other.example/v1", "api_key": "   "},
        ).status_code
        == 403
    )
    assert ok(a.get(PRO))["providers"][0]["base_url"] == "https://models.example/v1"
    assert (
        a.put(
            PRO + "/slots",
            json={"slots": [{"slot": "chat", "provider_kind": "codex_siwc"}]},
        ).status_code
        == 403
    )
    assert a.get(NB, headers={"origin": "https://other.example"}).status_code == 403
    assert a.get(NB, headers={"host": "untrusted.example"}).status_code == 403
    assert a.get(API + "/settings/storage").status_code == 403
    assert a.get(API + "/settings/storage/existing").status_code == 403
    assert a.get(API + "/obsidian/vaults").status_code == 403
    assert (
        a.put(
            API + "/knowledge/parsers/settings", json={"pdf_parser": "mineru"}
        ).status_code
        == 403
    )
    assert (
        a.post(
            API + "/forge/tts/preview", json={"engine": "edge_tts", "text": "demo"}
        ).status_code
        == 200
    )
    assert ok(a.get(API + "/forge/models"))["codex_status"] == "disabled"
    # PR 2 (F): personal mode allows refreshing saved model catalogs and TTS voices
    assert a.get(API + "/knowledge/models?refresh=1").status_code == 200
    assert a.get(API + "/forge/models?refresh=1").status_code == 200
    assert a.get(API + "/forge/tts/options?refresh=1").status_code == 200
    assert (
        ok(a.get(WELCOME))["status"] == "completed"
        and str(c.base) not in a.get(WELCOME).text
    )
    prefs = ok(a.get(DESKTOP))
    assert prefs["preferences"]["themeMode"] == "dark"
    assert prefs["preferences"]["readingSize"] == 20.5
    assert prefs["preferences"]["readingPaper"] == "warm"
    assert prefs["preferences"]["instantGrade"] is False
    assert prefs["preferences"]["customAccentHex"].lower() == "#316abc"
    assert ok(a.get(TOOLS))["tools"][0] == "mindmap"
    assert ok(a.get(nb + "/forge/flashcards"))["cards"][0]["back"] == "Light"
    assert ok(a.get(API + "/skills"))
    assert ok(a.get(nb + "/skills"))["discipline_enabled"] is True
    assert ok(a.put(TOOLS, json={"tools": ["quiz", "mindmap"]}))["tools"][0] == "quiz"
    assert ok(a.get(TOOLS))["tools"] == ["quiz", "mindmap"]
    assert (
        ok(a.put(nb + "/skills", json={"discipline_enabled": False}))[
            "discipline_enabled"
        ]
        is False
    )
    for path in [
        "/settings/learning",
        "/knowledge/models",
        "/forge/models",
        "/providers/slots",
    ]:
        ok(a.get(API + path))
    for path in [
        "/learning-settings",
        "/skills",
        "/memories",
        "/forge/summary",
        "/forge/library",
        "/forge/feed",
        "/learning-profile",
        "/concept-graph",
        "/study-path",
    ]:
        assert a.get(nb + path).is_success, path
    for path in [
        "/settings/storage",
        "/settings/storage/open",
        "/settings/storage/existing",
        "/settings/storage/existing/preview",
        "/settings/storage/pick-directory",
        "/settings/storage/preview",
        "/settings/storage/migrate",
        "/sandbox/frame",
        "/providers/local-cli/example/enable",
        "/obsidian",
        "/providers/web-search/test",
    ]:
        assert a.post(API + path, json={}).status_code == 403, path
    assert a.get(API + "/sandbox/frame").status_code == 403
    assert (
        a.post(
            nb + "/forge/jobs",
            json={"kind": "mindmap", "payload": {"provider_kind": "codex_siwc"}},
        ).status_code
        == 403
    )
    for font_path in (
        "/fonts/google-sans-text/GoogleSansText-Variable.woff2",
        "/fonts/tex-gyre-termes/termes-400.woff2",
        "/fonts/tex-gyre-termes/termes-700.woff2",
        "/fonts/tex-gyre-termes/termes-400-italic.woff2",
        "/fonts/tex-gyre-termes/termes-700-italic.woff2",
        "/fonts/wenyuan-serif-sc/wenyuan-serif-400-000-core.woff2",
        "/fonts/wenyuan-serif-sc/wenyuan-serif-500-000-core.woff2",
        "/fonts/wenyuan-serif-sc/wenyuan-serif-600-000-core.woff2",
        "/fonts/wenyuan-serif-sc/wenyuan-serif-700-000-core.woff2",
        "/fonts/wenyuan-sans-sc/wenyuan-sans-sc-000-core.woff2",
        "/fonts/wenyuan-rounded-sc/wenyuan-rounded-sc-000-core.woff2",
        "/fonts/outfit/outfit-latin.woff2",
    ):
        font_res = a.get(font_path)
        assert font_res.status_code == 200, font_path
        assert font_res.headers["content-type"] == "font/woff2", font_path
        assert font_res.content[:4] == b"wOF2", font_path
        assert font_res.headers.get("cache-control") == "public, max-age=31536000, immutable", font_path
        assert "no-store" not in font_res.headers.get("cache-control", ""), font_path
        assert font_res.headers.get_list("cache-control") == ["public, max-age=31536000, immutable"], font_path
    for blocked_font_path in (
        "/fonts/google-sans-text/OFL.txt",
        "/fonts/tex-gyre-termes/GUST-FONT-LICENSE.txt",
        "/fonts/tex-gyre-termes/texgyretermes-regular.otf",
        "/fonts/liberation-serif/liberation-serif-400.woff2",
        "/fonts/wenyuan-serif-sc/OFL.txt",
        "/fonts/wenyuan-sans-sc/OFL.txt",
        "/fonts/wenyuan-rounded-sc/OFL.txt",
        "/fonts/outfit/OFL.txt",
        "/fonts/wenyuan-serif-sc/WenYuanSerifSCVF.ttf",
        "/fonts/wenyuan-serif-sc/wenyuan-serif-500-999-ext.woff2",
        "/fonts/unknown-dir/evil.woff2",
        "/fonts/wenyuan-serif-sc/%2e%2e/outfit/outfit-latin.woff2",
        "/fonts/wenyuan-serif-sc/..%2Foutfit/outfit-latin.woff2",
        "/fonts/%2e%2e/index.html",
    ):
        assert a.get(blocked_font_path).status_code == 403, blocked_font_path
    assert a.get(c.urls["alice"] + NB).status_code == 403
    conversation = ok(a.post(nb + "/conversations", json={"title": "permissions"}))

    def turn(**overrides):
        body = {
            "question": "test",
            "provider": "hub",
            "mode": "free",
            "model": MODEL,
            "provider_id": pid,
            "response_format": "v4",
            "selected_source_ids": [],
            "run_id": str(uuid.uuid4()),
            **overrides,
        }
        return a.post(nb + "/conversations/" + conversation["id"] + "/turns", json=body)

    rev = info["providers"][0]["recipient_revision"]
    optional = {
        "web_search": True,
        "web_search_target": "optional:" + rev + ":" + MODEL,
    }
    assert turn(provider="responses", provider_id=None).status_code == 403
    assert turn(**optional).status_code == 403
    assert c.events("alice") == ["edge-fixture"]
    c.admin("policy", "alice", search=True)
    assert turn(**optional).status_code == 409
    revision = next(
        x["config"]["revision"]
        for x in ok(a.get(PRO))["slots"]
        if x["slot"] == "web_search"
    )
    assert (
        "completed"
        in turn(
            web_search=True, web_search_target=revision + ":" + rev + ":" + MODEL
        ).text
    )
    assert "web" in c.events("alice")
    assert a.post(PRO + "/web-search/test?revision=" + revision).status_code == 403
    c.admin("policy", "alice", search=False)
    assert a.post(PRO + "/web-search/test", json={}).status_code == 403
    assert turn(**optional).status_code == 403
    # PR 2: personal mode allows slot updates (still blocks credential mutations) and desktop preferences write-back
    assert a.put(
        PRO + "/slots",
        json={"slots": [{"slot": "chat", "provider_id": None, "model_id": ""}]},
    ).status_code == 200
    assert a.patch(PRO + "/" + pid, json={"api_key": "synthetic-replacement"}).status_code == 403
    assert a.put(
        DESKTOP,
        json={
            "scope": prefs["scope"],
            "revision": prefs["revision"] + 1,
            "preferences": prefs["preferences"],
        },
    ).status_code == 200
    print("personal access passed")


def test_personal_backup_and_locks(personal):
    c = personal
    backup = c.base / "backup"
    restore = c.base / "restore"
    command = ("-m", "backend.cloud.personal")
    for name in ("desktop", "phase0"):
        (c.config / name).mkdir(exist_ok=True)
        (c.config / name / "private").write_text("fixture", "utf8")
    c.run(*command, "save", str(backup))
    assert (
        not (backup / "config/desktop").exists()
        and not (backup / "config/phase0").exists()
    )
    c.run(*command, "verify", str(backup))
    c.run(
        *command,
        "restore",
        str(backup),
        "--into",
        str(c.data / "nested"),
        success=False,
    )
    assert not (c.data / "nested").exists()
    c.run(*command, "restore", str(backup), "--into", str(restore))
    assert (restore / "config/master.key").read_bytes() == (
        c.config / "master.key"
    ).read_bytes()
    entry = "from backend.app import app;from fastapi.testclient import TestClient;\nwith TestClient(app) as a: print('ready',flush=True); input()"
    tmp = c.base / "tmp"
    tmp.mkdir()

    def opened(env):
        return subprocess.Popen(
            [sys.executable, "-c", entry],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    for env, other in [(c.local(), c.env()), (c.env(), c.local())]:
        p = opened(env)
        try:
            assert p.stdout.readline().strip() == b"ready"
            competing = dict(other, TEMP=str(tmp), TMP=str(tmp))
            if other["EXAMNOTEBOOK_CLOUD"] == "0":
                competing["EXAMNOTEBOOK_CONFIG_DIR"] = str(c.base / "other")
            assert "另一实例" in c.run(
                "-c", entry.replace("input()", "pass"), env=competing, success=False
            )
            assert "另一实例" in c.run(
                *command, "save", str(c.base / "busy"), success=False
            )
            separate = dict(
                other,
                EXAMNOTEBOOK_DATA_DIR=str(restore / "workspace"),
                EXAMNOTEBOOK_CONFIG_DIR=str(restore / "config"),
            )
            c.run("-c", entry.replace("input()", "pass"), env=separate)
        finally:
            if env["EXAMNOTEBOOK_CLOUD"] == "1":
                p.kill()
            else:
                p.stdin.write(b"\n")
                p.stdin.flush()
            p.wait(timeout=15)
    c.run("-c", entry.replace("input()", "pass"))
    key = c.config / "master.key"
    key.unlink()
    c.run("-c", entry.replace("input()", "pass"), success=False)
    assert not key.exists()
    import base64

    bad = base64.urlsafe_b64encode(secrets.token_bytes(32))
    key.write_bytes(bad)
    assert "解密" in c.run("-c", entry.replace("input()", "pass"), success=False)
    assert key.read_bytes() == bad
    assert list((restore / "workspace/originals").rglob("*"))
    (backup / "config/master.key").write_bytes(bad)
    c.run(*command, "verify", str(backup), success=False)


def test_personal_excludes_only_top_level_config_models_cache(personal):
    """Top-level config/models HF cache symlinks are skipped, while data/ and other config/ symlinks fail closed."""
    c = personal
    models_dir = c.config / "models" / "models--Qdrant--bge-small-zh-v1.5"
    blobs = models_dir / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    target = blobs / "weights.bin"
    target.write_bytes(b"weights")
    link_in_models = blobs / "snapshot-link"
    os.symlink(target, link_in_models)

    backup = c.base / "backup_models"
    restore = c.base / "restore_models"
    command = ("-m", "backend.cloud.personal")
    c.run(*command, "save", str(backup))
    assert not (backup / "config/models").exists()
    c.run(*command, "verify", str(backup))
    c.run(*command, "restore", str(backup), "--into", str(restore))

    # Live write through personal gateway triggers policy.usage() and must succeed with config/models symlink present.
    c.start()
    a = c.clients["alice"]
    c.login("alice")
    nb_id = ok(a.get(NB))[0]["id"]
    ok(
        a.post(
            f"{NB}/{nb_id}/notes",
            json={"title": "After models cache", "markdown": "ok"},
        )
    )

    # Symlink inside data/ (even under data/models) must still be hard-rejected by policy.usage() and personal save.
    data_models = c.data / "models"
    data_models.mkdir(exist_ok=True)
    data_link = data_models / "escape-link"
    os.symlink(target, data_link)
    try:
        assert (
            a.post(
                f"{NB}/{nb_id}/notes",
                json={"title": "Blocked data link", "markdown": "no"},
            ).status_code
            == 403
        )
    finally:
        data_link.unlink()

    # Symlink inside another config/ directory must also be hard-rejected by policy.usage() and personal save.
    extra_cfg = c.config / "extra"
    extra_cfg.mkdir(exist_ok=True)
    cfg_link = extra_cfg / "escape-link"
    os.symlink(target, cfg_link)
    try:
        assert (
            a.post(
                f"{NB}/{nb_id}/notes",
                json={"title": "Blocked cfg link", "markdown": "no"},
            ).status_code
            == 403
        )
        c.stop()
        c.run(*command, "save", str(c.base / "bad_cfg_backup"), success=False)
    finally:
        cfg_link.unlink()

    os.symlink(target, data_link)
    try:
        c.run(*command, "save", str(c.base / "bad_data_backup"), success=False)
    finally:
        data_link.unlink()


def test_personal_forge(personal):
    c = personal
    c.start()
    a = c.clients["alice"]
    c.login("alice")
    forge = NB + "/" + ok(a.get(NB))[0]["id"] + "/forge/"
    pid = ok(a.get(PRO))["providers"][0]["id"]
    for kind, route in (
        ("mindmap", "mindmaps"),
        ("report", "reports"),
        ("quiz", "quizzes"),
        ("exam_paper", "exams"),
        ("interactive_html", "html-artifacts"),
    ):
        payload = {
            "title": "Biology " + kind,
            "allow_free_generation": True,
            "provider_kind": "hub",
            "provider_id": pid,
            "model": MODEL,
        }
        if kind == "exam_paper":
            payload.update(
                quality_mode="fast",
                structure_mode="custom",
                sections=[
                    {
                        "type": "single_choice",
                        "label": "单项选择题",
                        "count": 2,
                        "points_each": 5,
                    },
                    {
                        "type": "fill_blank",
                        "label": "填空题",
                        "count": 2,
                        "points_each": 5,
                    },
                    {
                        "type": "calculation",
                        "label": "计算题",
                        "count": 1,
                        "points_each": 40,
                    },
                    {
                        "type": "custom",
                        "label": "综合论述题",
                        "count": 1,
                        "points_each": 40,
                    },
                ],
            )
        job = ok(a.post(forge + "jobs", json={"kind": kind, "payload": payload}))

        def finished(job=job):
            current = next(
                item for item in ok(a.get(forge + "jobs")) if item["id"] == job["id"]
            )
            return current["state"] in ("completed", "failed")

        wait_for(finished)
        result = next(
            item for item in ok(a.get(forge + "jobs")) if item["id"] == job["id"]
        )
        assert result["state"] == "completed", (kind, result["error_message"])
        rid = result["result_id"]
        assert rid and rid in a.get(forge + route).text
        if kind == "report":
            download = a.get(forge + route + "/" + rid + "/export?format=md&revision=1")
            assert download.is_success and download.content
        if kind == "exam_paper":
            download = a.get(forge + route + "/" + rid + "/pdf")
            assert download.content.startswith(b"%PDF"), download.status_code
            canvas = a.get(forge + route + "/" + rid + "/preview-stream?revision=1")
            assert (
                canvas.content.startswith(b"%PDF")
                and canvas.headers["x-forge-pdf-engine"] == "typst"
            )
        if kind == "interactive_html":
            asset = forge + route + "/" + rid
            report = ok(a.get(asset))["verification"]
            assert report["status"] in ("passed", "failed", "skipped")
            assert report.get("summary") != "远程工作区未执行网页脚本体检。"
            preview = a.get(asset + "/preview")
            assert preview.status_code == 200
            assert "text/html" in preview.headers.get("content-type", "")
            assert "sandbox allow-scripts" in preview.headers.get("content-security-policy", "")
            assert "allow-same-origin" not in preview.headers.get("content-security-policy", "")
            download = a.get(asset + "/export")
            assert download.headers["content-disposition"].startswith("attachment")
            assert "Photosynthesis" in download.text
            if artifacts := os.getenv("EXAM_BROWSER_OUTPUT"):
                Path(artifacts).mkdir(exist_ok=True, parents=True)
                asset_data = ok(a.get(asset))
                subprocess.run(
                    ["node", "frontend/cloud-check.mjs"],
                    input=json.dumps(
                        {
                            "local": c.client_origin,
                            "gateway": c.urls["gateway"],
                            "pw": c.pw,
                            "artifacts": artifacts,
                            "phase": "source",
                            "source": asset_data["current_html"],
                            "title": asset_data["title"],
                        }
                    ).encode(),
                    timeout=60,
                    check=True,
                )
        print("generated", kind)


@pytest.mark.skipif(
    not os.getenv("EXAM_BROWSER_OUTPUT"), reason="requires built frontend and Chromium"
)
@pytest.mark.parametrize("personal", ["hub", None, "responses"], indirect=True)
def test_personal_search_browser(personal):
    c = personal
    c.start()
    artifacts = os.environ["EXAM_BROWSER_OUTPUT"]
    Path(artifacts).mkdir(exist_ok=True, parents=True)
    subprocess.run(
        ["node", "frontend/cloud-check.mjs"],
        input=json.dumps({"gateway": c.urls["gateway"], "pw": c.pw,
                          "artifacts": artifacts, "phase": "personal-search", "composer": c.seed_composer}).encode(),
        timeout=90, check=True,
    )
    assert c.events("alice").count("web") == (0 if c.seed_composer == "responses" else 3)


@pytest.mark.skipif(not os.getenv("EXAM_BROWSER_OUTPUT"), reason="requires built UI")
def test_personal_browser(personal):
    c = personal
    c.start()
    c.admin("policy", "alice", search=False)
    port = int(c.client_origin.rsplit(":", 1)[1])
    static = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import uvicorn,os;from backend.cloud.desktop import frontend;from desktop.sidecar import desktop_app;"
                f"app=desktop_app(frontend(os.environ['EXAM_ORIGIN']),b'fixture',{port});"
                f"uvicorn.run(app,host='127.0.0.1',port={port},access_log=False)"
            ),
        ],
        env=c.local(),
    )
    try:
        wait_for(lambda: httpx.get(c.client_origin, trust_env=False).is_success)
        assert httpx.get(c.client_origin + NB, trust_env=False).status_code == 404
        import hashlib
        import hmac

        nonce = "A" * 64
        proof = httpx.get(
            c.client_origin + "/_desktop/identity",
            headers={"X-Exam-Challenge": nonce},
            trust_env=False,
        )
        assert (
            proof.text
            == hmac.new(
                b"fixture", f"{port}:{nonce}".encode(), hashlib.sha256
            ).hexdigest()
        )
        artifacts = os.environ["EXAM_BROWSER_OUTPUT"]
        Path(artifacts).mkdir(exist_ok=True, parents=True)
        subprocess.run(
            ["node", "frontend/cloud-check.mjs"],
            input=json.dumps(
                {
                    "local": c.client_origin,
                    "gateway": c.urls["gateway"],
                    "pw": c.pw,
                    "artifacts": artifacts,
                    "phase": "personal",
                }
            ).encode(),
            timeout=125,
            check=True,
        )
    finally:
        static.terminate()
        static.wait(timeout=10)


def test_personal_binding(personal):
    c = personal
    assert "already bound" in c.run(
        "-c",
        "from backend.cloud.auth import manage; import secrets; manage('create','bob',secrets.token_urlsafe())",
        success=False,
    )
    assert "profile mismatch" in c.run(
        "-m",
        "backend.cloud.auth",
        "list",
        env=dict(c.env(), EXAM_CLOUD_PROFILE="strict"),
        success=False,
    )
    missing = c.env()
    del missing["EXAM_CLOUD_PROFILE"]
    assert "profile mismatch" in c.run(
        "-m", "backend.cloud.auth", "list", env=missing, success=False
    )
    assert "unknown EXAM_CLOUD_PROFILE" in c.run(
        "-m",
        "backend.cloud.auth",
        "list",
        env=dict(c.env(), EXAM_CLOUD_PROFILE="typo"),
        success=False,
    )
    c.run(
        "-c",
        "import backend.app",
        env=dict(c.env(), EXAMNOTEBOOK_CLOUD="0"),
        success=False,
    )
    for mapping in (
        {"alice": c.urls["alice"], "bob": c.client_origin},
        {"alice": "http://worker-alice:8044"},
        {"bob": c.urls["alice"]},
    ):
        c.run(
            "-c",
            "from backend.cloud.gateway import validate_map; validate_map()",
            env=dict(c.env(), EXAM_BACKENDS=json.dumps(mapping)),
            success=False,
        )
    c.start()
    a = c.clients["alice"]
    c.login("alice")
    from backend.cloud.config import sign

    link = c.root / "links" / "alice"
    row = json.loads((link / "policy.json").read_bytes())
    row.pop("profile")
    for extra in ({}, {"profile": "strict"}):
        token = sign(
            (link / "service.key").read_bytes(),
            "workspace",
            30,
            sub="alice",
            request="GET " + NB + "?",
            policy=row,
            **extra,
        )
        assert (
            httpx.get(
                c.urls["alice"] + NB,
                headers={"host": "personal.internal.invalid", "x-exam-cloud": token},
                trust_env=False,
            ).status_code
            == 403
        )
    (link / "policy.json").write_text(json.dumps(row), "utf8")
    assert a.get("/auth/me").status_code == 403
    assert a.get(NB).status_code == 403


def test_listener(monkeypatch):
    from argparse import Namespace

    from backend.cloud import __main__ as cli

    monkeypatch.setattr(cli, "PERSONAL", True)
    node = {
        "BackendState": "Running",
        "Self": {"DNSName": "test.demo.ts.net.", "TailscaleIPs": ["100.66.2.3"]},
    }
    monkeypatch.setattr(
        cli.subprocess, "check_output", lambda args, timeout: json.dumps(node)
    )
    monkeypatch.setenv("EXAM_ORIGIN", "https://test.demo.ts.net:8443")
    args = {
        "role": "gateway",
        "port": 8443,
        "container": False,
        "tailscale_ip": "100.66.2.3",
        "key": "fake",
        "cert": "fake",
    }
    assert cli.listener(Namespace(**args))[0] == "100.66.2.3"
    for changes in (
        {"container": True},
        {"role": "worker"},
        {"port": 80},
        {"key": None},
        {"cert": None},
        {"tailscale_ip": "0.0.0.0"},
        {"tailscale_ip": "100.66.2.4"},
        {"tailscale_ip": "8.8.8.8"},
    ):
        with pytest.raises(ValueError):
            cli.listener(Namespace(**(args | changes)))
    for origin in (
        "http://test.demo.ts.net:8443",
        "https://*.ts.net:8443",
        "https://other.demo.ts.net:8443",
    ):
        monkeypatch.setenv("EXAM_ORIGIN", origin)
        with pytest.raises(ValueError):
            cli.listener(Namespace(**args))


def test_personal_no_execution(monkeypatch):
    from backend.cloud import policy
    from backend.workspace.forge import (
        html_verifier,
        visual_rasterizer,
    )
    from backend.workspace.forge import verification_sandbox as sandbox

    monkeypatch.setattr(policy, "CLOUD", True)
    assert not sandbox.run_python_sandbox("print(1)").ok
    assert not sandbox.run_sql_memory_sandbox("SELECT 1").ok
    assert visual_rasterizer._resolve_node_executable() is None
    report = asyncio.run(html_verifier.verify_bundled_html_async("<html></html>"))
    assert report.status == "skipped" and not report.passed


def test_gateway_limit_concurrency_at_least_256():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for rel in ("backend/cloud/__main__.py", "desktop/personal_host.py"):
        src = (root / rel).read_text(encoding="utf-8")
        matches = [int(m) for m in re.findall(r"limit_concurrency\s*=\s*(\d+)", src)]
        assert matches, f"limit_concurrency missing in {rel}"
        assert all(v >= 256 for v in matches), f"{rel} has limit_concurrency < 256: {matches}"
