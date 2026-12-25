"""PR 2 regression & security tests: personal-mode permissions, A-F capabilities, strict invariants."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import zipfile
from pathlib import Path

import httpx
import pytest

from backend.cloud.routes import permitted
from backend.tests.test_cloud import API, NB, Cluster, ok
from backend.tests.test_personal import Personal, desktop_seed
from backend.workspace.providers.crypto import encrypt_secret
from backend.workspace.providers.registry import (
    ProviderModelEntry,
    ProviderRuntimeConfig,
)

pytestmark = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)


def _seed_extra_workspace_state(data_dir: Path, config_dir: Path) -> dict[str, str]:
    """Seed disabled provider, local_cli provider, local Ollama provider, and MinerU cloud token."""
    db_path = data_dir / "workspace.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        now = "2026-12-24T10:00:00Z"
        # Ensure we use the seeded workspace master.key for secret encryption
        import os

        old_cfg = os.environ.get("EXAMNOTEBOOK_CONFIG_DIR")
        os.environ["EXAMNOTEBOOK_CONFIG_DIR"] = str(config_dir)
        try:
            enc_key = encrypt_secret("sk-synthetic-disabled-key-0001")
            enc_mineru = encrypt_secret("mineru-secret-token-super-private-9999")
        finally:
            if old_cfg is None:
                os.environ.pop("EXAMNOTEBOOK_CONFIG_DIR", None)
            else:
                os.environ["EXAMNOTEBOOK_CONFIG_DIR"] = old_cfg

        # 1. Second enabled API provider for slot switching
        second_pid = "prov-second-enabled"
        second_models = [
            {
                "id": "second-chat-model",
                "display_name": "Second Chat",
                "enabled": True,
                "vendor": "openai",
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
                "supports_vision": True,
                "supports_reasoning": True,
                "supports_tools": True,
                "supports_web_search": False,
                "web_search_mode": "none",
                "slots": ["chat", "vision", "reasoning"],
            }
        ]
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                second_pid,
                "openai",
                "Second Enabled API",
                "openai_compat",
                "https://models.example/v1",
                enc_key,
                1,
                json.dumps(second_models),
                "{}",
                now,
                now,
            ),
        )

        # 2. Disabled API provider (must NOT be bindable or refreshable in personal mode)
        disabled_pid = "prov-disabled-api"
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                disabled_pid,
                "openai",
                "Disabled API",
                "openai_compat",
                "https://models.example/v1",
                enc_key,
                0,
                json.dumps(second_models),
                "{}",
                now,
                now,
            ),
        )

        # 3. Local CLI provider (must remain hidden and unbindable in personal mode)
        cli_pid = "prov-local-cli"
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cli_pid,
                "claude_cli",
                "Claude CLI",
                "local_cli",
                "",
                "",
                1,
                json.dumps(second_models),
                "{}",
                now,
                now,
            ),
        )

        # 4. Persisted local Ollama provider (loopback, no API key)
        ollama_pid = "prov-local-ollama"
        ollama_models = [
            {
                "id": "qwen2.5:7b",
                "display_name": "Qwen 2.5 7B",
                "enabled": True,
                "vendor": "qwen",
                "input_modalities": ["text"],
                "output_modalities": ["text"],
                "supports_vision": False,
                "supports_reasoning": False,
                "supports_tools": True,
                "supports_web_search": False,
                "web_search_mode": "none",
                "slots": ["chat"],
            }
        ]
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ollama_pid,
                "ollama",
                "Local Ollama",
                "openai_compat",
                "http://127.0.0.1:11434/v1",
                "",
                1,
                json.dumps(ollama_models),
                "{}",
                now,
                now,
            ),
        )

        # 5. Seed MinerU cloud token (cloud_api mode) so personal mode can switch to mineru,
        # while verifying GET never leaks the raw token or local paths.
        parser_settings = {
            "pdf_parser": "builtin",
            "office_parser": "builtin",
            "image_parser": "vision_or_ocr",
            "image_vision_enabled": True,
            "fallback_to_builtin": True,
            "mineru_mode": "cloud_api",
            "mineru_api_base": "https://mineru.net/api/v4",
            "mineru_api_token_encrypted": enc_mineru,
            "docling_serve_url": "",
            "retrieval_strategy": "auto",
            "embedding_backend": "local_onnx",
        }
        conn.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("parser_retrieval_v1", json.dumps(parser_settings), now),
        )
        conn.commit()
        return {
            "second_pid": second_pid,
            "disabled_pid": disabled_pid,
            "cli_pid": cli_pid,
            "ollama_pid": ollama_pid,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Route allowlist unit tests (personal vs strict & path traversal checks)
# ---------------------------------------------------------------------------


def test_route_allowlist_personal_vs_strict():
    # Personal newly allowed routes
    for method, path in [
        ("POST", "/api/v1/skills"),
        ("PATCH", "/api/v1/skills/custom:my-skill_1"),
        ("DELETE", "/api/v1/skills/custom:my-skill_1"),
        ("PATCH", "/api/v1/skills/builtin:style-concise"),
        ("PATCH", "/api/v1/skills/custom:group/sub-skill"),
        ("POST", "/api/v1/skills/import-upload"),
        ("POST", "/api/v1/skills/import-url"),
        ("PUT", "/api/v1/settings/desktop-preferences"),
        ("PUT", "/api/v1/providers/slots"),
        ("GET", "/api/v1/providers/abc_123/models"),
        ("GET", "/api/v1/providers/local-cli/agy_cli/usage"),
        ("GET", "/api/v1/knowledge/parsers"),
        ("PUT", "/api/v1/knowledge/parsers/settings"),
    ]:
        assert permitted(method, path, personal=True), f"personal should allow {method} {path}"

    # Strict MUST NOT gain any newly allowed personal routes (except pre-existing strict BYOK/parser routes)
    for method, path in [
        ("POST", "/api/v1/skills"),
        ("PATCH", "/api/v1/skills/custom:my-skill"),
        ("DELETE", "/api/v1/skills/custom:my-skill"),
        ("POST", "/api/v1/skills/import-upload"),
        ("POST", "/api/v1/skills/import-url"),
        ("PUT", "/api/v1/settings/desktop-preferences"),
        ("GET", "/api/v1/providers/local-cli/agy_cli/usage"),
        ("GET", "/api/v1/knowledge/parsers"),
    ]:
        assert not permitted(method, path, personal=False), f"strict must deny {method} {path}"

    # Path traversal and standalone dot segments in :skill_id MUST be rejected in both modes
    from backend.cloud.gateway import PERSONAL_SKILL_PATH

    for bad_path in [
        "/api/v1/skills/.",
        "/api/v1/skills/custom:a/./b",
        "/api/v1/skills/..%2fsecret",
        "/api/v1/skills/custom:../etc/passwd",
        "/api/v1/skills/../providers",
        "/api/v1/skills/a/../../b",
    ]:
        assert not permitted("PATCH", bad_path, personal=True), bad_path
        assert not permitted("DELETE", bad_path, personal=True), bad_path
        assert PERSONAL_SKILL_PATH.fullmatch(bad_path.encode("ascii")) is None, bad_path

    # Hard security red lines MUST stay denied in personal mode
    for method, path in [
        ("POST", "/api/v1/providers"),
        ("PATCH", "/api/v1/providers/abc"),
        ("DELETE", "/api/v1/providers/abc"),
        ("POST", "/api/v1/providers/abc/test"),
        ("POST", "/api/v1/providers/abc/models/auto-select"),
        ("POST", "/api/v1/providers/codex/start"),
        ("POST", "/api/v1/providers/codex/logout"),
        ("POST", "/api/v1/providers/local-cli/claude_cli/enable"),
        ("POST", "/api/v1/providers/local-cli/agy_cli/enable"),
        ("PUT", "/api/v1/providers/local-cli/agy_cli/personal-sharing"),
        ("GET", "/api/v1/providers/local-cli/claude_cli/usage"),
        ("PUT", "/api/v1/providers/web-search/config"),
        ("DELETE", "/api/v1/providers/web-search/config"),
        ("POST", "/api/v1/providers/web-search/test"),
        ("GET", "/api/v1/settings/storage"),
        ("PUT", "/api/v1/settings/storage"),
        ("POST", "/api/v1/settings/storage/open"),
        ("POST", "/api/v1/settings/storage/pick-directory"),
        ("GET", "/api/v1/obsidian/vaults"),
        ("POST", "/api/v1/obsidian/vaults"),
        ("POST", "/api/v1/notebooks/11111111-2222-3333-4444-555555555555/obsidian/sync/run"),
        ("POST", "/api/v1/notebooks/11111111-2222-3333-4444-555555555555/sources/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/open-local"),
        ("POST", "/api/v1/notebooks/11111111-2222-3333-4444-555555555555/sources/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/sync-local"),
    ]:
        assert not permitted(method, path, personal=True), f"personal MUST deny {method} {path}"


# ---------------------------------------------------------------------------
# 2. Policy & Quality Engine unit tests (personal vs strict + Ollama SSRF)
# ---------------------------------------------------------------------------


def test_quality_engines_enabled_in_personal_and_blocked_in_strict(monkeypatch):
    from backend.cloud import policy
    from backend.workspace.forge import html_verifier, visual_rasterizer
    from backend.workspace.forge import verification_sandbox as sandbox
    from backend.workspace.knowledge import ocr

    # Strict: CLOUD=True, PERSONAL=False -> all blocked
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", False)
    assert not sandbox.run_python_sandbox("print(1)").ok
    assert visual_rasterizer._resolve_node_executable() is None
    strict_report = asyncio.run(html_verifier.verify_bundled_html_async("<html></html>"))
    assert strict_report.status == "skipped" and not strict_report.passed
    assert ocr._find_powershell() is None

    # Personal: CLOUD=True, PERSONAL=True -> L2 sandbox & node rasterizer & OCR allowed
    monkeypatch.setattr(policy, "PERSONAL", True)
    res = sandbox.run_python_sandbox("__VERIFY_RESULT__['x'] = 2 + 2")
    assert res.ok and res.payload.get("x") == 4
    sql_res = sandbox.run_sql_memory_sandbox("CREATE TABLE t(a INT); INSERT INTO t VALUES (7); SELECT a FROM t;")
    assert sql_res.ok and sql_res.payload.get("rows") == [[7]]
    # Node availability depends on host PATH, but must NOT be forced None by cloud check
    import shutil

    expected_node = shutil.which("node") or shutil.which("node.exe")
    assert visual_rasterizer._resolve_node_executable() == expected_node
    # Windows OCR finder must not be blocked on win32 in personal mode
    import sys

    if sys.platform == "win32":
        assert ocr._find_powershell() is not None


def test_personal_ollama_exception_and_ssrf_boundaries(monkeypatch):
    from backend.cloud import policy
    from backend.workspace.common import WorkspaceError
    from backend.workspace.providers import adapters

    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setattr(policy, "enabled", lambda: {"enabled": True, "allow_web_search": 1})

    # Persisted local/LAN Ollama endpoints are allowed in personal mode without API key
    for good_url in (
        "http://127.0.0.1:11434/v1",
        "http://localhost:11434/v1",
        "http://192.168.1.50:11434/v1",
        "http://10.0.0.8:11434/v1",
        "http://172.16.5.2:11434/v1",
    ):
        assert policy.is_personal_ollama("ollama", "openai_compat", good_url, persisted=True)
        policy.provider("openai_compat", good_url, preset_id="ollama", persisted=True)

        cfg = ProviderRuntimeConfig(
            id="prov-ollama",
            preset_id="ollama",
            name="Ollama",
            protocol="openai_compat",
            base_url=good_url,
            api_key="",
            enabled=True,
            models=(ProviderModelEntry(id="qwen2.5:7b", display_name="Qwen", enabled=True),),
        )
        policy.check_model(cfg, "qwen2.5:7b")

    # Non-persisted (HTTP input) Ollama MUST be rejected
    with pytest.raises(WorkspaceError):
        policy.provider("openai_compat", "http://127.0.0.1:11434/v1", preset_id="ollama", persisted=False)

    # Non-Ollama preset with local URL MUST be rejected even when persisted
    with pytest.raises(WorkspaceError):
        policy.provider("openai_compat", "http://127.0.0.1:11434/v1", preset_id="openai", persisted=True)

    # Cloud metadata / link-local / unspecified / userinfo URLs MUST be rejected even for persisted Ollama
    for bad_url in (
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0:11434/v1",
        "http://user:pass@127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1?x=1",
        "http://metadata.google.internal/v1",
    ):
        assert not policy.is_personal_ollama("ollama", "openai_compat", bad_url, persisted=True)
        with pytest.raises(WorkspaceError):
            policy.provider("openai_compat", bad_url, preset_id="ollama", persisted=True)

    # Strict mode MUST reject even persisted local Ollama
    monkeypatch.setattr(policy, "PERSONAL", False)
    assert not policy.is_personal_ollama("ollama", "openai_compat", "http://127.0.0.1:11434/v1", persisted=True)
    with pytest.raises(WorkspaceError):
        policy.provider("openai_compat", "http://127.0.0.1:11434/v1", preset_id="ollama", persisted=True)

    # Verify _build_client bypasses PublicAsyncTransport ONLY when allow_local_ollama=True & PERSONAL=True
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setattr(policy, "PERSONAL", True)
    client_ollama = adapters._build_client(timeout_seconds=5.0, allow_local_ollama=True)
    assert not isinstance(client_ollama._transport, adapters.PublicAsyncTransport)
    client_public = adapters._build_client(timeout_seconds=5.0, allow_local_ollama=False)
    assert isinstance(client_public._transport, adapters.PublicAsyncTransport)


def test_skill_import_url_ssrf_blocked(monkeypatch):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.skills import _validate_skill_url

    for bad in (
        "http://example.com/SKILL.md",
        "https://127.0.0.1/SKILL.md",
        "https://localhost/SKILL.md",
        "https://169.254.169.254/latest/meta-data",
        "https://192.168.1.10/SKILL.md",
        "https://10.0.0.1/SKILL.md",
        "https://node.demo.ts.net:8443/SKILL.md",
        "https://service.local/SKILL.md",
        "https://user:pass@example.com/SKILL.md",
    ):
        with pytest.raises(WorkspaceError) as exc:
            _validate_skill_url(httpx.URL(bad))
        assert exc.value.status == 422, bad

    # Valid public HTTPS URL passes validation
    ok_url = _validate_skill_url(httpx.URL("https://raw.githubusercontent.com/user/repo/main/SKILL.md"))
    assert ok_url.scheme == "https"


# ---------------------------------------------------------------------------
# 3. Full end-to-end Personal vs Strict Gateway + Worker integration tests
# ---------------------------------------------------------------------------


def test_personal_mode_pr2_permissions_and_security_negatives(tmp_path: Path):
    c = Personal(tmp_path / "personal_pr2")
    try:
        c.run(
            "-c",
            "from backend.tests.test_personal import desktop_seed; desktop_seed(composer='hub')",
            env=c.local(),
        )
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        seeded = _seed_extra_workspace_state(c.data, c.config)

        c.start()
        c.login("alice")
        a = c.clients["alice"]

        # --- Module 1: Skills CRUD + Upload Import + URL SSRF rejection ---
        created_skill = ok(
            a.post(
                API + "/skills",
                json={
                    "name": "PR2 Custom Skill",
                    "category": "style",
                    "description": "Concise exam derivations",
                    "scopes": ["chat", "exam"],
                    "markdown": "# PR2 Custom Skill\n\nKeep derivations concise.",
                    "enabled_global": False,
                },
            )
        )
        sid = created_skill["id"]
        assert sid.startswith("custom:")

        patched_skill = ok(
            a.patch(
                API + "/skills/" + sid,
                json={"name": "PR2 Renamed Skill", "enabled_global": True},
            )
        )
        assert patched_skill["name"] == "PR2 Renamed Skill"
        assert patched_skill["enabled_global"] is True

        # Browser encodeURIComponent (%3A) form must also work end-to-end through Gateway + Worker
        encoded_sid = sid.replace(":", "%3A")
        patched_encoded = ok(
            a.patch(
                API + "/skills/" + encoded_sid,
                json={"name": "PR2 Encoded Skill"},
            )
        )
        assert patched_encoded["name"] == "PR2 Encoded Skill"
        # Encoded traversal MUST be blocked by gateway
        assert a.patch(API + "/skills/custom%3A..%2Fsecret", json={"name": "x"}).status_code == 403
        assert a.delete(API + "/skills/..%2Fproviders").status_code == 403

        # Builtin global toggle allowed, editing builtin content remains 403
        assert a.patch(
            API + "/skills/builtin:discipline-math",
            json={"markdown": "tampered"},
        ).status_code == 403

        # Upload import (preview -> confirm)
        md_bytes = b"---\nname: Uploaded PR2 Skill\ncategory: style\n---\n# Uploaded\n\nHello.\n"
        preview_res = ok(
            a.post(
                API + "/skills/import-upload",
                files={"file": ("pr2.md", md_bytes, "text/markdown")},
                data={"confirm": "false"},
            )
        )
        assert preview_res["saved"] is False
        sha = preview_res["content_sha256"]
        confirm_res = ok(
            a.post(
                API + "/skills/import-upload",
                files={"file": ("pr2.md", md_bytes, "text/markdown")},
                data={"confirm": "true", "expected_sha256": sha},
            )
        )
        assert confirm_res["saved"] is True
        uploaded_id = confirm_res["skill"]["id"]

        # Delete custom skills
        assert a.delete(API + "/skills/" + sid).status_code == 204
        assert a.delete(API + "/skills/" + uploaded_id).status_code == 204

        # URL import SSRF negative tests (must reject loopback, metadata, private LAN, non-HTTPS)
        for bad_url in (
            "http://127.0.0.1:18311/api/v1/health",
            "https://127.0.0.1/SKILL.md",
            "https://169.254.169.254/latest/meta-data",
            "https://192.168.1.1/SKILL.md",
            "http://example.com/SKILL.md",
        ):
            r = a.post(API + "/skills/import-url", json={"url": bad_url, "confirm": False})
            assert r.status_code == 422, (bad_url, r.status_code, r.text)

        # --- Module 2: Desktop preferences write-back ---
        pref_get = ok(a.get(API + "/settings/desktop-preferences"))
        assert pref_get["preferences"]["readingZhFont"] == "wenyuan-serif"
        assert pref_get["preferences"]["uiZhFont"] == "wenyuan-sans"
        next_prefs = dict(pref_get["preferences"])
        next_prefs["themeMode"] = "light"
        next_prefs["readingSize"] = 18.0
        next_prefs["readingZhFont"] = "wenyuan-rounded"
        next_prefs["readingLatinFont"] = "outfit"
        next_prefs["uiZhFont"] = "wenyuan-rounded"
        next_prefs["uiLatinFont"] = "outfit"
        pref_put = ok(
            a.put(
                API + "/settings/desktop-preferences",
                json={
                    "scope": pref_get["scope"],
                    "revision": pref_get["revision"] + 1,
                    "preferences": next_prefs,
                },
            )
        )
        assert pref_put["revision"] == pref_get["revision"] + 1
        saved_prefs = ok(a.get(API + "/settings/desktop-preferences"))["preferences"]
        assert saved_prefs["themeMode"] == "light"
        assert saved_prefs["readingZhFont"] == "wenyuan-rounded"
        assert saved_prefs["readingLatinFont"] == "outfit"
        assert saved_prefs["uiZhFont"] == "wenyuan-rounded"
        assert saved_prefs["uiLatinFont"] == "outfit"
        bad_font = a.put(
            API + "/settings/desktop-preferences",
            json={
                "scope": pref_get["scope"],
                "revision": pref_put["revision"] + 1,
                "preferences": {**next_prefs, "readingZhFont": "evil; background:url(x)"},
            },
        )
        assert bad_font.status_code == 422

        # --- Module 3: Providers read-only + slot switching + refresh (F) ---
        prov_list = ok(a.get(API + "/providers"))
        prov_ids = {p["id"] for p in prov_list["providers"]}
        assert seeded["second_pid"] in prov_ids
        assert seeded["ollama_pid"] in prov_ids
        assert seeded["cli_pid"] not in prov_ids  # local_cli hidden
        assert prov_list["local_clis"] == []
        # Never expose raw secret key
        assert "sk-synthetic-disabled-key" not in json.dumps(prov_list)

        # Switching slot to enabled API provider succeeds
        slots_updated = ok(
            a.put(
                API + "/providers/slots",
                json={
                    "slots": [
                        {
                            "slot": "chat",
                            "provider_id": seeded["second_pid"],
                            "model_id": "second-chat-model",
                        },
                        {
                            "slot": "chat_backup",
                            "provider_id": seeded["ollama_pid"],
                            "model_id": "qwen2.5:7b",
                        },
                    ]
                },
            )
        )
        slot_map = {s["slot"]: s for s in slots_updated["slots"]}
        assert slot_map["chat"]["provider_id"] == seeded["second_pid"]
        assert slot_map["chat_backup"]["provider_id"] == seeded["ollama_pid"]

        # Security negatives on slots: disabled provider, local_cli, web_search, unauthorized codex_siwc -> 403
        assert a.put(
            API + "/providers/slots",
            json={"slots": [{"slot": "chat", "provider_id": seeded["disabled_pid"], "model_id": "second-chat-model"}]},
        ).status_code == 403
        assert a.put(
            API + "/providers/slots",
            json={"slots": [{"slot": "chat", "provider_id": seeded["cli_pid"], "model_id": "second-chat-model"}]},
        ).status_code == 403
        assert a.put(
            API + "/providers/slots",
            json={"slots": [{"slot": "web_search", "provider_id": None, "model_id": ""}]},
        ).status_code == 403
        assert a.put(
            API + "/providers/slots",
            json={"slots": [{"slot": "chat", "provider_kind": "codex_siwc", "model_id": ""}]},
        ).status_code == 403

        # GET /providers/:id/models allowed (cached); refresh on disabled/cli rejected (403)
        models_resp = ok(a.get(API + f"/providers/{seeded['second_pid']}/models"))
        assert models_resp["provider_id"] == seeded["second_pid"]
        assert a.get(API + f"/providers/{seeded['disabled_pid']}/models?refresh=1").status_code == 403
        assert a.get(API + f"/providers/{seeded['cli_pid']}/models").status_code == 403

        # Refresh TTS options (?refresh=1) allowed in personal mode (not 403)
        tts_refreshed = a.get(API + "/forge/tts/options?refresh=1")
        assert tts_refreshed.status_code == 200
        # Refresh forge/knowledge models (?refresh=1) not blocked by 403
        assert a.get(API + "/forge/models?refresh=1").status_code == 200

        # Provider credential mutations MUST remain 403
        assert a.post(API + "/providers", json={"preset_id": "openai", "name": "Bad", "api_key": "sk-1"}).status_code == 403
        assert a.patch(API + f"/providers/{seeded['second_pid']}", json={"base_url": "https://evil.example/v1"}).status_code == 403
        assert a.delete(API + f"/providers/{seeded['second_pid']}").status_code == 403
        assert a.post(API + f"/providers/{seeded['second_pid']}/test").status_code == 403
        assert a.post(API + f"/providers/{seeded['second_pid']}/models/auto-select").status_code == 403
        assert a.post(API + "/providers/codex/start", json={}).status_code == 403
        assert a.post(API + "/providers/local-cli/claude_cli/enable").status_code == 403
        assert a.put(API + "/providers/web-search/config", json={}).status_code == 403
        assert a.delete(API + "/providers/web-search/config?revision=x").status_code == 403
        assert a.post(API + "/providers/web-search/test?revision=x").status_code == 403

        # --- Module 4: Parsers GET (desensitized) & PUT (non-sensitive only) ---
        parsers_overview = ok(a.get(API + "/knowledge/parsers?include_image_methods=true"))
        raw_parsers_text = json.dumps(parsers_overview, ensure_ascii=False)
        assert "mineru-secret-token-super-private-9999" not in raw_parsers_text
        assert str(tmp_path) not in raw_parsers_text
        assert parsers_overview["settings"]["has_mineru_token"] is True
        assert parsers_overview["settings"]["mineru_token_masked"] == "••••"
        assert parsers_overview["settings"]["mineru_api_base"] == ""
        assert parsers_overview["settings"]["docling_serve_url"] == ""
        assert any(m["id"] == "windows_ocr" for m in parsers_overview["image_methods"])

        # Allowed non-sensitive switches: retrieval_strategy, image_parser=local_ocr, configured cloud mineru
        updated_parsers = ok(
            a.put(
                API + "/knowledge/parsers/settings",
                json={
                    "retrieval_strategy": "hybrid",
                    "image_parser": "local_ocr",
                    "pdf_parser": "mineru",
                    "fallback_to_builtin": True,
                },
            )
        )
        assert updated_parsers["settings"]["retrieval_strategy"] == "hybrid"
        assert updated_parsers["settings"]["image_parser"] == "local_ocr"
        assert updated_parsers["settings"]["pdf_parser"] == "mineru"

        # Sensitive parser mutations MUST all return 403!
        for forbidden_payload in (
            {"mineru_api_token": "hijack-token"},
            {"clear_mineru_token": True},
            {"mineru_api_base": "https://evil.example/v4"},
            {"docling_serve_url": "http://127.0.0.1:5001"},
            {"mineru_mode": "local_cli"},
            {"pdf_parser": "docling"},      # docling_serve_url not configured
            {"pdf_parser": "markitdown"},   # local python package disallowed
        ):
            r = a.put(API + "/knowledge/parsers/settings", json=forbidden_payload)
            assert r.status_code == 403, (forbidden_payload, r.status_code, r.text)

        # --- Hard red lines: storage, obsidian, and HTTP Office open-local/sync-local -> 403 ---
        nb_id = ok(a.get(NB))[0]["id"]
        fake_src = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        for method, path in (
            ("GET", "/settings/storage"),
            ("PUT", "/settings/storage"),
            ("POST", "/settings/storage/open"),
            ("POST", "/settings/storage/pick-directory"),
            ("GET", "/obsidian/vaults"),
            ("POST", "/obsidian/vaults"),
            ("POST", f"/notebooks/{nb_id}/obsidian/sync/run"),
            ("POST", f"/notebooks/{nb_id}/sources/{fake_src}/open-local"),
            ("POST", f"/notebooks/{nb_id}/sources/{fake_src}/sync-local"),
        ):
            r = a.request(method, API + path, json={})
            assert r.status_code == 403, (method, path, r.status_code)
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


def test_disabled_empty_catalog_provider_zero_outbound_fetch(tmp_path: Path, monkeypatch):
    """P1 regression: GET /providers/{id}/models without refresh=1 MUST NOT fetch or write DB when models=[]."""
    from backend.cloud import policy
    from backend.workspace.common import WorkspaceError
    from backend.workspace.db import WorkspaceStore
    from backend.workspace.providers import routes as provider_routes

    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))

    store = WorkspaceStore(data_dir)
    store.initialize()
    now = "2026-12-24T12:00:00Z"
    enc_key = encrypt_secret("sk-disabled-empty-0001")
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "prov-disabled-empty-api",
                "openai",
                "Disabled Empty API",
                "openai_compat",
                "https://models.example/v1",
                enc_key,
                0,
                "[]",
                "{}",
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "prov-disabled-empty-ollama",
                "ollama",
                "Disabled Empty Ollama",
                "openai_compat",
                "http://127.0.0.1:11434/v1",
                "",
                0,
                "[]",
                "{}",
                now,
                now,
            ),
        )

    outbound_calls: list[str] = []

    async def _forbid_fetch(runtime):
        outbound_calls.append(runtime.id)
        raise AssertionError(f"Unexpected outbound fetch_provider_models call for {runtime.id}")

    monkeypatch.setattr(provider_routes, "fetch_provider_models", _forbid_fetch)
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "enabled", lambda: {"enabled": True, "allow_web_search": 1})

    # 1. Personal mode: refresh=False on disabled+empty API and Ollama -> returns [], zero outbound fetch, DB unchanged
    monkeypatch.setattr(policy, "PERSONAL", True)
    for pid in ("prov-disabled-empty-api", "prov-disabled-empty-ollama"):
        res = asyncio.run(provider_routes.get_provider_models(pid, refresh=False, store=store))
        assert res.provider_id == pid
        assert res.models == []
        with pytest.raises(WorkspaceError) as exc:
            asyncio.run(provider_routes.get_provider_models(pid, refresh=True, store=store))
        assert exc.value.status == 403

    # 2. Strict mode: refresh=False on disabled+empty API -> returns [], zero outbound fetch
    monkeypatch.setattr(policy, "PERSONAL", False)
    monkeypatch.setenv("EXAM_MODEL_BASES", "https://models.example/v1")
    strict_res = asyncio.run(
        provider_routes.get_provider_models("prov-disabled-empty-api", refresh=False, store=store)
    )
    assert strict_res.models == []
    with pytest.raises(WorkspaceError) as strict_exc:
        asyncio.run(
            provider_routes.get_provider_models("prov-disabled-empty-api", refresh=True, store=store)
        )
    assert strict_exc.value.status == 403

    assert outbound_calls == []
    with store.transaction(write=False) as conn:
        for pid in ("prov-disabled-empty-api", "prov-disabled-empty-ollama"):
            row = conn.execute("SELECT models_json FROM provider_configs WHERE id = ?", (pid,)).fetchone()
            assert row is not None and row["models_json"] == "[]"


def test_strict_mode_zero_regression(tmp_path: Path):
    """Strict public mode MUST NOT inherit any PR 2 personal permissions."""
    c = Cluster(tmp_path / "strict_pr2")
    try:
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        c.admin("create", "bob", c.pw["bob"])
        c.start()
        c.login("alice")
        a = c.clients["alice"]

        # All PR 2 personal-only routes stay 403 in strict mode
        for method, path in (
            ("POST", "/skills"),
            ("PATCH", "/skills/custom:demo"),
            ("DELETE", "/skills/custom:demo"),
            ("POST", "/skills/import-upload"),
            ("POST", "/skills/import-url"),
            ("PUT", "/settings/desktop-preferences"),
            ("GET", "/knowledge/parsers"),
            ("GET", "/forge/tts/options?refresh=1"),
            ("GET", "/providers/demo/models?refresh=1"),
        ):
            r = a.request(method, API + path, json={})
            assert r.status_code == 403, (method, path, r.status_code)

        # Strict PUT /knowledge/parsers/settings still blocks image_parser/pdf_parser
        assert a.put(
            API + "/knowledge/parsers/settings",
            json={"image_parser": "local_ocr"},
        ).status_code == 403
        assert a.put(
            API + "/knowledge/parsers/settings",
            json={"retrieval_strategy": "hybrid"},
        ).status_code == 200
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


def test_personal_gateway_agy_cli_optin_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Full Personal Gateway + Worker E2E: default OFF 403, host opt-in ON desensitized, remote mutation 403."""
    import sys

    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    c = Personal(tmp_path / "personal_agy_optin")
    try:
        c.run(
            "-c",
            "from backend.tests.test_personal import desktop_seed; desktop_seed(composer='hub')",
            env=c.local(),
        )
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        seeded = _seed_extra_workspace_state(c.data, c.config)

        # Seed an enabled agy_cli row alongside the existing claude_cli row
        from backend.workspace.providers.local_cli import LOCAL_CLI_BY_PRESET

        agy_models = [m.model_dump(mode="json") for m in LOCAL_CLI_BY_PRESET["agy_cli"].default_models]
        conn = sqlite3.connect(c.data / "workspace.sqlite3")
        try:
            conn.execute(
                "INSERT INTO provider_configs "
                "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
                "VALUES (?, 'agy_cli', 'Antigravity CLI (agy)', 'local_cli', '', '', 1, ?, '{}', '2026-12-25T00:00:00Z', '2026-12-25T00:00:00Z')",
                ("prov-agy-e2e", json.dumps(agy_models, ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()

        c.start()
        c.login("alice")
        a = c.clients["alice"]

        # 1. Default OFF: agy_cli hidden, usage 403, remote toggle/enable/claude_cli usage ALL 403
        off_list = ok(a.get(API + "/providers"))
        assert off_list["allow_personal_agy_cli"] is False
        assert all(p["id"] != "prov-agy-e2e" for p in off_list["providers"])
        assert off_list["local_clis"] == []
        assert a.get(API + "/providers/local-cli/agy_cli/usage").status_code == 403
        assert a.get(API + "/providers/local-cli/claude_cli/usage").status_code == 403
        assert a.put(API + "/providers/local-cli/agy_cli/personal-sharing", json={"enabled": True}).status_code == 403
        assert a.post(API + "/providers/local-cli/agy_cli/enable").status_code == 403

        # 2. Host explicitly enables personal sharing (persisted file in host config dir -> takes effect immediately)
        (c.config / "personal-agy-cli.json").write_text(
            json.dumps({"allow_personal_agy_cli": True}), encoding="utf-8"
        )

        on_list = ok(a.get(API + "/providers"))
        assert on_list["allow_personal_agy_cli"] is True
        prov_by_id = {p["id"]: p for p in on_list["providers"]}
        assert "prov-agy-e2e" in prov_by_id
        assert seeded["cli_pid"] not in prov_by_id  # claude_cli still hidden
        assert len(prov_by_id["prov-agy-e2e"]["models"]) == 8
        assert len(on_list["local_clis"]) == 1
        assert on_list["local_clis"][0]["binary_path"] == ""
        raw_text = json.dumps(on_list, ensure_ascii=False)
        assert sys.executable not in raw_text
        assert str(tmp_path) not in raw_text

        # Slot binding & Forge models & usage endpoint all work through Gateway
        slots_res = ok(
            a.put(
                API + "/providers/slots",
                json={"slots": [{"slot": "chat", "provider_id": "prov-agy-e2e", "model_id": "gemini-4-neon"}]},
            )
        )
        assert next(s for s in slots_res["slots"] if s["slot"] == "chat")["provider_id"] == "prov-agy-e2e"

        forge_models = ok(a.get(API + "/forge/models"))
        assert any(m["provider_id"] == "prov-agy-e2e" for m in forge_models["models"])

        usage_res = ok(a.get(API + "/providers/local-cli/agy_cli/usage"))
        assert usage_res["preset_id"] == "agy_cli"
        assert usage_res["available"] is True
        assert sys.executable not in json.dumps(usage_res, ensure_ascii=False)

        # Remote mutations still 100% blocked at Gateway
        assert a.put(API + "/providers/local-cli/agy_cli/personal-sharing", json={"enabled": False}).status_code == 403
        assert a.post(API + "/providers/local-cli/agy_cli/enable").status_code == 403
        assert a.patch(API + "/providers/prov-agy-e2e", json={"name": "Nope"}).status_code == 403
        assert a.delete(API + "/providers/prov-agy-e2e").status_code == 403
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()
