"""PR 1 regression tests: Personal cloud sandbox hosts, CSP invariants, and Forge HTML preview."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.cloud.routes import permitted
from backend.tests.test_cloud import API, NB, Cluster, ok
from backend.tests.test_personal import Personal, desktop_seed
from backend.workspace.sandbox_host import (
    FORGE_HTML_HOST_CSP,
    FORGE_HTML_HOST_HTML,
    FORGE_HTML_SANDBOX_CSP,
    SANDBOX_HOST_CSP,
    SANDBOX_HOST_HTML,
)

pytestmark = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)


def _extract_directive(csp: str, name: str) -> str:
    for part in csp.split(";"):
        part = part.strip()
        if part.lower().startswith(name.lower() + " "):
            return part
    return ""


def _seed_html_artifact(data_dir: Path, notebook_id: str, artifact_id: str = "art-pr1-demo") -> None:
    """Seed a deterministic Forge interactive HTML artifact directly into the isolated workspace DB."""
    db_path = data_dir / "workspace.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        now = "2026-12-24T10:00:00Z"
        html_doc = (
            "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<title>PR1 Demo</title></head><body>"
            "<h1 id='demo-title'>Interactive PR1 Page</h1>"
            "<button id='inc-btn' type='button'>+1</button>"
            "<span id='counter'>0</span>"
            "<script>document.getElementById('inc-btn').addEventListener('click',function(){"
            "var c=document.getElementById('counter');c.textContent=String(Number(c.textContent)+1);"
            "});</script></body></html>"
        )
        conn.execute(
            """
            INSERT INTO forge_html_artifacts (
                id, notebook_id, title, page_type, depth, prompt,
                source_ids_json, conversation_ids_json, config_json,
                current_revision, current_html, meta_json, verification_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                notebook_id,
                "PR1 Interactive Demo",
                "simulator",
                "detailed",
                "demo",
                "[]",
                "[]",
                json.dumps({"visual_style": "lab"}),
                1,
                html_doc,
                "{}",
                json.dumps({"status": "passed"}),
                now,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO forge_html_versions (
                id, artifact_id, notebook_id, revision, instruction,
                html_content, provider, model, verification_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ver-pr1-1",
                artifact_id,
                notebook_id,
                1,
                "init",
                html_doc,
                "hub",
                "fixture-flash",
                json.dumps({"status": "passed"}),
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _probe_gateway_index_and_sandbox(env: dict[str, str], dist_dir: Path) -> dict[str, object]:
    """Run an isolated in-process ASGI check against backend.cloud.gateway with a synthetic dist."""
    script = """
import asyncio, json, os, sys
from pathlib import Path
import httpx
from backend.cloud.gateway import Gateway

dist_dir = Path(sys.argv[1])
origin = os.environ["EXAM_ORIGIN"]

async def main():
    gw = Gateway()
    gw.dist = dist_dir
    transport = httpx.ASGITransport(app=gw, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
        out = {}
        for key, method, path in [
            ("index", "GET", "/"),
            ("frame_get", "GET", "/sandbox/frame"),
            ("frame_head", "HEAD", "/sandbox/frame"),
            ("frame_post", "POST", "/sandbox/frame"),
            ("html_get", "GET", "/sandbox/html-host"),
            ("html_head", "HEAD", "/sandbox/html-host"),
            ("html_post", "POST", "/sandbox/html-host"),
            ("other_get", "GET", "/sandbox/unknown"),
        ]:
            resp = await client.request(method, path)
            out[key] = {
                "status": resp.status_code,
                "headers": {k.lower(): v for k, v in resp.headers.items()},
                "text": resp.text if method == "GET" else "",
            }
    print(json.dumps(out))

asyncio.run(main())
"""
    res = subprocess.run(
        [sys.executable, "-c", script, str(dist_dir)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return json.loads(res.stdout)


def test_route_allowlist_and_sandbox_constants():
    preview_path = "/api/v1/notebooks/nb_1/forge/html-artifacts/art_1/preview"
    assert permitted("GET", preview_path, personal=True) is True
    assert permitted("GET", preview_path, personal=False) is False
    assert permitted("POST", preview_path, personal=True) is False
    assert permitted("GET", "/api/v1/sandbox/frame", personal=True) is False
    assert permitted("GET", "/api/v1/sandbox/frame", personal=False) is False

    for csp in (SANDBOX_HOST_CSP, FORGE_HTML_SANDBOX_CSP, FORGE_HTML_HOST_CSP):
        assert "sandbox allow-scripts" in csp
        assert "allow-same-origin" not in csp
        assert "connect-src 'none'" in csp
        assert "frame-ancestors 'self'" in csp
        assert "form-action 'none'" in csp
        assert "base-uri 'none'" in csp

    assert "sn-sandbox-host-ready" in SANDBOX_HOST_HTML
    assert "data-sn-document-policy" in SANDBOX_HOST_HTML
    assert "forge-html-host-ready" in FORGE_HTML_HOST_HTML
    assert "forge-html-mount" in FORGE_HTML_HOST_HTML
    assert "allow-same-origin" not in FORGE_HTML_HOST_HTML


def test_strict_gateway_blocks_sandbox_and_keeps_frame_src_none(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><html><head></head><body>ok</body></html>", "utf-8")

    c = Cluster(tmp_path / "strict_cloud")
    try:
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        c.admin("create", "bob", c.pw["bob"])

        probe = _probe_gateway_index_and_sandbox(c.env(), dist)
        idx = probe["index"]
        assert idx["status"] == 200
        assert '<meta name="exam-profile" content="strict">' in idx["text"]
        idx_csp = idx["headers"]["content-security-policy"]
        assert _extract_directive(idx_csp, "frame-src") == "frame-src 'none'"
        script_src = _extract_directive(idx_csp, "script-src")
        assert script_src == "script-src 'self'"
        assert "'unsafe-inline'" not in script_src
        assert "'unsafe-eval'" not in script_src
        assert "object-src 'none'" in idx_csp
        assert "frame-ancestors 'none'" in idx_csp

        assert probe["frame_get"]["status"] == 403
        assert probe["frame_head"]["status"] == 403
        assert probe["frame_post"]["status"] == 403
        assert probe["html_get"]["status"] == 403
        assert probe["html_head"]["status"] == 403
        assert probe["html_post"]["status"] == 403
        assert probe["other_get"]["status"] == 403

        # Also verify live strict gateway + worker rejects preview and /api/v1/sandbox/frame
        c.start()
        a = c.clients["alice"]
        c.login("alice")
        assert a.get("/sandbox/frame").status_code == 403
        assert a.get("/sandbox/html-host").status_code == 403
        assert a.get(API + "/sandbox/frame").status_code == 403
        assert (
            a.get(f"{NB}/{c.nid}/forge/html-artifacts/art-1/preview").status_code == 403
        )
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


def test_personal_gateway_enables_isolated_sandboxes_and_authenticated_preview(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><html><head></head><body>ok</body></html>", "utf-8")

    c = Personal(tmp_path / "personal_cloud")
    try:
        c.run(
            "-c",
            "from backend.tests.test_personal import desktop_seed; desktop_seed(composer='hub')",
            env=c.local(),
        )
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])

        probe = _probe_gateway_index_and_sandbox(c.env(), dist)
        idx = probe["index"]
        assert idx["status"] == 200
        assert '<meta name="exam-profile" content="personal">' in idx["text"]
        idx_csp = idx["headers"]["content-security-policy"]
        assert _extract_directive(idx_csp, "frame-src") == "frame-src 'self'"
        script_src = _extract_directive(idx_csp, "script-src")
        assert script_src == "script-src 'self'"
        assert "'unsafe-inline'" not in script_src
        assert "'unsafe-eval'" not in script_src
        assert "object-src 'none'" in idx_csp
        assert "frame-ancestors 'none'" in idx_csp

        for key in ("frame_get", "html_get"):
            item = probe[key]
            assert item["status"] == 200
            hdrs = item["headers"]
            csp = hdrs["content-security-policy"]
            assert "sandbox allow-scripts" in csp
            assert "allow-same-origin" not in csp
            assert "connect-src 'none'" in csp
            assert "frame-ancestors 'self'" in csp
            assert hdrs["x-content-type-options"] == "nosniff"
            assert hdrs["cache-control"] == "no-store"
            assert hdrs["referrer-policy"] == "no-referrer"

        assert probe["frame_head"]["status"] == 200
        assert probe["html_head"]["status"] == 200
        assert probe["frame_post"]["status"] == 403
        assert probe["html_post"]["status"] == 403
        assert probe["other_get"]["status"] == 403

        # Start real personal gateway + worker and verify authenticated preview
        c.start()
        a = c.clients["alice"]
        c.login("alice")
        nb_id = ok(a.get(NB))[0]["id"]
        _seed_html_artifact(c.data, nb_id, "art-pr1-live")

        preview_url = f"{NB}/{nb_id}/forge/html-artifacts/art-pr1-live/preview"

        # Unauthenticated request MUST fail with 401
        with httpx.Client(base_url=c.urls["gateway"], timeout=15, trust_env=False) as anon:
            assert anon.get(preview_url).status_code == 401
            # Static host routes remain available (user-agnostic, opaque sandbox)
            assert anon.get("/sandbox/frame").status_code == 200
            assert anon.get("/sandbox/html-host").status_code == 200
            assert anon.get(API + "/sandbox/frame").status_code == 401

        # Authenticated request succeeds with strict sandbox CSP
        res = a.get(preview_url)
        assert res.status_code == 200
        assert "text/html" in res.headers.get("content-type", "")
        assert "Interactive PR1 Page" in res.text
        assert "data-sn-document-policy" in res.text
        assert "connect-src 'none'" in res.text
        preview_csp = res.headers.get("content-security-policy", "")
        assert "sandbox allow-scripts" in preview_csp
        assert "allow-same-origin" not in preview_csp
        if "local.adguard.org" not in preview_csp:
            assert "connect-src 'none'" in preview_csp
        assert res.headers.get("x-content-type-options") == "nosniff"

        # /api/v1/sandbox/frame remains blocked in cloud gateway
        assert a.get(API + "/sandbox/frame").status_code == 403
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


def test_desktop_static_frontend_respects_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from backend.cloud import desktop as cloud_desktop

    fake_root = tmp_path / "repo"
    dist = fake_root / "frontend" / "dist"
    for sub in ("assets", "fonts", "icons"):
        (dist / sub).mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><html><head></head><body>desk</body></html>", "utf-8")
    (dist / "manifest.webmanifest").write_text("{}", "utf-8")
    monkeypatch.setattr(cloud_desktop, "__file__", str(fake_root / "backend" / "cloud" / "desktop.py"))

    # Personal / default desktop sidecar frontend allows same-origin sandbox hosts
    monkeypatch.delenv("EXAM_CLOUD_PROFILE", raising=False)
    app_personal = cloud_desktop.frontend("http://127.0.0.1:8443")
    with TestClient(app_personal, base_url="http://127.0.0.1") as client:
        idx = client.get("/")
        assert idx.status_code == 200
        idx_csp = idx.headers["content-security-policy"]
        assert "frame-src 'self'" in idx_csp
        assert _extract_directive(idx_csp, "script-src") == "script-src 'self'"
        f1 = client.get("/sandbox/frame")
        f2 = client.get("/sandbox/html-host")
        assert f1.status_code == 200
        assert f2.status_code == 200
        assert "connect-src 'none'" in f1.headers["content-security-policy"]
        assert "connect-src 'none'" in f2.headers["content-security-policy"]
        assert f1.headers["x-content-type-options"] == "nosniff"
        assert f2.headers["x-content-type-options"] == "nosniff"

    # Strict profile keeps frame-src 'none' and refuses sandbox routes
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", "strict")
    app_strict = cloud_desktop.frontend("http://127.0.0.1:8443")
    with TestClient(app_strict, base_url="http://127.0.0.1") as client:
        idx = client.get("/")
        assert idx.status_code == 200
        assert "frame-src 'none'" in idx.headers["content-security-policy"]
        assert client.get("/sandbox/frame").status_code == 403
        assert client.get("/sandbox/html-host").status_code == 403


def test_local_mode_sandbox_compatibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    cfg.mkdir()
    data.mkdir()
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    from backend.app import app

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"origin": "http://127.0.0.1", "x-examnotebook-action": "workspace"},
    ) as client:
        frame = client.get("/api/v1/sandbox/frame")
        assert frame.status_code == 200
        assert "sandbox allow-scripts" in frame.headers["content-security-policy"]
        assert "connect-src 'none'" in frame.headers["content-security-policy"]
        assert "frame-ancestors 'self'" in frame.headers["content-security-policy"]

        nb_id = ok(client.post(NB, json={"title": "Local Compat"}))["id"]
        _seed_html_artifact(data, nb_id, "art-local-1")
        prev = client.get(f"{NB}/{nb_id}/forge/html-artifacts/art-local-1/preview")
        assert prev.status_code == 200
        assert "Interactive PR1 Page" in prev.text
        assert "sandbox allow-scripts" in prev.headers["content-security-policy"]
        assert "connect-src 'none'" in prev.headers["content-security-policy"]
