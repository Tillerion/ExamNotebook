"""The desktop adapter is optional and the regular FastAPI surface stays unchanged."""
import hashlib
import hmac
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.app import app
from backend.workspace import office_preview
from desktop.sidecar import desktop_app


def test_desktop_identity_is_bound_to_child_and_challenge(tmp_path, monkeypatch):
    for var in ("LOCALAPPDATA", "EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR"):
        monkeypatch.setenv(var, str(tmp_path / var))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    key = b"synthetic-key"
    challenge = "A" * 64
    headers = {"X-Exam-Challenge": challenge}
    url = "http://127.0.0.1:41001"
    with TestClient(app, base_url=url) as web:
        assert web.get("/_desktop/identity", headers=headers).status_code == 404
        assert web.get("/api/v1/health").json()["status"] == "ready"
    with TestClient(desktop_app(app, key, 41001), base_url=url) as client:
        answer = client.get("/_desktop/identity", headers=headers)
        assert answer.text == hmac.new(key, ("41001:" + challenge).encode(), hashlib.sha256).hexdigest()
        assert answer.headers["cache-control"] == "no-store" and key not in answer.content
        assert client.get("/_desktop/identity").status_code == 503
        assert client.post("/_desktop/identity", headers=headers).status_code == 503
        assert client.get("/_desktop/shutdown").status_code == 404
        assert client.get("/api/v1/health").json()["status"] == "ready"


def test_warm_worker_quit_is_private_to_registered_child(monkeypatch):
    command = [sys.executable, "-I", "-c",
               "import sys,json; sys.exit(0 if json.loads(sys.stdin.readline()) == {'cmd':'quit'} else 1)"]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as owned, subprocess.Popen(command, stdin=subprocess.PIPE) as other:
        worker = office_preview._WarmOfficeComWorker("ms_office", "document")
        worker._proc = owned
        monkeypatch.setattr(office_preview, "_COM_DAEMON_SLOTS", {("ms_office", "document"): worker})
        office_preview._shutdown_warm_com_workers()
        assert owned.wait(4) == 0 and other.poll() is None
        other.communicate(b'{"cmd":"quit"}\n', timeout=4)
        assert other.returncode == 0
