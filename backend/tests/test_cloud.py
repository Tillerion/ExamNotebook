"""Offline black-box HTTP acceptance. No access to a user's existing workspace."""

import base64
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx
import psutil
import pytest

USERS = ("alice", "bob")
API = "/api/v1"
NB = API + "/notebooks"
PRO = API + "/providers"
SEARCH = PRO + "/web-search"
MODEL = "fixture-flash"
ALTERNATE_BASE = "https://alternate.example/v1"
pytestmark = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)


def unused_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if fn():
                return
        except (httpx.ConnectError, FileNotFoundError):
            pass
        time.sleep(0.1)
    raise AssertionError("timed out: " + repr(fn))


def ok(res):
    assert res.is_success, (res.status_code, res.text[:350])
    return res.json()


class Cluster:
    def __init__(self, root):
        self.root = root
        self.pw = {u: secrets.token_urlsafe() for u in USERS}
        self.nid = str(uuid.uuid4())
        self.nb = f"{NB}/{self.nid}"
        ports = set()
        while len(ports) < 3:
            ports.add(unused_port())
        self.ports = {u: ports.pop() for u in ("gateway", *USERS)}
        self.urls = {u: "http://127.0.0.1:" + str(p) for u, p in self.ports.items()}
        self.clients = {
            u: httpx.Client(base_url=self.urls["gateway"], timeout=15, trust_env=False)
            for u in USERS
        }
        self.processes = {}
        self.client_origin = "http://127.0.0.1:" + str(unused_port())

    def env(self):
        clean = {
            k: v
            for k, v in os.environ.items()
            if k
            in (
                "PATH",
                "SYSTEMROOT",
                "SYSTEMDRIVE",
                "WINDIR",
                "COMSPEC",
                "TEMP",
                "TMP",
                "PATHEXT",
                "LANG",
            )
        }
        return dict(
            clean,
            EXAMNOTEBOOK_CLOUD="1",
            EXAM_CLOUD_ROOT=str(self.root),
            EXAM_ORIGIN=self.urls["gateway"],
            EXAM_CLIENT_ORIGINS=self.client_origin,
            EXAM_BACKENDS=json.dumps({u: self.urls[u] for u in self.clients}),
            EXAM_MODEL_BASES=f"https://models.example/v1,{ALTERNATE_BASE}",
            EXAM_MODEL_RULES=json.dumps(
                {
                    "https://models.example/v1": {
                        MODEL: "optional",
                        "sonar": "native",
                        "embed": "none",
                        "hidden-web": "native",
                    }
                }
            ),
            EXAM_SEARCH_ENDPOINTS="https://search.example/query",
            FIXTURE_ID=self.nid,
            USERPROFILE=str(self.root / "profile"),
            HOME=str(self.root / "profile"),
            LOCALAPPDATA=str(self.root / "local"),
            PYTHONUTF8="1",
        )

    def admin(self, action, user=None, password=None, **kw):
        # Exercise same transaction implementation without feeding credentials through argv.
        source = "from backend.cloud.auth import init,manage;import sys,json; a,u,p,k=json.load(sys.stdin);init() if a=='init' else manage(a,u,p,**k)"
        subprocess.run(
            [sys.executable, "-c", source],
            input=json.dumps([action, user, password, kw]),
            text=True,
            env=self.env(),
            check=True,
            timeout=15,
        )

    def start(self):
        start = time.monotonic()
        for name, port in self.ports.items():
            role = "gateway" if name == "gateway" else "worker"
            mod = (
                "backend.cloud" if role == "gateway" else "backend.tests.cloud_fixture"
            )
            self.processes[name] = subprocess.Popen(
                [sys.executable, "-m", mod, role, "--port", str(port)],
                env=dict(self.env(), EXAM_ACCOUNT=name),
                stdin=subprocess.DEVNULL,
            )
        for name, url in self.urls.items():

            def ready(name=name, url=url):
                assert self.processes[name].poll() is None, name + " stopped"
                path = "/auth/health" if name == "gateway" else API + "/health"
                return httpx.get(url + path, trust_env=False).status_code == (
                    200 if name == "gateway" else 403
                )

            wait_for(ready, 45)
        print("startup", round(time.monotonic() - start, 2), "s")
        self.measure()

    def measure(self):
        for name, p in self.processes.items():
            tree = psutil.Process(p.pid)
            group = [tree, *tree.children(recursive=True)]
            print(
                name,
                "RSS MiB",
                round(sum(x.memory_info().rss for x in group) / 2**20, 1),
                "CPU s",
                round(sum(sum(x.cpu_times()[:2]) for x in group), 2),
            )
        for u in USERS:
            print(
                u,
                "bytes",
                sum(
                    x.stat().st_size
                    for x in (self.root / "users" / u).rglob("*")
                    if x.is_file()
                ),
            )

    def stop(self):
        for p in self.processes.values():
            if p.poll() is None:
                for x in psutil.Process(p.pid).children(recursive=True):
                    x.terminate()
                p.terminate()
            p.wait(timeout=10)
        self.processes.clear()

    def login(self, u):
        client = self.clients[u]
        data = ok(
            client.post("/auth/login", json={"username": u, "password": self.pw[u]})
        )
        client.headers["authorization"] = "Bearer " + data["access_token"]
        return data

    def events(self, u):
        f = self.root / (u + ".events")
        return f.read_text().splitlines() if f.exists() else []

    def db(self, u):
        return self.root / "users" / u / "workspace" / "workspace.sqlite3"


