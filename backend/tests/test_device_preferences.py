"""Regression tests for per-device appearance preferences (desktop / tablet / mobile),
cross-device global preference synchronization, v1.0.5 rollback safety, duplicate query
param rejection, and real Gateway + Guard Personal vs Strict cloud boundaries.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.cloud.routes import permitted
from backend.workspace import WorkspaceManager, register_workspace_errors
from backend.workspace.settings import router as settings_router


API = "/api/v1/settings/desktop-preferences"
HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}

# Exact v1.0.5 (89ca8f2) DesktopPreferences field whitelist (extra="forbid")
V105_DESKTOP_PREF_KEYS: frozenset[str] = frozenset({
    "composerModel",
    "forgeModel",
    "themeMode",
    "accentColor",
    "customAccentHex",
    "readingWidth",
    "readingPaper",
    "readingZhFont",
    "readingLatinFont",
    "uiZhFont",
    "uiLatinFont",
    "shortcuts",
    "readingSize",
    "readingSpacing",
    "instantGrade",
    "uiScale",
    "leftWidth",
    "rightWidth",
    "leftCollapsed",
    "rightCollapsed",
    "courseArt",
    "forgeNewTab",
})


def _build_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(settings_router, prefix="/api/v1")
    return app


def _base_prefs(**overrides) -> dict:
    base = dict(
        themeMode="light",
        accentColor="green",
        customAccentHex="#2643e6",
        readingWidth="standard",
        readingPaper="white",
        readingZhFont="wenyuan-serif",
        readingLatinFont="serif-classic",
        uiZhFont="wenyuan-sans",
        uiLatinFont="google-sans",
        shortcuts={},
        readingSize=17.5,
        readingSpacing=1.8,
        pdfFlowSize=19.0,
        instantGrade=True,
        uiScale=1.0,
        leftWidth=271,
        rightWidth=317,
        leftCollapsed=False,
        rightCollapsed=False,
        courseArt=True,
        forgeNewTab=True,
    )
    base.update(overrides)
    return base


def test_mobile_and_desktop_appearances_stay_isolated_while_global_fields_sync(tmp_path):
    manager = WorkspaceManager(
        config_root=tmp_path / "cfg",
        data_root=tmp_path / "db",
    )
    with TestClient(_build_app(manager), base_url=HEADERS["Origin"]) as client:
        init = client.get(API).json()
        assert init["revision"] == 0 and init["preferences"] is None
        scope = init["scope"]

        # 1. Desktop saves its initial appearance + shortcuts + global models/flags
        desktop_prefs = _base_prefs(
            themeMode="dark",
            accentColor="sea",
            readingSize=20.0,
            readingSpacing=1.9,
            pdfFlowSize=22.0,
            uiScale=1.15,
            readingZhFont="wenyuan-rounded",
            shortcuts={"chat": "Alt+P"},
            instantGrade=True,
            forgeNewTab=True,
            composerModel={
                "provider": "hub",
                "providerId": "p1",
                "model": "gpt-test",
                "reasoningEffort": "medium",
            },
            forgeModel={"key": "hub:p1:forge-1", "reasoning_effort": "high"},
        )
        r1 = client.put(
            API,
            headers=HEADERS,
            json={"scope": scope, "revision": 1, "preferences": desktop_prefs},
        )
        assert r1.status_code == 200
        assert r1.json()["revision"] == 1

        # 2. First mobile read lazily migrates: 390px comfortable typography + inherited theme/fonts
        mob_init = client.get(API, params={"device_profile": "mobile"})
        assert mob_init.status_code == 200
        mob_data = mob_init.json()
        assert mob_data["revision"] == 1
        assert mob_data["preferences"]["readingSize"] == 15.5
        assert mob_data["preferences"]["readingSpacing"] == 1.7
        assert mob_data["preferences"]["uiScale"] == 1.0
        assert mob_data["preferences"]["readingWidth"] == "standard"
        assert mob_data["preferences"]["pdfFlowSize"] == 17.0
        # Inherited theme/accent/fonts from desktop so dark-mode users aren't blinded
        assert mob_data["preferences"]["themeMode"] == "dark"
        assert mob_data["preferences"]["accentColor"] == "sea"
        assert mob_data["preferences"]["readingZhFont"] == "wenyuan-rounded"
        # Global fields synced
        assert mob_data["preferences"]["composerModel"]["model"] == "gpt-test"
        assert mob_data["preferences"]["forgeModel"]["key"] == "hub:p1:forge-1"

        # 3. Mobile changes appearance + global instantGrade and attempts to pass empty shortcuts
        mob_update = dict(
            mob_data["preferences"],
            themeMode="light",
            accentColor="wine",
            readingSize=14.0,
            readingSpacing=1.6,
            pdfFlowSize=15.5,
            uiScale=0.95,
            instantGrade=False,
            shortcuts={},
        )
        r2 = client.put(
            API,
            params={"device_profile": "mobile"},
            headers=HEADERS,
            json={"scope": scope, "revision": 2, "preferences": mob_update},
        )
        assert r2.status_code == 200
        assert r2.json()["revision"] == 2
        assert r2.json()["preferences"]["themeMode"] == "light"
        assert r2.json()["preferences"]["readingSize"] == 14.0
        assert r2.json()["preferences"]["pdfFlowSize"] == 15.5

        # 4. Desktop reads back: desktop appearance & shortcuts are UNTOUCHED; global instantGrade IS synced!
        desk_after_mob = client.get(API, params={"device_profile": "desktop"}).json()
        assert desk_after_mob["revision"] == 2
        assert desk_after_mob["preferences"]["themeMode"] == "dark"
        assert desk_after_mob["preferences"]["accentColor"] == "sea"
        assert desk_after_mob["preferences"]["readingSize"] == 20.0
        assert desk_after_mob["preferences"]["pdfFlowSize"] == 22.0
        assert desk_after_mob["preferences"]["uiScale"] == 1.15
        assert desk_after_mob["preferences"]["shortcuts"] == {"chat": "Alt+P"}
        assert desk_after_mob["preferences"]["instantGrade"] is False

        # 5. Desktop changes appearance + global forgeNewTab/forgeModel
        desk_update = dict(
            desk_after_mob["preferences"],
            themeMode="system",
            accentColor="iris",
            readingSize=21.5,
            pdfFlowSize=24.0,
            forgeNewTab=False,
            forgeModel={"key": "hub:p2:forge-2"},
        )
        r3 = client.put(
            API,
            params={"device_profile": "desktop"},
            headers=HEADERS,
            json={"scope": scope, "revision": 3, "preferences": desk_update},
        )
        assert r3.status_code == 200

        # 6. Mobile reads back: mobile appearance UNTOUCHED; global forgeNewTab/forgeModel SYNCED!
        mob_after_desk = client.get(API, params={"device_profile": "mobile"}).json()
        assert mob_after_desk["revision"] == 3
        assert mob_after_desk["preferences"]["themeMode"] == "light"
        assert mob_after_desk["preferences"]["accentColor"] == "wine"
        assert mob_after_desk["preferences"]["readingSize"] == 14.0
        assert mob_after_desk["preferences"]["pdfFlowSize"] == 15.5
        assert mob_after_desk["preferences"]["forgeNewTab"] is False
        assert mob_after_desk["preferences"]["forgeModel"]["key"] == "hub:p2:forge-2"

        # 7. Tablet first read gets tablet defaults (16.5 / 1.75 / 18.0) + inherited desktop style
        tab_init = client.get(API, params={"device_profile": "tablet"}).json()
        assert tab_init["preferences"]["readingSize"] == 16.5
        assert tab_init["preferences"]["readingSpacing"] == 1.75
        assert tab_init["preferences"]["pdfFlowSize"] == 18.0
        assert tab_init["preferences"]["themeMode"] == "system"
        assert tab_init["preferences"]["accentColor"] == "iris"
        assert tab_init["preferences"]["forgeNewTab"] is False


def test_desktop_preferences_v1_mirror_strips_pdf_flow_size_for_v105_rollback(tmp_path):
    """P1-1 regression: desktop_preferences_v1 mirror MUST NOT include pdfFlowSize so
    rolling back to v1.0.5 (extra='forbid') never throws HTTP 500, while Item 112 still
    reads pdfFlowSize cleanly from device_preferences_v1.
    """
    manager = WorkspaceManager(
        config_root=tmp_path / "rb_cfg",
        data_root=tmp_path / "rb_db",
    )
    with TestClient(_build_app(manager), base_url=HEADERS["Origin"]) as client:
        scope = client.get(API).json()["scope"]
        r1 = client.put(
            API,
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 1,
                "preferences": _base_prefs(themeMode="dark", pdfFlowSize=23.5),
            },
        )
        assert r1.status_code == 200
        assert r1.json()["preferences"]["pdfFlowSize"] == 23.5

        r2 = client.put(
            API,
            params={"device_profile": "mobile"},
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 2,
                "preferences": _base_prefs(themeMode="light", readingSize=15.0, pdfFlowSize=16.5),
            },
        )
        assert r2.status_code == 200

        # Inspect raw SQLite desktop_preferences_v1 row directly
        with manager.lease() as store, store.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT value_json FROM workspace_settings WHERE key=?",
                ("desktop_preferences_v1",),
            ).fetchone()
            assert row is not None
            stored = json.loads(row[0])
            raw_prefs = stored["preferences"]
            assert "pdfFlowSize" not in raw_prefs
            assert set(raw_prefs.keys()) <= V105_DESKTOP_PREF_KEYS
            assert raw_prefs["themeMode"] == "dark"

        # Current server still resolves pdfFlowSize from device_preferences_v1 without loss
        assert client.get(API, params={"device_profile": "desktop"}).json()["preferences"]["pdfFlowSize"] == 23.5
        assert client.get(API).json()["preferences"]["pdfFlowSize"] == 23.5
        assert client.get(API, params={"device_profile": "mobile"}).json()["preferences"]["pdfFlowSize"] == 16.5


def test_legacy_db_lazy_migration_and_backward_compatibility(tmp_path):
    manager = WorkspaceManager(
        config_root=tmp_path / "legacy_cfg",
        data_root=tmp_path / "legacy_db",
    )
    legacy_row = {
        "revision": 4,
        "preferences": {
            "themeMode": "dark",
            "accentColor": "purple",
            "customAccentHex": "#2643e6",
            "readingWidth": "wide",
            "readingPaper": "parchment",
            "shortcuts": {"search": "Ctrl+K"},
            "readingSize": 19.0,
            "readingSpacing": 1.9,
            "instantGrade": False,
            "uiScale": 1.1,
            "leftWidth": 280,
            "rightWidth": 330,
            "leftCollapsed": False,
            "rightCollapsed": True,
            "courseArt": False,
            "forgeNewTab": False,
        },
    }
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO workspace_settings(key, value_json, updated_at) VALUES(?, ?, '2026-01-01T00:00:00Z')",
            ("desktop_preferences_v1", json.dumps(legacy_row)),
        )

    with TestClient(_build_app(manager), base_url=HEADERS["Origin"]) as client:
        # Legacy client without ?device_profile still reads desktop bucket
        desk = client.get(API).json()
        assert desk["revision"] == 4
        assert desk["preferences"]["themeMode"] == "dark"
        assert desk["preferences"]["readingSize"] == 19.0
        assert desk["preferences"]["readingWidth"] == "wide"

        # Mobile lazily migrates with 390px layout while inheriting dark theme & parchment paper
        mob = client.get(API, params={"device_profile": "mobile"}).json()
        assert mob["revision"] == 4
        assert mob["preferences"]["themeMode"] == "dark"
        assert mob["preferences"]["readingPaper"] == "parchment"
        assert mob["preferences"]["readingSize"] == 15.5
        assert mob["preferences"]["readingSpacing"] == 1.7
        assert mob["preferences"]["pdfFlowSize"] == 17.0
        assert mob["preferences"]["instantGrade"] is False
        assert mob["preferences"]["forgeNewTab"] is False


def test_device_profile_whitelist_duplicates_and_pdf_flow_size_strict_validation(tmp_path):
    manager = WorkspaceManager(
        config_root=tmp_path / "val_cfg",
        data_root=tmp_path / "val_db",
    )
    with TestClient(_build_app(manager), base_url=HEADERS["Origin"]) as client:
        scope = client.get(API).json()["scope"]
        valid_payload = {"scope": scope, "revision": 1, "preferences": _base_prefs()}

        # device_profile whitelist: reject everything outside desktop/tablet/mobile
        for bad_profile in ("", "watch", "DESKTOP", "mobile ", "../desktop", "phone", "admin"):
            assert client.get(API, params={"device_profile": bad_profile}).status_code == 422
            assert (
                client.put(
                    API,
                    params={"device_profile": bad_profile},
                    headers=HEADERS,
                    json=valid_payload,
                ).status_code
                == 422
            )

        # P2-1 regression: duplicate device_profile query parameters MUST return 422
        for dup_query in (
            "device_profile=invalid&device_profile=mobile",
            "device_profile=mobile&device_profile=desktop",
            "device_profile=mobile&device_profile=mobile",
        ):
            assert client.get(f"{API}?{dup_query}").status_code == 422
            assert (
                client.put(
                    f"{API}?{dup_query}",
                    headers=HEADERS,
                    json=valid_payload,
                ).status_code
                == 422
            )

        # pdfFlowSize strict bounds, step, type, and NaN/Infinity rejection
        for bad_flow in (9.9, 36.1, 17.15, "17", True, -1.0):
            bad_payload = {
                "scope": scope,
                "revision": 1,
                "preferences": _base_prefs(pdfFlowSize=bad_flow),
            }
            assert (
                client.put(
                    API,
                    params={"device_profile": "mobile"},
                    headers=HEADERS,
                    json=bad_payload,
                ).status_code
                == 422
            )

        for raw_bad in (
            json.dumps({"scope": scope, "revision": 1, "preferences": _base_prefs(pdfFlowSize=17.0)}).replace("17.0", "NaN"),
            json.dumps({"scope": scope, "revision": 1, "preferences": _base_prefs(pdfFlowSize=17.0)}).replace("17.0", "Infinity"),
        ):
            assert (
                client.put(
                    API,
                    params={"device_profile": "mobile"},
                    headers={**HEADERS, "Content-Type": "application/json"},
                    content=raw_bad,
                ).status_code
                == 422
            )

        # Valid boundary values 10.0 and 36.0 succeed
        r_min = client.put(
            API,
            params={"device_profile": "mobile"},
            headers=HEADERS,
            json={"scope": scope, "revision": 1, "preferences": _base_prefs(pdfFlowSize=10.0)},
        )
        assert r_min.status_code == 200
        assert r_min.json()["preferences"]["pdfFlowSize"] == 10.0

        r_max = client.put(
            API,
            params={"device_profile": "mobile"},
            headers=HEADERS,
            json={"scope": scope, "revision": 2, "preferences": _base_prefs(pdfFlowSize=36.0)},
        )
        assert r_max.status_code == 200
        assert r_max.json()["preferences"]["pdfFlowSize"] == 36.0


def test_cloud_permission_matrix_personal_vs_strict():
    assert permitted("GET", API, personal=True) is True
    assert permitted("PUT", API, personal=True) is True
    assert permitted("DELETE", API, personal=True) is False
    assert permitted("POST", API, personal=True) is False

    assert permitted("GET", API, personal=False) is False
    assert permitted("PUT", API, personal=False) is False


@pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)
def test_real_gateway_and_guard_personal_vs_strict_device_profile_e2e(tmp_path: Path):
    """P0-1 end-to-end regression through real Gateway + Guard:
    - Personal cloud: unauthenticated returns 401; ?profile=... STILL blocked with 403;
      authenticated GET/PUT ?device_profile=mobile|tablet|desktop returns 200 with full
      cross-device isolation and global field sync.
    - Strict cloud: authenticated GET/PUT ?device_profile=mobile|desktop returns 403.
    """
    from backend.tests.test_cloud import Cluster, ok
    from backend.tests.test_personal import Personal

    # 1. Personal Cloud real Gateway + Guard
    p = Personal(tmp_path / "personal_dp")
    try:
        p.run(
            "-c",
            "from backend.tests.test_personal import desktop_seed; desktop_seed(composer='hub')",
            env=p.local(),
        )
        p.admin("init")
        p.admin("create", "alice", p.pw["alice"])
        p.start()
        a = p.clients["alice"]

        # Unauthenticated requests rejected (401 for device_profile, 403 for blacklisted profile)
        assert a.get(API + "?device_profile=mobile").status_code == 401
        assert a.get(API + "?profile=mobile").status_code == 403

        p.login("alice")

        # Gateway blacklist on ?profile=... MUST remain strictly enforced (403)!
        assert a.get(API + "?profile=mobile").status_code == 403
        assert a.put(API + "?profile=mobile", json={}).status_code == 403

        # Authenticated GET/PUT with ?device_profile=desktop|mobile|tablet all succeed (200)
        init_desk = ok(a.get(API + "?device_profile=desktop"))
        scope = init_desk["scope"]
        base_rev = init_desk["revision"]

        # Desktop saves dark + 20.0 + shortcuts
        r_desk = a.put(
            API + "?device_profile=desktop",
            json={
                "scope": scope,
                "revision": base_rev + 1,
                "preferences": _base_prefs(
                    themeMode="dark",
                    accentColor="sea",
                    readingSize=20.0,
                    pdfFlowSize=22.0,
                    shortcuts={"chat": "Alt+P"},
                    instantGrade=True,
                ),
            },
        )
        assert r_desk.status_code == 200, r_desk.text

        # Mobile reads lazy-migrated defaults, then writes light + 14.5 + instantGrade=False
        mob_get = ok(a.get(API + "?device_profile=mobile"))
        assert mob_get["preferences"]["readingSize"] == 15.5
        assert mob_get["preferences"]["pdfFlowSize"] == 17.0
        assert mob_get["preferences"]["themeMode"] == "dark"

        r_mob = a.put(
            API + "?device_profile=mobile",
            json={
                "scope": scope,
                "revision": base_rev + 2,
                "preferences": dict(
                    mob_get["preferences"],
                    themeMode="light",
                    accentColor="wine",
                    readingSize=14.5,
                    pdfFlowSize=16.0,
                    instantGrade=False,
                    shortcuts={},
                ),
            },
        )
        assert r_mob.status_code == 200, r_mob.text

        # Tablet reads cleanly (200) with tablet defaults
        tab_get = ok(a.get(API + "?device_profile=tablet"))
        assert tab_get["preferences"]["readingSize"] == 16.5
        assert tab_get["preferences"]["pdfFlowSize"] == 18.0
        assert tab_get["preferences"]["instantGrade"] is False

        # Desktop re-read confirms zero cross-device pollution + synced instantGrade
        desk_after = ok(a.get(API + "?device_profile=desktop"))
        assert desk_after["preferences"]["themeMode"] == "dark"
        assert desk_after["preferences"]["accentColor"] == "sea"
        assert desk_after["preferences"]["readingSize"] == 20.0
        assert desk_after["preferences"]["pdfFlowSize"] == 22.0
        assert desk_after["preferences"]["shortcuts"] == {"chat": "Alt+P"}
        assert desk_after["preferences"]["instantGrade"] is False

        # Duplicate / invalid device_profile still rejected with 422 through gateway
        assert a.get(API + "?device_profile=invalid&device_profile=mobile").status_code == 422
        assert a.get(API + "?device_profile=watch").status_code == 422
    finally:
        p.stop()
        for client in p.clients.values():
            client.close()

    # 2. Strict Cloud real Gateway + Guard MUST deny all desktop-preferences calls (403)
    s = Cluster(tmp_path / "strict_dp")
    try:
        s.admin("init")
        s.admin("create", "alice", s.pw["alice"])
        s.admin("create", "bob", s.pw["bob"])
        s.start()
        s.login("alice")
        sa = s.clients["alice"]
        assert sa.get(API).status_code == 403
        assert sa.get(API + "?device_profile=mobile").status_code == 403
        assert sa.put(API + "?device_profile=mobile", json={}).status_code == 403
        assert sa.get(API + "?device_profile=desktop").status_code == 403
    finally:
        s.stop()
        for client in s.clients.values():
            client.close()


def test_reading_weight_validation_isolation_legacy_compat_and_v105_rollback(tmp_path):
    cfg = tmp_path / "cfg"
    data = tmp_path / "db"
    manager = WorkspaceManager(config_root=cfg, data_root=data)

    with TestClient(_build_app(manager), base_url=HEADERS["Origin"]) as client:
        init = client.get(API).json()
        scope = init["scope"]

        # 1. Initial save without readingWeight omits readingWeight cleanly
        r1 = client.put(
            API,
            headers=HEADERS,
            json={"scope": scope, "revision": 1, "preferences": _base_prefs()},
        )
        assert r1.status_code == 200
        assert "readingWeight" not in r1.json()["preferences"]

        # 2. Invalid readingWeight values are strictly rejected with 422
        for bad_weight in (300, 420, 600, 700, "500", True, 450.5):
            bad_res = client.put(
                API,
                headers=HEADERS,
                json={
                    "scope": scope,
                    "revision": 2,
                    "preferences": _base_prefs(readingWeight=bad_weight),
                },
            )
            assert bad_res.status_code == 422, f"Expected 422 for {bad_weight!r}"

        # 3. Desktop saves readingWeight=500, Mobile saves readingWeight=450 (isolated!)
        r2 = client.put(
            API,
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 2,
                "preferences": _base_prefs(readingWeight=500),
            },
        )
        assert r2.status_code == 200
        assert r2.json()["preferences"]["readingWeight"] == 500

        r3 = client.put(
            API + "?device_profile=mobile",
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 3,
                "preferences": _base_prefs(
                    readingSize=15.5, readingSpacing=1.7, pdfFlowSize=17.0, readingWeight=450
                ),
            },
        )
        assert r3.status_code == 200
        assert r3.json()["preferences"]["readingWeight"] == 450

        # Desktop remains 500, Mobile remains 450
        assert client.get(API).json()["preferences"]["readingWeight"] == 500
        assert (
            client.get(API, params={"device_profile": "mobile"}).json()["preferences"][
                "readingWeight"
            ]
            == 450
        )

        # 4. Old client PUT omitting readingWeight MUST NOT erase stored readingWeight
        legacy_payload = _base_prefs(themeMode="dark")
        legacy_payload.pop("readingWeight", None)
        r4 = client.put(
            API,
            headers=HEADERS,
            json={"scope": scope, "revision": 4, "preferences": legacy_payload},
        )
        assert r4.status_code == 200
        assert r4.json()["preferences"]["readingWeight"] == 500
        assert r4.json()["preferences"]["themeMode"] == "dark"

        # 5. Explicit reset (readingWeight: None) clears desktop readingWeight without touching mobile
        r5 = client.put(
            API,
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 5,
                "preferences": _base_prefs(themeMode="dark", readingWeight=None),
            },
        )
        assert r5.status_code == 200
        assert "readingWeight" not in r5.json()["preferences"]
        assert (
            client.get(API, params={"device_profile": "mobile"}).json()["preferences"][
                "readingWeight"
            ]
            == 450
        )

        # 6. Save desktop=500 again and verify v1.0.5 rollback safety on desktop_preferences_v1
        r6 = client.put(
            API,
            headers=HEADERS,
            json={
                "scope": scope,
                "revision": 6,
                "preferences": _base_prefs(themeMode="dark", readingWeight=500),
            },
        )
        assert r6.status_code == 200

    # Check raw SQLite table: desktop_preferences_v1 strictly conforms to v1.0.5 keys
    with manager.lease() as store:
        db_path = store.db_path
    manager.close()

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT value_json FROM workspace_settings WHERE key='desktop_preferences_v1'"
        ).fetchone()
        assert row is not None
        mirror_prefs = json.loads(row[0])["preferences"]
        assert set(mirror_prefs.keys()) <= V105_DESKTOP_PREF_KEYS
        assert "readingWeight" not in mirror_prefs

    # 7. Restart WorkspaceManager and confirm persistence across restart
    restarted = WorkspaceManager(config_root=cfg, data_root=data)
    try:
        with TestClient(_build_app(restarted), base_url=HEADERS["Origin"]) as client2:
            assert client2.get(API).json()["preferences"]["readingWeight"] == 500
            assert (
                client2.get(API, params={"device_profile": "mobile"}).json()["preferences"][
                    "readingWeight"
                ]
                == 450
            )
    finally:
        restarted.close()
