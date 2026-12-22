"""Personal-mode one-time Android Keystore identity binding security tests."""

import secrets
import sqlite3
import time

import httpx
import pytest

from backend.cloud.auth import ANDROID_BIND_TTL, ANDROID_BIND_TTL_MAX, ANDROID_BIND_TTL_MIN, digest
from backend.tests.test_cloud import cluster, ok
from backend.tests.test_personal import personal


def _challenge() -> str:
    return secrets.token_urlsafe(32)


def _browser_headers(origin: str) -> dict[str, str]:
    return {
        "Origin": origin,
        "Sec-Fetch-Site": "same-origin",
        "X-Exam-Session": "browser",
    }


COOKIE = "__Secure-exam_refresh"


def _browser_login(personal_fixture):
    origin = personal_fixture.urls["gateway"]
    client = httpx.Client(base_url=origin, timeout=15, trust_env=False)
    res = client.post(
        "/api/v1/auth/login",
        headers=_browser_headers(origin),
        json={"username": "owner", "password": personal_fixture.pw["alice"]},
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    cookie = res.cookies[COOKIE]
    headers = _browser_headers(origin) | {
        "Authorization": f"Bearer {token}",
        "Cookie": f"{COOKIE}={cookie}",
    }
    return client, token, headers


def test_android_bind_happy_path_replay_and_token_isolation(personal):
    personal.start()
    origin = personal.urls["gateway"]
    browser, token, browser_auth = _browser_login(personal)
    native = httpx.Client(base_url=origin, timeout=15, trust_env=False)
    try:
        me = ok(browser.get("/auth/me", headers={"Authorization": f"Bearer {token}"}))
        assert me["account_id"] == "alice"
        assert len(me["workspace_id"]) == 64
        assert len(me["account_generation"]) == 32

        challenge = _challenge()
        # Missing refresh cookie on browser path fails closed with 401.
        no_cookie = browser.post(
            "/api/v1/auth/android-bind",
            headers=_browser_headers(origin) | {"Authorization": f"Bearer {token}"},
            json={"challenge": challenge},
        )
        assert no_cookie.status_code == 401

        issued = browser.post(
            "/api/v1/auth/android-bind",
            headers=browser_auth,
            json={"challenge": challenge},
        )
        assert issued.status_code == 200, issued.text
        assert "no-store" in issued.headers["cache-control"]
        body = issued.json()
        assert set(body.keys()) == {"code", "expires_in"}
        assert ANDROID_BIND_TTL_MIN <= body["expires_in"] <= ANDROID_BIND_TTL_MAX
        assert body["expires_in"] == ANDROID_BIND_TTL
        code = body["code"]
        assert code != token

        # Browser cannot call verify (Origin / Sec-Fetch-Site / Cookie / Authorization all rejected).
        for bad_headers in (
            _browser_headers(origin),
            {"Authorization": f"Bearer {token}"},
            {"Origin": origin},
            {"Sec-Fetch-Site": "same-origin"},
            {"Sec-Fetch-Site": "cross-site"},
            {"X-Exam-Session": "browser"},
            {"Cookie": "__Secure-exam_refresh=fake"},
            {"Cookie": "foo=bar"},
        ):
            r = native.post(
                "/auth/android-bind/verify",
                headers=bad_headers,
                json={"code": code, "challenge": challenge},
            )
            assert r.status_code == 403, (bad_headers, r.status_code, r.text)

        # Browser-prefixed verify path is strictly forbidden.
        r = browser.post(
            "/api/v1/auth/android-bind/verify",
            headers=_browser_headers(origin),
            json={"code": code, "challenge": challenge},
        )
        assert r.status_code == 403

        # Native direct verification succeeds once with no cookie and no Bearer token.
        verified = native.post(
            "/auth/android-bind/verify",
            json={"code": code, "challenge": challenge},
        )
        assert verified.status_code == 200, verified.text
        assert "no-store" in verified.headers["cache-control"]
        assert "set-cookie" not in verified.headers
        identity = verified.json()
        assert identity == {
            "origin": origin,
            "account_id": "alice",
            "account_generation": me["account_generation"],
            "workspace_id": me["workspace_id"],
        }
        assert "access_token" not in identity and "refresh_token" not in identity

        # Replay of the exact same code fails closed.
        replay = native.post(
            "/auth/android-bind/verify",
            json={"code": code, "challenge": challenge},
        )
        assert replay.status_code == 401
    finally:
        browser.close()
        native.close()


def test_android_bind_wrong_challenge_expiry_and_origin(personal):
    personal.start()
    origin = personal.urls["gateway"]
    client = personal.clients["alice"]
    personal.login("alice")
    native = httpx.Client(base_url=origin, timeout=15, trust_env=False)
    try:
        # Bad challenge format rejected at issue.
        assert client.post("/auth/android-bind", json={"challenge": "short"}).status_code == 400
        assert client.post("/auth/android-bind", json={"challenge": "bad space!" * 5}).status_code == 400
        assert client.post("/auth/android-bind", json={"challenge": _challenge(), "extra": "1"}).status_code == 400

        # Wrong challenge fails closed AND burns the one-time code.
        ch1 = _challenge()
        code1 = ok(client.post("/auth/android-bind", json={"challenge": ch1}))["code"]
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code1, "challenge": _challenge()},
        ).status_code == 401
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code1, "challenge": ch1},
        ).status_code == 401

        # Expired code fails closed.
        ch2 = _challenge()
        code2 = ok(client.post("/auth/android-bind", json={"challenge": ch2}))["code"]
        auth_db = personal.root / "auth" / "auth.sqlite3"
        with sqlite3.connect(auth_db) as conn:
            conn.execute(
                "UPDATE android_bind_codes SET expires=? WHERE code_digest=?",
                (int(time.time()) - 1, digest(code2)),
            )
            conn.commit()
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code2, "challenge": ch2},
        ).status_code == 401

        # Mismatched origin record fails closed.
        ch3 = _challenge()
        code3 = ok(client.post("/auth/android-bind", json={"challenge": ch3}))["code"]
        with sqlite3.connect(auth_db) as conn:
            conn.execute(
                "UPDATE android_bind_codes SET origin=? WHERE code_digest=?",
                ("https://evil.example", digest(code3)),
            )
            conn.commit()
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code3, "challenge": ch3},
        ).status_code == 401

        # Mismatched workspace record fails closed (live worker check).
        ch4 = _challenge()
        code4 = ok(client.post("/auth/android-bind", json={"challenge": ch4}))["code"]
        with sqlite3.connect(auth_db) as conn:
            conn.execute(
                "UPDATE android_bind_codes SET workspace_id=? WHERE code_digest=?",
                ("0" * 64, digest(code4)),
            )
            conn.commit()
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code4, "challenge": ch4},
        ).status_code == 403

        # Wrong Host header rejected by gateway.
        ch5 = _challenge()
        code5 = ok(client.post("/auth/android-bind", json={"challenge": ch5}))["code"]
        assert native.post(
            "/auth/android-bind/verify",
            headers={"Host": "other.example:8443"},
            json={"code": code5, "challenge": ch5},
        ).status_code == 403
        # Valid host still consumes cleanly.
        assert native.post(
            "/auth/android-bind/verify",
            json={"code": code5, "challenge": ch5},
        ).status_code == 200
    finally:
        native.close()