@pytest.fixture
def cluster(tmp_path):
    c = Cluster(tmp_path / "isolated")
    try:
        c.admin("init")
        for u in USERS:
            c.admin("create", u, c.pw[u])
        c.start()
        yield c
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


def test_provider_change_requires_key(cluster):
    from backend.workspace.providers.crypto import decrypt_secret

    c = cluster
    c.login("alice")
    client = c.clients["alice"]
    original = "https://models.example/v1"
    old, new = secrets.token_hex(24), secrets.token_hex(24)
    result = client.post(
        PRO,
        json={
            "name": "fixture",
            "preset_id": "custom_openai",
            "base_url": original,
            "api_key": old,
        },
    )
    assert result.status_code == 201
    pid = result.json()["id"]
    path = f"{PRO}/{pid}"
    key = base64.urlsafe_b64decode(
        (c.root / "users/alice/config/master.key").read_bytes()
    )

    def stored():
        with closing(sqlite3.connect(c.db("alice"))) as db:
            return db.execute(
                "SELECT base_url, api_key_encrypted FROM provider_configs WHERE id=?",
                (pid,),
            ).fetchone()

    def check_patch(status, base, **fields):
        res = client.patch(path, json={"base_url": base, **fields})
        if old in res.text or new in res.text:
            pytest.fail("unexpected plaintext in provider response")
        assert res.status_code == status

    def check_key(encrypted, expected):
        if not secrets.compare_digest(decrypt_secret(encrypted, key=key), expected):
            pytest.fail("unexpected stored provider credential")

    before = stored()
    assert before[0] == original
    check_key(before[1], old)
    for fields in ({"api_key": " \t\u3000 "}, {"api_key": ""}, {}):
        check_patch(403, ALTERNATE_BASE, **fields)
        assert stored() == before
    check_patch(200, original, api_key="  ")
    assert stored() == before
    check_patch(200, ALTERNATE_BASE, api_key=f" {new} ")
    address, encrypted = stored()
    assert address == ALTERNATE_BASE
    check_key(encrypted, new)
    check_patch(200, original, clear_api_key=True)
    assert stored() == (original, "")


def test_cloud_header(cluster):
    cluster.login("alice")
    client = cluster.clients["alice"]
    assert client.get("/api/v1/system/check-update").status_code == 403
    for header in ("X-Cloud", "X-Cloud-Account", "x-CLOUD-Internal"):
        assert client.get(NB, headers={header: "fake"}).status_code == 403


def test_token_query(cluster):
    cluster.login("alice")
    client = cluster.clients["alice"]
    for param in ("refresh_token", "token", "ToKeN", "access_token"):
        assert client.get(NB, params={param: "fake"}).status_code == 403


def test_auth_media_type(cluster):
    def login(media):
        response = cluster.clients["alice"].post(
            "/auth/login",
            headers={"Content-Type": media},
            json={"username": "alice", "password": cluster.pw["alice"]},
        )
        return response.status_code

    assert login("Application/JSON ; charset=utf-8") == 200
    for media in ("application/jsonp", "text/plain; application/json", "text/json"):
        assert login(media) == 400


def test_quota_rollback_before_close(tmp_path, monkeypatch):
    from backend.cloud import policy
    from backend.workspace.common import WorkspaceError
    from backend.workspace.db import WorkspaceStore

    store = WorkspaceStore(tmp_path / "db")
    store.initialize()
    with store.transaction(write=True) as db:
        db.execute("CREATE TABLE quota_probe(payload BLOB)")
    calls = []
    connect = sqlite3.connect

    class Tracked(sqlite3.Connection):
        def rollback(self):
            calls.append("rollback")
            super().rollback()

        def close(self):
            calls.append("close")
            super().close()

    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "home", lambda: store.root)
    monkeypatch.setattr(policy, "current", lambda: {"total_bytes": 1})
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=Tracked)
    )
    with pytest.raises(WorkspaceError) as caught, store.transaction(write=True) as db:
        db.execute("INSERT INTO quota_probe VALUES(zeroblob(131072))")
    assert (caught.value.status, caught.value.code) == (507, "disk_quota")
    with closing(connect(store.db_path)) as db:
        assert db.execute("SELECT count(*) FROM quota_probe").fetchone()[0] == 0
    assert calls == ["rollback", "close"]


