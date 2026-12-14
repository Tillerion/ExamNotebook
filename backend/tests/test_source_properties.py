from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.workspace.db import utc_now

ACTION_HEADERS = {
    "Origin": "http://127.0.0.1:8146",
    "X-ExamNotebook-Action": "workspace",
}


def test_source_properties_endpoint_and_course_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0")

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_a = client.post(
            "/api/v1/notebooks",
            json={"title": "高等数学"},
            headers=ACTION_HEADERS,
        )
        assert nb_a.status_code == 201
        nb_a_id = nb_a.json()["id"]

        nb_b = client.post(
            "/api/v1/notebooks",
            json={"title": "线性代数"},
            headers=ACTION_HEADERS,
        )
        assert nb_b.status_code == 201
        nb_b_id = nb_b.json()["id"]

        folder_resp = client.post(
            f"/api/v1/notebooks/{nb_a_id}/source-folders",
            json={"name": "讲义目录"},
            headers=ACTION_HEADERS,
        )
        assert folder_resp.status_code == 201
        folder_id = folder_resp.json()["id"]

        md_bytes = "# 第一章 极限\n\n函数极限的定义与性质。\n\n## 1.1 夹逼准则\n\n若 $g(x) \\le f(x) \\le h(x)$。\n".encode(
            "utf-8"
        )
        up = client.post(
            f"/api/v1/notebooks/{nb_a_id}/sources?folder_id={folder_id}",
            files={"file": ("limits.md", md_bytes, "text/markdown")},
            headers=ACTION_HEADERS,
        )
        assert up.status_code == 201
        src = up.json()
        src_id = src["id"]

        # Wait for automatic background indexing to finish (or trigger if still not_indexed)
        import time

        props = None
        for _ in range(40):
            r = client.get(f"/api/v1/notebooks/{nb_a_id}/sources/{src_id}/properties")
            assert r.status_code == 200
            props = r.json()
            if props["index_status"] == "ready":
                break
            if props["index_status"] == "not_indexed":
                client.post(
                    f"/api/v1/notebooks/{nb_a_id}/sources/{src_id}/index",
                    headers=ACTION_HEADERS,
                )
            time.sleep(0.1)
        assert props is not None and props["index_status"] == "ready"
        assert props["id"] == src_id
        assert props["notebook_id"] == nb_a_id
        assert props["notebook_title"] == "高等数学"
        assert props["filename"] == "limits.md"
        assert props["extension"] == ".md"
        assert props["kind"] == "markdown"
        assert props["folder_name"] == "讲义目录"
        assert props["size"] == len(md_bytes)
        assert props["file_exists"] is True
        assert props["modified_at"] is not None
        assert props["index_status"] == "ready"
        assert props["index_parser"] == "builtin"
        assert props["index_fallback"] is False
        assert props["chunk_count"] >= 1
        assert props["total_chars"] > 10
        assert props["direct_read_eligible"] is True
        assert props["coverage_label"] is not None

        # Cross-course isolation MUST return 404
        cross = client.get(
            f"/api/v1/notebooks/{nb_b_id}/sources/{src_id}/properties"
        )
        assert cross.status_code == 404

        # Verify fallback meta, embeddings, outlines, and evidence assets surface cleanly
        now = utc_now()
        with app.state.workspace.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute(
                    "UPDATE source_parse_meta SET parser_id = ?, detail_json = ?, updated_at = ? "
                    "WHERE source_id = ? AND notebook_id = ?",
                    (
                        "mineru",
                        json.dumps(
                            {
                                "fallback": True,
                                "fallback_reason": "MinerU 云端超时，已回退内置解析",
                                "segmented_pdf_pages": 12,
                            },
                            ensure_ascii=False,
                        ),
                        now,
                        src_id,
                        nb_a_id,
                    ),
                )
                first_chunk_id = conn.execute(
                    "SELECT id FROM source_chunks WHERE source_id = ? LIMIT 1",
                    (src_id,),
                ).fetchone()["id"]
                conn.execute(
                    "INSERT OR REPLACE INTO source_chunk_embeddings "
                    "(chunk_id, notebook_id, source_id, source_version, model_name, dim, vector, created_at) "
                    "VALUES (?, ?, ?, 1, 'BAAI/bge-small-zh-v1.5', 512, ?, ?)",
                    (first_chunk_id, nb_a_id, src_id, b"\x00" * 8, now),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO source_outlines "
                    "(source_id, notebook_id, source_version, index_version, outline_json, updated_at) "
                    "VALUES (?, ?, 1, 1, ?, ?)",
                    (
                        src_id,
                        nb_a_id,
                        json.dumps(
                            [{"title": "第一章 极限", "children": [{"title": "1.1 夹逼准则"}]}],
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO source_evidence_assets "
                    "(id, notebook_id, source_id, source_version, index_version, asset_id, part_path, mime, sha256, width, height, location_json) "
                    "VALUES (?, ?, ?, 1, 1, 'img_01', 'media/img1.png', 'image/png', 'abc', 100, 80, '{}')",
                    (str(uuid.uuid4()), nb_a_id, src_id),
                )

        enriched = client.get(
            f"/api/v1/notebooks/{nb_a_id}/sources/{src_id}/properties"
        ).json()
        assert enriched["index_parser"] == "mineru"
        assert enriched["index_fallback"] is True
        assert "回退" in (enriched["index_fallback_reason"] or "")
        assert enriched["index_pdf_progress"] == {"processed_pages": 12, "total_pages": 12}
        assert enriched["embedding_count"] >= 1
        assert enriched["embedding_model"] == "BAAI/bge-small-zh-v1.5"
        assert enriched["embedding_dim"] == 512
        assert enriched["outline_node_count"] == 2
        assert enriched["evidence_asset_count"] == 1