def test_android_bind_logout_and_generation_rotation(personal):
    personal.start()
    origin = personal.urls["gateway"]
    native = httpx.Client(base_url=origin, timeout=15, trust_env=False)
    try:
        # Logout revokes pending unconsumed codes via session cascade.
        browser, token, browser_auth = _browser_login(personal)
        try:
            ch = _challenge()
            code = ok(
                browser.post(
                    "/api/v1/auth/android-bind",
                    headers=browser_auth,
                    json={"challenge": ch},
                )
            )["code"]
            out = browser.post(
                "/api/v1/auth/logout",
                headers=browser_auth,
            )
            assert out.status_code == 204
            assert native.post(
                "/auth/android-bind/verify",
                json={"code": code, "challenge": ch},
            ).status_code == 401
        finally:
            browser.close()

        # Password change rotates account_generation and invalidates pending codes.
        browser2, token2, browser_auth2 = _browser_login(personal)
        try:
            gen_before = ok(
                browser2.get("/auth/me", headers={"Authorization": f"Bearer {token2}"})
            )["account_generation"]
            ch2 = _challenge()
            code2 = ok(
                browser2.post(
                    "/api/v1/auth/android-bind",
                    headers=browser_auth2,
                    json={"challenge": ch2},
                )
            )["code"]
            new_pw = "NewPersonalPassword-2026-99!"
            changed = browser2.post(
                "/api/v1/auth/password",
                headers=browser_auth2,
                json={"current_password": personal.pw["alice"], "new_password": new_pw},
            )
            assert changed.status_code == 204
            assert native.post(
                "/auth/android-bind/verify",
                json={"code": code2, "challenge": ch2},
            ).status_code == 401
            personal.pw["alice"] = new_pw
        finally:
            browser2.close()

        # Re-login produces a new account_generation.
        browser3, token3, browser_auth3 = _browser_login(personal)
        try:
            me_after = ok(
                browser3.get("/auth/me", headers={"Authorization": f"Bearer {token3}"})
            )
            assert me_after["account_generation"] != gen_before
            ch3 = _challenge()
            code3 = ok(
                browser3.post(
                    "/api/v1/auth/android-bind",
                    headers=browser_auth3,
                    json={"challenge": ch3},
                )
            )["code"]
            verified = ok(
                native.post(
                    "/auth/android-bind/verify",
                    json={"code": code3, "challenge": ch3},
                )
            )
            assert verified["account_generation"] == me_after["account_generation"]
            assert verified["account_generation"] != gen_before
        finally:
            browser3.close()
    finally:
        native.close()


