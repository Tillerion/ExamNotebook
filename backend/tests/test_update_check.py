import httpx
import pytest
from fastapi.testclient import TestClient
from backend.app import app
from backend.workspace.providers import public_network

@pytest.mark.parametrize("status,expected", [(200,200),(302,502),(429,429),(403,429),(0,504),(-1,502),(500,502)])
def test_check(monkeypatch,status,expected):
    async def service(self, request):
        assert str(request.url) == "https://api.github.com/repos/Tillerion/ExamNotebook/releases"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if status == -1:
            raise httpx.ConnectError("private")
        if not status:
            raise httpx.ReadTimeout("private")
        return httpx.Response(status, headers={"location":"https://invalid.local"},json=[
            {"tag_name":"v0.9.0-pre"},{"tag_name":"v0.10.0-pre.2"},
            {"tag_name":"v0.10.0-pre.10","name":"Preview","html_url":"https://invalid.local"},
            {"tag_name":"v1.0.0","draft":True},{"tag_name":"v9.0.0/.."}])
    monkeypatch.setattr(public_network.PublicAsyncTransport,"handle_async_request",service)
    res=TestClient(app,base_url="http://127.0.0.1").get("/api/v1/system/check-update",headers={"Authorization":"Bearer synthetic"})
    assert res.status_code == expected
    assert "invalid.local" not in res.text and "private" not in res.text
    if status==200:
        assert res.json()["tag"]=="v0.10.0-pre.10"


def test_stable_beats_own_preview():
    from backend.update_check import latest
    assert latest([{"tag_name": "v0.9.0"}, {"tag_name": "v0.9.0-pre"}])["tag"] == "v0.9.0"
    with pytest.raises(ValueError):
        latest([{"tag_name": "../untrusted"}])