def test_sessions(cluster):
    c = cluster
    a, b = c.clients.values()
    assert a.get(NB).status_code == 401
    assert a.post("/auth/register", json={}).status_code == 401
    first = c.login("alice")
    c.login("bob")
    for route in ("/knowledge/models", "/forge/models", "/providers/12345678-1234-1234-1234-123456789abc/models", "/forge/tts/options"):
        assert a.get(API + route + "?refresh=true").status_code == 403
    assert a.get(NB, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert a.get(NB, headers={"Host": "elsewhere.example"}).status_code == 403
    assert a.get(NB, headers={"X-Tenant": "bob"}).status_code == 403
    assert a.get(NB, headers={"X-Exam-Cloud": "invalid"}).status_code == 403
    assert (
        a.get(c.urls["alice"] + NB, headers={"X-Exam-Cloud": "invalid"}).status_code
        == 403
    )
    assert (
        a.options(NB, headers={"Origin": c.urls["gateway"]}).headers[
            "access-control-allow-origin"
        ]
        == c.urls["gateway"]
    )
    assert (
        a.post(
            PRO, json={"api_key": "synthetic-sensitive", "bogus": "field"}
        ).status_code
        == 422
    )
    assert (
        "synthetic-sensitive"
        not in a.post(
            PRO, json={"api_key": "synthetic-sensitive", "bogus": "field"}
        ).text
    )
    assert a.get(NB + "?backend=bob").status_code == 403
    for path in (
        "/tenants/bob/notebooks",
        "/obsidian",
        "/settings/storage",
        "/settings/office-preview",
        "/providers/local-cli/example/enable",
        "/settings/forge-tools",
        "/skills",
        "/notebooks/" + c.nid + "/skills",
        "/skills/import-url",
        "/knowledge/models",
        "/notebooks/" + c.nid + "/forge/jobs",
    ):
        assert a.get(API + path).status_code == 403, path
    assert (
        a.post(
            PRO,
            json={"name": "local", "preset_id": "codex_cli", "protocol": "local_cli"},
        ).status_code
        == 403
    )
    assert (
        a.post(
            PRO,
            json={
                "name": "model",
                "preset_id": "custom_openai",
                "base_url": "http://127.0.0.1:8100",
            },
        ).status_code
        == 403
    )
    assert (
        a.put(
            API + "/knowledge/parsers/settings", json={"pdf_parser": "mineru"}
        ).status_code
        == 403
    )
    params = {"refresh_token": first["refresh_token"]}
    second = ok(a.post("/auth/refresh", json=params))
    assert a.post("/auth/refresh", json=params).status_code == 401
    assert a.get(NB).status_code == 401
    a.headers["authorization"] = "Bearer " + second["access_token"]
    assert a.post("/auth/logout").status_code == 204
    assert a.get(NB).status_code == 401
    c.login("alice")
    c.admin("disable", "alice")
    assert a.get(NB).status_code == 401
    assert b.get(NB).is_success
    c.admin("enable", "alice")
    assert a.get(NB).status_code == 401
    c.login("alice")
    c.pw["alice"] = secrets.token_urlsafe()
    c.admin("password", "alice", c.pw["alice"])
    assert a.get(NB).status_code == 401
    c.login("alice")
    c.admin("revoke", "alice")
    assert a.get(NB).status_code == 401
    for _ in range(9):
        r = a.post("/auth/login", json={"username": "alice", "password": "invalid"})
    assert r.status_code == 429
    c.admin("retire", "bob")
    assert b.get(NB).status_code == 401


def seed(c, u):
    a = c.clients[u]
    c.login(u)
    assert ok(a.post(NB, json={"title": u}))["id"] == c.nid
    secret = "synthetic-" + u
    provider = ok(
        a.post(
            PRO,
            json={
                "preset_id": "custom_openai",
                "name": u,
                "api_key": secret,
                "base_url": "https://models.example/v1",
                "models": [
                    {
                        "id": MODEL,
                        "display_name": "Fixture",
                        "web_search_mode": "optional",
                    },
                    {"id": "sonar", "display_name": "native"},
                    {
                        "id": "hidden-web",
                        "display_name": "alias",
                        "web_search_mode": "none",
                    },
                    {
                        "id": "embed",
                        "display_name": "Embedding",
                        "slots": ["embedding"],
                    },
                ],
            },
        )
    )
    assert secret not in a.get(PRO).text
    pid = provider["id"]
    ok(
        a.put(
            PRO + "/slots",
            json={
                "slots": [
                    {"slot": "embedding", "provider_id": pid, "model_id": "embed"}
                ]
            },
        )
    )
    ok(
        a.put(
            API + "/knowledge/parsers/settings",
            json={"embedding_backend": "provider_slot"},
        )
    )
    data = ("独立检索内容 " + u + " photosynthesis 光合作用，叶绿素吸收光能。").encode()
    src = ok(a.post(c.nb + "/sources", files={"file": ("test.txt", data)}))
    path = c.nb + "/sources/" + src["id"]
    assert a.get(path + "/file").content == data
    if u == "bob":
        import io

        from pypdf import PdfWriter

        buf = io.BytesIO()
        pdf = PdfWriter()
        pdf.add_blank_page(72, 72)
        pdf.write(buf)
        doc = ok(
            a.post(c.nb + "/sources", files={"file": ("blank.pdf", buf.getvalue())})
        )
        url = c.nb + "/sources/" + doc["id"] + "/file"
        partial = a.get(url, headers={"Range": "bytes=1-5"})
        assert partial.status_code == 206 and partial.content == buf.getvalue()[1:6]
        assert a.head(url).headers["content-length"] == str(len(buf.getvalue()))
    assert a.post(path + "/index?parser_id=mineru").status_code == 403
    conv = ok(a.post(c.nb + "/conversations", json={"title": u}))
    turn = {
        "question": "photosynthesis 光合作用",
        "mode": "free",
        "provider": "hub",
        "provider_id": pid,
        "recipients": dict(primary=provider["recipient_revision"], backup=None, vision=None),
        "model": MODEL,
        "response_format": "v4",
        "selected_source_ids": [],
    }
    return (
        path,
        c.nb + "/conversations/" + conv["id"],
        turn,
        provider["recipient_revision"],
    )


def test_client_auth(cluster):
    c = cluster
    a = c.clients["alice"]
    origin = c.client_origin
    headers = {"Origin": origin}
    preflight = a.options(NB, headers=headers)
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == origin
    assert "Idempotency-Key" in preflight.headers["access-control-allow-headers"]
    assert "Content-Range" in preflight.headers["access-control-expose-headers"]
    assert a.options(NB, headers={"Origin": origin + "0"}).status_code == 403
    first = c.login("alice")
    c.login("alice")
    change = {"current_password": "bad", "new_password": secrets.token_hex(18)}
    assert a.post("/auth/password", json=change).status_code == 403
    change["current_password"] = c.pw["alice"]
    assert a.post("/auth/password", json=change, headers=headers).status_code == 204
    assert a.get(NB).status_code == 401
    assert (
        a.post(
            "/auth/refresh", json={"refresh_token": first["refresh_token"]}
        ).status_code
        == 401
    )
    c.pw["alice"] = change["new_password"]
    c.login("alice")


def test_turn_receipt(cluster):
    c = cluster
    a = c.clients["alice"]
    _, chat, turn, _ = seed(c, "alice")
    run = str(uuid.uuid4())
    data = dict(turn, run_id=run, question="slow-fixture")

    def submit(**changes):
        return a.post(
            chat + "/turns", json={**data, **changes}, headers={"Idempotency-Key": run}
        )

    assert submit(run_id=str(uuid.uuid4())).status_code == 409
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(submit)
        wait_for(lambda: "waiting" in c.events("alice"))
        assert submit().status_code == 409
        assert "completed" in first.result().text
    c.stop()
    c.start()
    assert "completed" in submit().text
    assert submit(question="different").status_code == 409
    assert submit(visual_style="proactive").status_code == 409
    with closing(sqlite3.connect(c.db("alice"))) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM answer_turns WHERE run_id=?", (run,)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM messages WHERE conversation_id=?",
                (chat.split("/")[-1],),
            ).fetchone()[0]
            == 2
        )
    assert c.events("alice").count("waiting") == 1