def test_android_bind_strict_mode_forbidden(cluster):
    origin = cluster.urls["gateway"]
    for user in ("alice", "bob"):
        cluster.login(user)
        client = cluster.clients[user]
        me = ok(client.get("/auth/me"))
        assert "account_generation" not in me
        assert "workspace_id" not in me
        issue = client.post("/auth/android-bind", json={"challenge": _challenge()})
        assert issue.status_code == 403
    native = httpx.Client(base_url=origin, timeout=15, trust_env=False)
    try:
        verify = native.post(
            "/auth/android-bind/verify",
            json={"code": secrets.token_urlsafe(32), "challenge": _challenge()},
        )
        assert verify.status_code == 403
    finally:
        native.close()


def test_ensure_android_bind_tables_preserves_transaction_atomicity(personal, monkeypatch):
    import backend.cloud.auth as auth_mod

    personal.start()
    monkeypatch.setattr(auth_mod, "DB", personal.root / "auth" / "auth.sqlite3")
    monkeypatch.setattr(auth_mod, "PERSONAL", True)

    with auth_mod.db() as conn:
        original_pw = conn.execute(
            "SELECT password FROM accounts WHERE name='alice'"
        ).fetchone()[0]

    with pytest.raises(RuntimeError, match="abort-after-ensure"):
        with auth_mod.db(True) as conn:
            assert conn.in_transaction is True
            auth_mod._ensure_android_bind_tables(conn)
            assert conn.in_transaction is True
            conn.execute(
                "UPDATE accounts SET password='corrupted_pw' WHERE name='alice'"
            )
            raise RuntimeError("abort-after-ensure")

    with auth_mod.db() as conn:
        after_pw = conn.execute(
            "SELECT password FROM accounts WHERE name='alice'"
        ).fetchone()[0]
    assert after_pw == original_pw
