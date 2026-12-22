import gzip

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from backend.cloud.public_assets import public_asset


def test_asset_variants(tmp_path):
    async def asset(request):
        return await public_asset(tmp_path, request.path_params["name"], request)

    client = TestClient(Starlette(routes=[Route("/{name}", asset)]))
    name = "journal-AbcD_123.js"
    data = b"export default 42" * 1000
    (tmp_path / name).write_bytes(data)
    (tmp_path / (name + ".gz")).write_bytes(gzip.compress(data))
    (tmp_path / "plain.js").write_bytes(data)
    assert "cache-control" not in client.get("/plain.js").headers
    gz = client.get("/" + name, headers={"Accept-Encoding": "gzip"})
    assert gz.content == data and gz.headers["content-encoding"] == "gzip"
    assert gz.headers["vary"] == "Accept-Encoding" and "immutable" in gz.headers["cache-control"]
    assert client.get("/" + name, headers={"If-None-Match": gz.headers["etag"]}).status_code == 304
    raw = client.get("/" + name, headers={"Accept-Encoding": "gzip;q=0, *;q=1"})
    assert "content-encoding" not in raw.headers and raw.headers["etag"] != gz.headers["etag"]
    part = client.get("/" + name, headers={"Range": "bytes=2-5"})
    assert part.status_code == 206 and part.content == data[2:6]
    assert client.get("/" + name, headers={"Accept-Encoding": "*;q=0"}).status_code == 406
    assert client.get("/journal-AbcD_124.js").status_code == 404


def test_gateway_static_headers(tmp_path, monkeypatch):
    from backend.cloud import gateway

    # Exercise the real ASGI dispatch and response headers with no tenant or secret.
    monkeypatch.setattr(gateway, "PERSONAL", False)
    app = object.__new__(gateway.Gateway)
    app.host = "127.0.0.1:18861"
    app.origin = "http://" + app.host
    app.origins = {app.origin}
    app.dist = tmp_path
    assets = tmp_path / "assets"
    assets.mkdir()
    (tmp_path / "index.html").write_text("<head></head>", encoding="utf8")
    (tmp_path / "sw.js").write_text("/* offline */", encoding="utf8")
    (assets / "bootstrap.js").write_text("void 0", encoding="utf8")
    client = TestClient(app, base_url=app.origin)
    for path in ["/", "/sw.js", "/auth/health", "/assets/bootstrap.js"]:
        assert "no-store" in client.get(path).headers["cache-control"]
    for version in ["abcdefgh", "bcdefgh2"]:
        name = "shell-" + version + ".js"
        data = version.encode() * 1000
        (assets / name).write_bytes(data)
        (assets / (name + ".gz")).write_bytes(gzip.compress(data))
        res = client.get("/assets/" + name, headers={"Accept-Encoding": "gzip", "Origin": app.origin})
        assert res.content == data and res.headers["content-encoding"] == "gzip"
        assert res.headers["cache-control"] == gateway.PUBLIC_CACHE
        assert {"Origin", "Accept-Encoding"} == set(res.headers["vary"].split(", "))
        assert client.head("/assets/" + name, headers={"Accept-Encoding": "gzip"}).headers["content-length"] == res.headers["content-length"]
        partial = client.get("/assets/" + name, headers={"Range": "bytes=1-4"})
        assert partial.content == data[1:5] and partial.status_code == 206
        assert "content-encoding" not in partial.headers
