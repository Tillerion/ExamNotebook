"""Exercise the real loopback gateway with temporary synthetic workspaces."""

from backend.tests.test_cloud import NB, cluster, ok
from backend.tests.test_personal import personal


def test_reader_cache(personal):
    personal.start()
    client = personal.clients["alice"]
    personal.login("alice")
    me = ok(client.get("/auth/me"))
    assert me["account_id"] == "alice" and len(me["workspace_id"]) == 64
    headers = {"x-exam-reader": me["workspace_id"]}
    nb = NB + "/" + ok(client.get(NB))[0]["id"]
    pdf = next(row for row in ok(client.get(nb + "/sources")) if row["kind"] == "pdf")
    for path in ("/notes", "/forge/mindmaps", "/forge/flashcards?snapshot=1", "/sources/" + pdf["id"] + "/file"):
        request = dict(headers, **{"x-examnotebook-preview": "canvas"})
        first = client.get(nb + path, headers=request)
        assert first.status_code == 200 and first.content
        grant = client.get(nb + path, headers=request | {"x-exam-hot": "unlock"})
        assert grant.status_code == 204 and not grant.content
        assert "no-store" in grant.headers["cache-control"]
        material = grant.headers["x-exam-unseal"]
        assert len(material) == 64 and "x-exam-unseal" not in first.headers
        auto = client.get(nb + path, headers=request | {"x-exam-hot": "read"})
        assert auto.headers["x-exam-unseal"] == material
        denied = client.get(nb + path, headers=request | {"x-exam-hot": "unlock", "x-exam-reader": "0" * 64})
        assert denied.status_code == 403 and "x-exam-unseal" not in denied.headers
        denied = client.get(nb + path, headers=request | {"x-exam-hot": "unlock", "authorization": "Bearer invalid"})
        assert denied.status_code == 401 and "x-exam-unseal" not in denied.headers
        request["if-none-match"] = first.headers["etag"]
        again = client.get(nb + path, headers=request)
        assert again.status_code == 304 and not again.content, (path, first.headers["etag"], again.headers.get("etag"), first.content == again.content)
        denied = client.get(nb + path, headers=request | {"x-exam-reader": "0" * 64})
        assert denied.status_code == 403 and "etag" not in denied.headers
        denied = client.get(nb + path, headers=request | {"authorization": "Bearer invalid"})
        assert denied.status_code == 401 and "etag" not in denied.headers
        if path == "/notes":
            ok(client.post(nb + path, json={"title": "new", "markdown": "changed"}))
            assert client.get(nb + path, headers=request).status_code == 200
    for path in ("/api/v1/providers", nb + "/notes/missing", NB + "/missing/forge/mindmaps"):
        res = client.get(path, headers=headers | {"x-exam-hot": "unlock"})
        assert "etag" not in res.headers and "x-exam-unseal" not in res.headers


def test_reader_cache_strict(cluster):
    for user in ("alice", "bob"):
        cluster.login(user)
        client = cluster.clients[user]
        assert "workspace_id" not in ok(client.get("/auth/me"))
        for path in ("/notes", "/forge/mindmaps"):
            response = client.get(cluster.nb + path, headers={
                "x-exam-hot": "unlock", "x-exam-reader": "0" * 64, "if-none-match": '"foreign"',
            })
            assert response.status_code == 403 and "etag" not in response.headers and "x-exam-unseal" not in response.headers
