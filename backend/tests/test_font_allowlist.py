"""Exact 60-entry static font allowlist & immutable caching tests (Item 133 1C)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from starlette.testclient import TestClient

from backend.cloud import gateway


REPO_ROOT = Path(__file__).resolve().parents[2]
FONTS_SRC = REPO_ROOT / "frontend" / "public" / "fonts"


def test_public_font_allowlist_matches_60_disk_woff2_files_and_serves_immutable(
    tmp_path: Path, monkeypatch
) -> None:
    disk_woff2 = sorted(
        "/" + p.relative_to(REPO_ROOT / "frontend" / "public").as_posix()
        for p in FONTS_SRC.rglob("*.woff2")
    )
    assert len(disk_woff2) == 60
    assert {p.encode("ascii") for p in disk_woff2} == gateway.PUBLIC_FONT_PATHS

    # Zero raw TTF/OTF bundled in public/fonts
    assert list(FONTS_SRC.rglob("*.ttf")) == []
    assert list(FONTS_SRC.rglob("*.otf")) == []

    # Boot isolated Gateway pointing to a temp dist containing a copy of public/fonts
    cloud_root = tmp_path / "cloud_root"
    cloud_root.mkdir(parents=True, exist_ok=True)
    dist_dir = tmp_path / "dist"
    shutil.copytree(FONTS_SRC, dist_dir / "fonts")
    (dist_dir / "index.html").write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")

    origin = "http://127.0.0.1:18443"
    monkeypatch.setenv("EXAM_CLOUD_ROOT", str(cloud_root))
    monkeypatch.setenv("EXAM_ORIGIN", origin)
    monkeypatch.setenv("EXAM_BACKENDS", json.dumps({}))
    monkeypatch.setattr(gateway, "PERSONAL", False)
    monkeypatch.setattr(gateway, "check_runtime", lambda: None)
    monkeypatch.setattr(gateway, "validate_map", lambda: {})
    monkeypatch.setattr(gateway, "Auth", lambda: None)

    app = gateway.Gateway()
    app.dist = dist_dir

    client = TestClient(app, base_url=origin)
    if True:
        for path in disk_woff2:
            res = client.get(path)
            assert res.status_code == 200, path
            assert res.headers["content-type"] == "font/woff2", path
            assert res.content[:4] == b"wOF2", path
            assert res.headers.get_list("cache-control") == [
                "public, max-age=31536000, immutable"
            ], path

            head = client.head(path)
            assert head.status_code == 200, path
            assert head.headers["content-type"] == "font/woff2", path
            assert head.headers.get_list("cache-control") == [
                "public, max-age=31536000, immutable"
            ], path
            assert head.content == b"", path

        # Warm conditional cache check (ETag -> 304) on new 500-000-core shard
        core500 = "/fonts/wenyuan-serif-sc/wenyuan-serif-500-000-core.woff2"
        cold = client.get(core500)
        etag = cold.headers.get("etag")
        assert etag, "Expected ETag header on static font response"
        warm = client.get(core500, headers={"If-None-Match": etag})
        assert warm.status_code == 304
        assert warm.headers.get_list("cache-control") == [
            "public, max-age=31536000, immutable"
        ]

        # Non-allowlisted paths MUST fail closed with 403 + no-store
        for blocked in (
            "/fonts/wenyuan-serif-sc/wenyuan-serif-500-999-ext.woff2",
            "/fonts/wenyuan-serif-sc/wenyuan-serif-450-000-core.woff2",
            "/fonts/wenyuan-serif-sc/OFL.txt",
            "/fonts/wenyuan-serif-sc/WenYuanSerifSCVF.ttf",
            "/fonts/tex-gyre-termes/GUST-FONT-LICENSE.txt",
            "/fonts/liberation-serif/liberation-serif-400.woff2",
            "/fonts/unknown-dir/evil.woff2",
            "/fonts/wenyuan-serif-sc/%2e%2e/outfit/outfit-latin.woff2",
            "/fonts/%2e%2e/index.html",
        ):
            r = client.get(blocked)
            assert r.status_code == 403, blocked
            assert r.headers.get_list("cache-control") == ["no-store"], blocked

        # Write methods against allowlisted fonts are also 403
        for method in ("POST", "PUT", "DELETE"):
            r = client.request(method, core500)
            assert r.status_code == 403, method