def test_isolation(cluster):
    c = cluster
    a, b = c.clients.values()
    with ThreadPoolExecutor(2) as pool:
        (path, chat, turn, rev), (other, *_) = list(
            pool.map(lambda u: seed(c, u), USERS)
        )
    assert (
        a.get(other + "/file").status_code == b.get(path + "/file").status_code == 404
    )
    assert (c.root / "users/alice/config/master.key").read_bytes() != (
        c.root / "users/bob/config/master.key"
    ).read_bytes()
    for u in USERS:
        wait_for(lambda u=u: "vectors" in c.events(u))
        with closing(sqlite3.connect(c.db(u))) as db:
            wait_for(
                lambda: db.execute(
                    "select count(*) from source_chunk_embeddings"
                ).fetchone()[0]
            )
            import struct

            vector = db.execute(
                "select vector from source_chunk_embeddings"
            ).fetchone()[0]
            assert struct.unpack("fff", vector)[USERS.index(u)] == 1.0
            assert (
                db.execute("select api_key_encrypted from provider_configs")
                .fetchone()[0]
                .startswith("enc:v1:")
            )
        assert ok(c.clients[u].get(c.nb))["title"] == u

    def ask(**extras):
        return a.post(
            chat + "/turns", json={**turn, "run_id": str(uuid.uuid4()), **extras}
        )

    opt = {"web_search": True, "web_search_target": "optional:" + rev + ":" + MODEL}
    native = {
        "model": "sonar",
        "web_search": True,
        "web_search_target": "native:" + rev + ":sonar",
    }
    config = {
        "preset": "tavily",
        "endpoint": "https://search.example/query",
        "api_key": "fixture",
    }
    assert a.put(SEARCH + "/config", json=config).status_code == 403
    assert ask(model="hidden-web").status_code == 403
    assert ask(model="unlisted").status_code == 403
    assert ask(**opt).status_code == ask(**native).status_code == 403
    assert a.post(SEARCH + "/test?revision=a").status_code == 403
    assert set(c.events("alice")) == {"vectors"}
    c.admin("policy", "alice", search=True)
    assert b.put(SEARCH + "/config", json=config).status_code == 403
    assert ask(model="sonar").status_code == 403
    for opts in (opt, native):
        res = ask(**opts)
        assert "completed" in res.text, res.text[:800]
    assert {"optional", "native"} <= set(c.events("alice"))
    revision = ok(a.put(SEARCH + "/config", json=config))["revision"]
    test = SEARCH + "/test?revision=" + revision
    ok(a.post(test))
    assert (
        "completed"
        in ask(
            web_search=True, web_search_target=revision + ":" + rev + ":" + MODEL
        ).text
    )
    c.admin("policy", "alice", search=False)
    assert a.post(test).status_code == 403
    assert c.events("alice").count("web") == 2
    assert "web" not in c.events("bob")

    for cancel in (True, False):
        run = str(uuid.uuid4())
        t = time.monotonic()
        count = c.events("alice").count("cancelled")
        with a.stream(
            "POST",
            chat + "/turns",
            json={**turn, "question": "slow-fixture", "run_id": run},
        ) as r:
            it = r.iter_lines()
            assert next(it).startswith("event:")
            first = time.monotonic() - t
            print("first SSE", first)
            assert first < 2
            wait_for(lambda count=count: c.events("alice").count("waiting") > count)
            if cancel:
                ok(a.post(chat + "/turns/" + run + "/cancel"))
                assert "cancel" in "".join(it)
        wait_for(lambda count=count: c.events("alice").count("cancelled") > count, 5)
    res = ask(mode="mixed", selected_source_ids=[path.split("/")[-1]])
    assert "completed" in res.text, res.text[:1000]
    assert "retrieved" in c.events("alice")
    export = a.post(
        chat + "/export-markdown",
        json={"flavor": "standard", "turns": [{"answer_markdown": "private export"}]},
    )
    assert export.is_success and "content-disposition" in export.headers
    assert (
        b.post(
            chat + "/export-markdown", json={"turns": [{"answer_markdown": "other"}]}
        ).status_code
        == 404
    )
    c.measure()


