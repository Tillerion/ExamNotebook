"""Disposable loopback personal gateway for the Playwright reader spec."""
import json
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path

from backend.tests.test_personal import Personal


def seed(path):
    def uid():
        return str(uuid.uuid4())

    with sqlite3.connect(path) as db:
        notebook = db.execute("select id from notebooks").fetchone()[0]
        chat = db.execute("select id from conversations").fetchone()[0]
        db.execute("INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",
                   (uid(), chat, json.dumps({"text": "叶片中的气孔"})))
        for kind, title, content in [
            ("mindmap", "光合作用", "# 光合作用\n## 光反应\n- 叶绿体\n- 光合色素\n## 暗反应\n- 固碳"),
            ("report", "植物生理学", "光照强度影响光合速率"),
        ]:
            db.execute("INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,created_at,updated_at) VALUES (?,?,?,?,?,datetime('now'),datetime('now'))",
                       (uid(), notebook, kind, title, content))
        db.execute("INSERT INTO forge_bookmarks (id,notebook_id,title,excerpt,created_at) VALUES (?,?,?,?,datetime('now'))",
                   (uid(), notebook, "重点", "碳循环"))
        db.execute("INSERT INTO forge_mistakes (id,notebook_id,question_fingerprint,question_type,stem,knowledge_point,wrong_count,created_at,updated_at) VALUES (?,?,?,'single_choice','植物呼吸','呼吸',1,datetime('now'),datetime('now'))",
                   (uid(), notebook, uid()))
        db.execute("INSERT INTO forge_quiz_sessions (id,notebook_id,title,mode,config_json,questions_json,total_count,created_at,updated_at) VALUES (?,?,?,'instant','{}',?,1,datetime('now'),datetime('now'))",
                   (uid(), notebook, "生物测验", json.dumps([dict(index=0, type="single_choice", stem="光合作用的产物", options=["氧气","氮气"], answer="氧气", explanation="水的光解", hint="", knowledge_point="生物")])))
        db.execute("INSERT INTO notes (id,notebook_id,title,markdown,created_at,updated_at) VALUES (?,?,?, ?,datetime('now'),datetime('now'))",
                   (uid(), notebook, "课堂记录", "光合作用笔记"))
        return notebook


def extra_course():
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.tests.test_workspace_office_preview import _make_minimal_docx_bytes
    from backend.tests.test_cloud import NB, ok
    from PIL import Image, ImageDraw
    from io import BytesIO

    with TestClient(app, base_url="http://127.0.0.1", headers={
        "origin": "http://127.0.0.1", "x-examnotebook-action": "workspace",
    }) as client:
        url = NB + "/" + ok(client.get(NB))[0]["id"]
        second = NB + "/" + ok(client.post(NB, json={"title": "Physics"}))["id"]
        image = Image.new("RGB", (500, 600), "white")
        ImageDraw.Draw(image).text((40, 80), "Physics / Light", fill="#11675b", font_size=38)
        buf = BytesIO()
        image.save(buf, format="PDF")
        ok(client.post(second + "/sources", files={"file": ("physics.pdf", buf.getvalue())}))
        ok(client.post(url + "/sources", files={"file": ("plants.docx", _make_minimal_docx_bytes("Plants"))}))


def run(folder):
    c = Personal(folder)
    try:
        c.run("-c", "from backend.tests.test_personal import desktop_seed;desktop_seed()", env=c.local())
        path = c.data / "workspace.sqlite3"
        notebook = seed(path)
        if "--hot" in sys.argv:
            from backend.tests.test_workspace_office_preview import _write_python_converter_wrapper
            wrapper = _write_python_converter_wrapper(folder, """
import sys
from pathlib import Path
from PIL import Image, ImageDraw
img=Image.new("RGB",(600,740),"white")
ImageDraw.Draw(img).text((40,80),"Office / Plants",font_size=48,fill="#11675b")
img.save(Path(sys.argv[sys.argv.index("--outdir")+1])/(Path(sys.argv[-1]).stem+".pdf"),"PDF")
""")
            env = c.env
            c.env = lambda: dict(env(), EXAMNOTEBOOK_SOFFICE=str(wrapper))
            c.run("-c", "from backend.tests.reader_gateway import extra_course;extra_course()", env=c.local())
        c.admin("init")
        c.admin("create", "alice", c.pw["alice"])
        c.start()
        print("ready " + json.dumps([c.urls["gateway"], c.pw["alice"], notebook]), flush=True)
        for line in sys.stdin:
            if line.strip() == "change":
                with sqlite3.connect(path) as db:
                    db.execute("UPDATE notes SET markdown=markdown || '修订'")
            elif line.strip() == "revoke":
                c.admin("disable", "alice")
            else:
                break
            print("done", flush=True)
    finally:
        c.stop()
        for client in c.clients.values():
            client.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        run(Path(tmp))
