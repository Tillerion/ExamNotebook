"""Desktop pipe and remote boundaries against real gateways and synthetic workers."""
import json
import os
import uuid
import secrets
import subprocess
import sys

import httpx
import pytest

from backend.tests.test_cloud import API, NB, PRO, MODEL, cluster, ok
from backend.tests.test_personal import Personal
from desktop.personal_host import cli


def test_discovery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tailscale.exe").touch()
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "EXAM_TAILSCALE_BIN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", f".{os.pathsep}{tmp_path}")
    with pytest.raises(FileNotFoundError):
        cli()
    folder = tmp_path / "bin"
    folder.mkdir()
    exe = folder / "tailscale.exe"
    exe.touch()
    monkeypatch.setenv("PATH", str(folder))
    assert cli() == str(exe)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("EXAM_TAILSCALE_BIN", str(exe))
    assert cli() == str(exe)


def _start_owner(c):
    c.run("-c", "from backend.tests.test_personal import desktop_seed; desktop_seed(user='owner')", env=c.local())
    c.admin("init")
    c.admin("create", "owner", c.pw["owner"])
    c.start()


def test_desktop_reset(tmp_path):
    c = Personal(tmp_path, user="owner")

    def reset(value, success=False, profile="personal"):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", "from desktop.personal_host import reset_password; exit(reset_password())"],
            env=dict(c.env(), EXAM_CLOUD_PROFILE=profile), timeout=15,
            input=json.dumps(value).encode() if value else b"", capture_output=True)
        assert (proc.returncode == 0) == success
        assert not proc.stdout and not proc.stderr

    try:
        reset(secrets.token_urlsafe())
        assert not (c.root / "auth/auth.sqlite3").exists()
        _start_owner(c)
        a = c.clients["owner"]
        assert 'name="exam-profile" content="personal"' in a.get("/").text
        first = c.login("owner")
        second = c.login("owner")
        new = secrets.token_urlsafe()
        reset(None)
        reset("short")
        reset(new, profile="strict")
        assert a.get(NB).status_code == 200
        assert a.post("/auth/reset-password", headers={"Origin": "https://outside.invalid"}).status_code == 403
        nb = NB + "/" + ok(a.get(NB))[0]["id"]
        chat = nb + "/conversations/" + ok(a.post(nb + "/conversations", json={"title": "stream"}))["id"]
        provider = ok(a.get(PRO))["providers"][0]
        body = dict(question="quiet-stream-fixture", provider="hub", mode="free", model=MODEL,
                    provider_id=provider["id"], response_format="v4",
                    recipients=dict(primary=provider["recipient_revision"], backup=None, vision=None),
                    selected_source_ids=[], run_id=str(uuid.uuid4()))
        with a.stream("POST", chat + "/turns", json=body) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            assert any("first-piece" in line for line in lines)
            reset(new, True)
            with pytest.raises(httpx.RemoteProtocolError):
                for line in lines:
                    assert not line or line.startswith(":")
        for token in (first, second):
            assert a.get(NB, headers={"authorization": "Bearer " + token["access_token"]}).status_code == 401
            assert a.post("/auth/refresh", json={"refresh_token": token["refresh_token"]}).status_code == 401
        assert a.post("/auth/login", json={"username": "owner", "password": c.pw["owner"]}).status_code == 401
        c.pw["owner"] = new
        c.login("owner")
        assert ok(a.get(NB))[0]["title"] == "Biology"
    finally:
        c.stop()
        c.clients["owner"].close()


def _check_remote_reset(c, user, profile):
    client = c.clients[user]
    browser = {
        "origin": c.urls["gateway"],
        "sec-fetch-site": "same-origin",
        "x-exam-session": "browser",
    }
    new = {"new_password": secrets.token_urlsafe()}
    wrong = dict(new, current_password=secrets.token_urlsafe())
    # Use a valid same-origin browser envelope as well as the native client path.
    # The normal password change requires the old password in both protocols.
    probes = [
        ("GET", "/auth/me", {}, None, (401, 200)),
        ("GET", API + "/settings/storage", {}, None, (401, 403)),
        ("POST", "/auth/reset-password", {}, new, (401, 403)),
        ("POST", API + "/auth/reset-password", browser, new, (403, 403)),
        ("POST", API + "/desktop/reset-password", {}, new, (401, 403)),
        ("POST", "/auth/password", {}, new, (401, 400)),
        ("POST", API + "/auth/password", browser, wrong, (401, 403)),
    ]

    def statuses():
        return [
            client.request(method, path, headers=headers, json=body).status_code
            for method, path, headers, body, _ in probes
        ]

    anonymous = statuses()
    c.login(user)
    web = client.post(
        API + "/auth/login", headers=browser,
        json={"username": user, "password": c.pw[user]},
    )
    # The loopback fixture uses HTTP. Supply the matching synthetic web session
    # explicitly only on browser probes, leaving the native bearer separate.
    browser["authorization"] = "Bearer " + ok(web)["access_token"]
    cookie = "__Secure-exam_refresh"
    browser["cookie"] = cookie + "=" + web.cookies[cookie]
    signed = statuses()
    for (method, path, _, _, expected), before, after in zip(probes, anonymous, signed):
        print(profile, method, path, "anonymous", before, "signed", after)
        assert (before, after) == expected, (profile, method, path)

    # A rejected reset must leave both the session and the original password usable.
    me = ok(client.get("/auth/me"))
    assert (me["profile"], me["name"]) == (profile, user)
    c.login(user)


def test_personal_remote_reset(tmp_path):
    c = Personal(tmp_path, user="owner")
    try:
        _start_owner(c)
        _check_remote_reset(c, "owner", "personal")
    finally:
        c.stop()
        c.clients["owner"].close()


def test_strict_remote_reset(cluster):
    _check_remote_reset(cluster, "alice", "strict")