def test_signed_internal_request(cluster):
    from backend.cloud.config import sign

    c = cluster
    user = "alice"
    folder = c.root / "links" / user
    policy = json.loads((folder / "policy.json").read_bytes())
    token = sign(
        (folder / "service.key").read_bytes(),
        "workspace",
        20,
        request="GET " + NB + "?",
        sub=user,
        policy=policy,
    )
    with httpx.Client(trust_env=False, headers={"x-exam-cloud": token}) as client:
        assert client.get(c.urls["bob"] + NB).status_code == 403
        assert client.get(c.urls[user] + PRO).status_code == 403
        assert client.get(c.urls[user] + NB).status_code == 200
        assert client.get(c.urls[user] + NB).status_code == 403
    a = c.clients[user]
    assert a.get(NB, headers={"Authorization": "Bearer " + token}).status_code == 401
    c.login(user)
    assert a.get(NB, headers={"Authorization": "Bearer broken"}).status_code == 401
    assert (
        a.post(
            "/auth/login",
            content=b"a" * 4100,
            headers={"Content-Type": "application/json"},
        ).status_code
        == 413
    )


def test_quotas(cluster):
    c = cluster
    a, b = c.clients.values()
    for u in USERS:
        c.login(u)
        ok(c.clients[u].post(NB, json={"title": u}))

    def upload(client, raw):
        return client.post(c.nb + "/sources", files={"file": ("test.txt", raw)})

    c.admin("policy", "alice", file_bytes=10)
    assert upload(a, b"x" * 11).status_code == 413
    assert (
        a.post(
            c.nb + "/chat-attachments", files={"files": ("note.txt", b"x" * 12)}
        ).status_code
        == 413
    )
    path = c.nb + "/sources/" + ok(upload(a, b"x" * 10))["id"]
    c.admin("policy", "alice", total_bytes=1)
    assert upload(a, b"small").status_code == 507
    assert a.get(path + "/file").content == b"x" * 10
    assert a.delete(path).is_success
    assert upload(b, b"not affected").is_success
    c.admin("policy", "alice", file_bytes=500000, total_bytes=1250000)
    # Two overlapping reservations cannot both spend the same free space.
    import threading

    barrier = threading.Barrier(2)

    def concurrent(char):
        raw = char * 245000
        request = httpx.Request(
            "POST", "http://127.0.0.1", files={"file": ("held.txt", raw)}
        )
        data = request.read()

        def pieces():
            yield data[:100]
            barrier.wait(timeout=4)
            time.sleep(0.4)
            yield data[100:]

        return a.post(
            c.nb + "/sources",
            headers={
                "content-type": request.headers["content-type"],
                "content-length": str(len(data)),
            },
            content=pieces(),
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(concurrent, (b"a", b"b")))
    assert sorted(results) == [201, 507], results

    def indexed():
        return ok(a.get(c.nb + "/sources"))[0]

    wait_for(lambda: indexed()["index_status"] == "failed")
    src_id = indexed()["id"]
    c.admin("policy", "alice", total_bytes=1024**3)
    assert ok(a.post(c.nb + "/sources/" + src_id + "/index"))["index_status"] == "ready"
    assert upload(a, b"recovered").is_success
    assert a.post(
        c.nb + "/notes", json={"title": "huge", "markdown": "a" * 500001}
    ).status_code in (413, 422)
    c.admin("policy", "alice", file_bytes=8)
    assert (
        a.post(
            c.nb + "/notes", json={"title": "note", "markdown": "123456789"}
        ).status_code
        == 413
    )
    assert not ok(a.get(c.nb + "/notes"))


def test_snapshot_restart(cluster, tmp_path):
    c = cluster
    path, chat, turn, _ = seed(c, "alice")
    a, b = c.clients.values()
    c.login("bob")
    ok(b.post(NB, json={"title": "bob"}))
    src = a.get(path + "/file").content
    attachment = ok(
        a.post(
            c.nb + "/chat-attachments",
            files={"files": ("doc.txt", b"private file", "text/plain")},
        )
    )[0]
    content = c.nb + "/chat-attachments/" + attachment["id"] + "/content"
    assert a.get(content).content == b"private file"
    assert b.get(content).status_code == 404
    wait_for(lambda: "vectors" in c.events("alice"))
    snapshot = tmp_path / "offline-copy"

    def backup(command, *options, fail=False):
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "backend.cloud.backup",
                command,
                str(snapshot),
                *options,
            ],
            env=c.env(),
            timeout=30,
            capture_output=True,
            text=True,
            check=False,
        )
        assert bool(r.returncode) == fail, r.stderr

    note = ok(
        a.post(c.nb + "/notes", json={"title": "恢复测试", "markdown": "独立课程笔记"})
    )
    backup("save")
    backup("verify")
    c.stop()
    c.start()
    assert a.get(path + "/file").content == src
    c.admin("disable", "alice")
    c.stop()
    (c.root / "users/alice").rename(tmp_path / "old-volume")
    backup("restore", "--only", "alice")
    c.admin("enable", "alice")
    c.start()
    assert a.get(path + "/file").status_code == 401
    assert ok(b.get(c.nb))["title"] == "bob"
    c.login("alice")
    assert a.get(content).content == b"private file"
    c.stop()
    c.root = tmp_path / "fresh"
    backup("restore")
    c.start()
    assert a.get(NB).status_code == b.get(NB).status_code == 401
    c.login("alice")
    assert a.get(path + "/file").content == src
    assert a.get(content).content == b"private file"
    assert ok(a.get(c.nb + "/notes/" + note["id"]))["markdown"] == "独立课程笔记"
    res = a.post(chat + "/turns", json={**turn, "run_id": str(uuid.uuid4())})
    assert "completed" in res.text, res.text[:600]
    (snapshot / "users/alice/config/master.key").write_bytes(b"invalid")
    backup("verify", fail=True)


@pytest.mark.skipif(
    not os.getenv("EXAM_TEST_BGE"), reason="supply isolated, offline FastEmbed cache"
)
def test_real_bge(cluster):
    import shutil

    c = cluster

    def embed(u):
        cache = Path(os.environ["EXAM_TEST_BGE"]).resolve()
        shutil.copytree(cache, c.root / "users" / u / "models", dirs_exist_ok=True)
        a = c.clients[u]
        c.login(u)
        ok(a.post(NB, json={"title": u}))
        data = (
            "独立检索内容 "
            + u
            + " photosynthesis 光合作用 "
            + ("蓝藻" if u == "alice" else "松树")
        ).encode()
        src = ok(a.post(c.nb + "/sources", files={"file": ("biology.txt", data)}))
        with closing(sqlite3.connect(c.db(u))) as db:
            query = "select vector from source_chunk_embeddings where dim=512 and source_id=?"
            wait_for(lambda: db.execute(query, (src["id"],)).fetchone(), 60)
            v = db.execute(query, (src["id"],)).fetchone()[0]
        provider = ok(
            a.post(
                PRO,
                json={
                    "name": u,
                    "preset_id": "custom_openai",
                    "api_key": "synthetic-" + u,
                    "base_url": "https://models.example/v1",
                    "models": [{"id": MODEL, "display_name": "fixture"}],
                },
            )
        )
        conv = ok(a.post(c.nb + "/conversations", json={"title": u}))
        response = a.post(
            c.nb + "/conversations/" + conv["id"] + "/turns",
            json={
                "provider": "hub",
                "provider_id": provider["id"],
                "recipients": dict(primary=provider["recipient_revision"], backup=None, vision=None),
                "model": MODEL,
                "response_format": "v4",
                "run_id": str(uuid.uuid4()),
                "question": "photosynthesis 光合作用",
                "mode": "mixed",
                "selected_source_ids": [src["id"]],
            },
        )
        assert "completed" in response.text and "retrieved" in c.events(u), (
            response.text[:500]
        )
        return v

    with ThreadPoolExecutor(2) as pool:
        left, right = pool.map(embed, USERS)
    assert len(left) == len(right) == 2048 and left != right
    print("local BGE")
    c.measure()


@pytest.mark.skipif(not os.getenv("EXAM_BROWSER_OUTPUT"), reason="requires built UI")
def test_pdf_worker_mime(cluster):
    worker_url = cluster.urls["gateway"] + "/sw.js"
    response = httpx.get(worker_url, trust_env=False)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/javascript"
    assert httpx.post(worker_url, trust_env=False).status_code >= 400
    assets = Path(__file__).resolve().parents[2] / "frontend/dist/assets"
    workers = list(assets.glob("pdf.worker.min-*.mjs"))
    assert workers
    for worker in workers:
        res = httpx.get(
            cluster.urls["gateway"] + "/assets/" + worker.name, trust_env=False
        )
        assert res.status_code == 200
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["content-type"].split(";")[0] == "text/javascript"


@pytest.mark.skipif(
    not os.getenv("EXAM_BROWSER_OUTPUT"), reason="requires built UI + Playwright"
)
@pytest.mark.parametrize("phase", ["edit", "switch", "pdf", "flow", "session", "strict-search"])
def test_cloud_browser(cluster, phase):
    c = cluster
    dest = Path(os.environ["EXAM_BROWSER_OUTPUT"])
    dest.mkdir(exist_ok=True, parents=True)
    for u in USERS:
        _, chat, turn, _ = seed(c, u)
        if phase == "flow" and u == "alice":
            # Switching courses intentionally sweeps empty chats. Revisit a populated thread.
            res = c.clients[u].post(chat + "/turns", json={**turn, "run_id": str(uuid.uuid4())})
            assert res.is_success and "completed" in res.text, res.text[:600]
        ok(
            c.clients[u].post(
                c.nb + "/notes",
                json={
                    "title": "shared" if u == "alice" else "bob-note",
                    "markdown": "test",
                },
            )
        )
    if phase == "strict-search":
        c.admin("policy", "alice", search=True)
    if phase == "pdf":
        import io

        from PIL import Image, ImageDraw

        buf = io.BytesIO()
        image = Image.new("RGB", (600, 780), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((48, 56, 552, 184), fill="#15594e")
        pen.text((78, 94), "ExamNotebook / PDF", fill="white", font_size=42)
        pen.text((48, 240), "01    Photosynthesis", fill="#15594e", font_size=34)
        pen.text(
            (48, 312), "Light + water + carbon dioxide", fill="black", font_size=26
        )
        pen.text((48, 364), "Glucose + oxygen", fill="black", font_size=26)
        image.save(buf, format="PDF")
        ok(
            cluster.clients["alice"].post(
                c.nb + "/sources", files={"file": ("lesson.pdf", buf.getvalue())}
            )
        )
    if phase == "flow":
        ok(c.clients["alice"].post(NB, json={"title": "Biology"}))
    local_env = dict(
        c.env(),
        EXAMNOTEBOOK_CLOUD="0",
        EXAM_CLIENT_GATEWAYS=c.urls["gateway"],
        EXAMNOTEBOOK_CONFIG_DIR=str(c.root / "client/config"),
        EXAMNOTEBOOK_DATA_DIR=str(c.root / "client/db"),
        EXAMNOTEBOOK_DISABLE_EMBEDDINGS="1",
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            c.client_origin.split(":")[-1],
            "--no-access-log",
        ],
        env=local_env,
    )
    try:
        wait_for(
            lambda: (
                httpx.get(c.client_origin + API + "/health", trust_env=False).is_success
            )
        )
        ok(
            httpx.post(
                c.client_origin + NB,
                trust_env=False,
                json={"title": "Local"},
                headers={
                    "X-ExamNotebook-Action": "workspace",
                    "Origin": c.client_origin,
                },
            )
        )
        subprocess.run(
            ["node", "frontend/cloud-check.mjs"],
            input=json.dumps(
                {
                    "local": c.client_origin,
                    "gateway": c.urls["gateway"],
                    "pw": c.pw,
                    "artifacts": str(dest),
                    "phase": phase,
                }
            ).encode(),
            check=True,
            timeout=150,
        )
        if phase == "flow":
            saved = ok(c.clients["alice"].get(c.nb + "/notes"))
            assert [note["title"] for note in saved] == ["lesson 5"]
    finally:
        proc.terminate()
        proc.wait(10)


def test_business_limits(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from starlette.requests import Request

    from backend.cloud import gateway

    now = 100.0
    monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: now))
    app = object.__new__(gateway.Gateway)
    app.host = "localhost"
    app.origin = "https://localhost"
    app.backends = {"alice", "bob"}
    app.rates = {u: gateway.Window() for u in app.backends}
    app.active = gateway.Counter()
    app.auth = SimpleNamespace(current=lambda token, logout, **kwargs: {"name": token})

    async def request(path=API + "/health", user="alice"):
        req = Request(
            {
                "type": "http",
                "path": path,
                "raw_path": path.encode(),
                "method": "POST" if path.endswith("/cancel") else "GET",
                "query_string": b"",
                "headers": [
                    (b"host", b"localhost"),
                    (b"authorization", b"Bearer " + user.encode()),
                ],
            }
        )
        await app.dispatch(req, None)

    async def exercise():
        nonlocal now
        release = asyncio.Event()
        full = asyncio.Event()

        async def proxy(req, send, row, token, watch=None):
            assert watch is None  # Health and cancel never inherit a stream admission.
            if token == "alice" and not req.scope["path"].endswith("/cancel"):
                if app.active[token] == 24:
                    full.set()
                await release.wait()

        app.proxy = proxy
        reads = [asyncio.create_task(request()) for _ in range(24)]
        try:
            await asyncio.wait_for(full.wait(), 3)
            with pytest.raises(gateway.Refused) as refused:
                await request()
            assert refused.value.status == 429
            await request(API + "/turns/one/cancel")
            await request(user="bob")
        finally:
            release.set()
            await asyncio.gather(*reads)
        assert app.active["alice"] == 0
        await request()
        now += 61
        for _ in range(600):
            await request("/auth/me")
        with pytest.raises(gateway.Refused) as refused:
            await request()
        assert refused.value.status == 429
        await request(user="bob")
        now += 61
        await request()

    asyncio.run(exercise())


def test_assets():
    import yaml

    root = Path(__file__).resolve().parents[2]
    spec = yaml.safe_load((root / "docker-compose.yml").read_text())
    assert spec["networks"]["alice-private"]["internal"]
    for name, svc in spec["services"].items():
        assert svc["user"] == "10001:10001" and svc["read_only"]
        assert svc["pids_limit"] and svc["mem_limit"] and svc["cpus"]
        assert "docker.sock" not in str(svc)
        if name != "gateway":
            user = svc["environment"]["EXAM_ACCOUNT"]
            assert "ports" not in svc and "auth" not in str(svc["volumes"])
            assert all("/" + user in v for v in svc["volumes"])
            assert svc["volumes"][0].endswith(":ro")
    assert "proxy_buffering off;" in (root / "deploy/nginx.conf").read_text()
    assert "HEALTHCHECK" in (root / "Dockerfile").read_text()


def test_wal_minimum(monkeypatch):
    from backend.cloud import config

    monkeypatch.setattr(config.sqlite3, "sqlite_version_info", (3, 51, 2))
    with pytest.raises(RuntimeError, match="3.51.3"):
        config.check_runtime()


def test_policy_replace_retries_sharing_error(tmp_path, monkeypatch):
    from backend.cloud import auth

    monkeypatch.setattr(auth, "link", lambda user: tmp_path)
    monkeypatch.setattr(auth, "PERSONAL", False)
    auth.publish({"name": "alice", "enabled": 1})
    target = tmp_path / "policy.json"
    original = type(target).replace
    attempts = 0
    failures = 2

    def busy(path, dest):
        nonlocal attempts
        attempts += 1
        if attempts <= failures:
            exc = PermissionError("briefly in use")
            exc.winerror = 5
            raise exc
        return original(path, dest)

    monkeypatch.setattr(type(target), "replace", busy)
    auth.publish({"name": "alice", "enabled": 0})
    assert attempts == 3 and json.loads(target.read_bytes())["enabled"] == 0
    failures = 100
    with pytest.raises(PermissionError):
        auth.publish({"name": "alice", "enabled": 1})
    assert attempts < 20 and json.loads(target.read_bytes())["enabled"] == 0
