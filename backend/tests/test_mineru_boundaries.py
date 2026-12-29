import io
import json
import socket
import subprocess
import sys
import uuid
import zipfile

import httpx
import pytest
from pypdf import PdfReader, PdfWriter

from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.contracts import ExtractionResult
from backend.workspace.knowledge.parsers import image_parser, mineru, mineru_pdf
from backend.workspace.providers import public_network


def test_mineru_unpaginated_excerpts_do_not_invent_an_original_page():
    locator = mineru._segments_from_markdown("无页码的解析正文")[0].locator
    assert locator.kind == "parsed"
    assert locator.page is None


def test_zip_text_budget_is_checked_before_member_read(monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("full.md", "Text." * 100)
    monkeypatch.setattr(mineru, "MAX_MINERU_TEXT_BYTES", 100, raising=False)
    with pytest.raises(WorkspaceError, match="超出"):
        mineru._extract_segments_from_mineru_zip(archive.getvalue())


def test_large_pdf_splits_to_actual_byte_budget_and_cleans_temp_parts(monkeypatch, tmp_path):
    original = tmp_path / "large-bytes.pdf"
    writer = PdfWriter()
    for _ in range(20):
        writer.add_blank_page(400, 300)
    writer.write(original)
    budget = original.stat().st_size // 2
    monkeypatch.setattr(mineru_pdf, "TARGET_PART_BYTES", budget)
    uploaded = []

    def parse_file(path, name):
        assert path.stat().st_size <= budget
        with path.open("rb") as stream:
            uploaded.append((path, name, len(PdfReader(stream).pages)))
        return ExtractionResult(segments=[])

    result = mineru_pdf.parse_cloud_pdf(
        original, original.name, endpoint="https://mineru.net/api/v4",
        parse_file=parse_file, checkpoint=None,
    )
    assert result.segmented_pdf_pages == 20
    next_page = 1
    for path, name, size in uploaded:
        assert name == f"pages-{next_page}-{next_page + size - 1}.pdf"
        assert not path.exists()
        next_page += size
    assert next_page == 21 and len(uploaded) > 1


def test_mineru_signed_targets_are_limited_to_configured_storage_hosts():
    base = "https://mineru.net/api/v4"
    assert mineru._signed_storage_url("https://cdn-mineru.openxlab.org.cn/out.zip", base)
    with pytest.raises(WorkspaceError, match="存储域名"):
        mineru._signed_storage_url("https://unapproved.example/out.zip", base)


def test_public_transport_rejects_nonpublic_resolution_and_preserves_tls_name(monkeypatch):
    def records(*addresses):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443)) for address in addresses]

    request = httpx.Request("GET", "https://cdn-mineru.openxlab.org.cn/result.zip?signature=fake")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: records("8.8.8.8", "127.0.0.1"))
    with pytest.raises(WorkspaceError, match="公网地址"):
        public_network._public_ip(request.url)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: records("8.8.8.8"))
    pinned = public_network._pin_request(request, public_network._public_ip(request.url))
    assert pinned.url.host == "8.8.8.8"
    assert pinned.url.query == request.url.query
    assert pinned.headers["host"] == pinned.extensions["sni_hostname"] == "cdn-mineru.openxlab.org.cn"


def test_tesseract_adapter_is_opt_in_and_scoped(monkeypatch, tmp_path):
    image = tmp_path / "fixture.png"
    monkeypatch.delenv("EXAMNOTEBOOK_TESSERACT_PATH", raising=False)
    assert image_parser._transcribe_with_tesseract(image) is None
    monkeypatch.setenv("EXAMNOTEBOOK_TESSERACT_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_TESSERACT_LANG", "eng")

    def fake_run(args, **kwargs):
        assert args[1:] == [str(image), "stdout", "-l", "eng"]
        assert kwargs["timeout"] <= 20
        return subprocess.CompletedProcess(args, 0, stdout=b"\n synthetic OCR text \n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert image_parser._transcribe_with_tesseract(image) == "synthetic OCR text"
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    assert image_parser._transcribe_with_tesseract(image) is None


def _result_zip(items, md, *, other=None, generic=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hash_content_list.json" if generic else "demo_content_list.json", json.dumps(items, ensure_ascii=False))
        zf.writestr("full.md" if generic else "demo.md", md)
        for name, data in (other or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize("structured,markdown,direct,expected", [
    ("full", "full", None, "full"),
    ("bracketed", "continuous", None, "full"),
    ("bracketed", "generic", None, "full"),
    ("bracketed", "multiline", None, "full"),
    ("bracketed", "tables", None, "full"),
    ("full", "bare", None, "full"),
    ("full", "python", None, "full"),
    ("full", "tilde", None, "full"),
    ("partial", "blocks", None, "full"),
    ("partial", "partial", None, "partial"),
    ("partial", "full", None, "full"),
    ("empty", "full", None, "full"),
    ("full", "full", "partial", "partial"),
    ("full", "full", "plain", "plain"),
    ("partial", "partial", "full", "full"),
])
def test_mineru_result_selection_through_index(tmp_path, monkeypatch, structured, markdown, direct, expected):
    from backend.workspace.db import WorkspaceManager, utc_now
    from backend.workspace.knowledge import index_store, retrieval

    full = {
        1: ["A telescope collects light from distant stars."],
        2: ["2.1 Refraction", "A prism separates white light into its constituent colours."],
        3: ["The incident ray crosses the boundary at a fixed angle."],
        4: ["The transmitted ray bends towards the normal in denser glass."],
        5: ["Question: what determines the reflected direction?", "Answer: reflection preserves the angle."],
    }
    partial = {1: full[1], 2: full[2][:1], 3: full[3], 5: full[5][:1]}
    versions = {"full": full, "partial": partial, "empty": {}}
    texts = {key: "\n\n".join(f"--- page {n} ---\n" + "\n\n".join(lines) for n, lines in pages.items())
             for key, pages in versions.items()}
    texts["plain"] = "\n\n".join(line for lines in full.values() for line in lines)
    versions["bracketed"] = {**full, 2: [full[2][0], "The final spectrum depends on the glass."]}
    for key, raw in [("continuous", texts["plain"]), ("generic", texts["full"])]:
        texts[key] = raw.replace("2.1 Refraction", "## 2.1 Refraction").replace(
            full[2][-1], full[2][-1] + "\n\nThe final spectrum depends on the glass.")
    formula = "$$\nn = c/v\n$$"
    table = "|medium|speed|\n|---|---|\n|vacuum|c|"
    html = "<table>\n<tr>\n<td>distance</td>\n</tr>\n<tr>\n<td>duration</td>\n</tr>\n</table>"
    texts["blocks"] = texts["full"].replace(full[4][0], "\n\n".join([full[4][0], formula, table, html]))
    items = [dict(type="text", text=line, page_idx=n - 1)
             for n, lines in versions[structured].items() for line in lines]
    if markdown in ("multiline", "tables"):
        blocks = [formula] if markdown == "multiline" else [table, table.replace("vacuum|c", "glass|v")]
        for block in blocks:
            items.append(dict(page_idx=0, type="equation", text="n = c/v") if markdown == "multiline"
                         else dict(page_idx=0, type="table", table_body=block))
        texts[markdown] = texts["continuous"].replace(full[1][0], "\n\n".join(full[1] + blocks))
    if markdown in ("bare", "python", "tilde"):
        fence = ("~" if markdown == "tilde" else '`') * 3
        opening = fence + ("python" if markdown == "python" else "")
        snippets = ["angle = 30", "velocity = 5"] if markdown == "python" else ["angle = 30"]
        code = "\n\n".join(f"{opening}\n{snippet}\n{fence}" for snippet in snippets)
        items = [item for item in items if item["page_idx"] != 1]
        texts[markdown] = texts["full"].replace(full[2][-1], full[2][-1] + "\n\n" + code)
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            data = {"batch_id": "demo", "file_urls": ["https://mineru.net/upload"]}
        elif request.method == "PUT":
            return httpx.Response(200)
        elif request.url.path == "/result.zip":
            return httpx.Response(200, content=_result_zip(items, texts[markdown], generic=markdown in ("continuous", "generic", "multiline", "tables")))
        else:
            data = {"extract_result": [{"state": "done", "full_zip_url": "https://mineru.net/result.zip",
                                        "markdown": texts.get(direct)}]}
        return httpx.Response(200, json={"data": data})

    settings = mineru.ParserRetrievalSettings(office_parser="mineru", fallback_to_builtin=False,
                                              mineru_api_token_encrypted="synthetic")
    monkeypatch.setattr(mineru, "decrypt_secret", lambda _: "synthetic")
    monkeypatch.setattr(mineru, "DEFAULT_MINERU_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(index_store, "load_parser_retrieval_settings", lambda _: settings)
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    path = tmp_path / "demo.pptx"
    path.write_bytes(b"synthetic")
    notebook, source = str(uuid.uuid4()), str(uuid.uuid4())
    received = []
    chunker = index_store.chunk_segments

    def capture(segments, **kwargs):
        received.extend(segments)
        return chunker(segments, **kwargs)

    monkeypatch.setattr(index_store, "chunk_segments", capture)
    with mgr.lease() as store, store.transaction(write=True) as conn:
        root = store.root
        conn.execute("INSERT INTO notebooks(id,title,description,archived,created_at,updated_at) "
                     "VALUES(?,'optics','',0,?,?)", (notebook, utc_now(), utc_now()))
        conn.execute("INSERT INTO sources(id,notebook_id,filename,storage_key,mime,size,sha256,created_at,"
                     "version,index_status,kind) VALUES(?,?,'demo.pptx','demo','app/test',9,'sha',?,"
                     "1,'pending','presentation')", (source, notebook, utc_now()))
    drafts, assets, parser, detail = index_store._extract_and_chunk(
        "presentation", path, filename=path.name, manager=mgr, parser_id_override="mineru")
    assert calls == ["POST", "PUT", "GET"] + ([] if direct else ["GET"])
    assert parser == "mineru"
    index_store._publish_index_result(mgr, initial_root=root, notebook_id=notebook, source_id=source,
                                      source_version=1, source_sha256="sha", source_kind="presentation",
                                      source_storage_key="demo", drafts=drafts, assets=assets,
                                      parser_id=parser, parse_detail=detail)
    with mgr.lease() as store, store.transaction() as conn:
        chunks = index_store.load_current_chunks(conn, notebook, [source])
    assert len(chunks) == {"plain": 1, "partial": 4, "full": 5}[expected]
    assert all(s.raw_text == s.text for s in received)
    if markdown in ("multiline", "tables"):
        assert received[0].text == "\n\n".join(full[1] + blocks)
        assert all(block in chunks[0].text for block in blocks)
    if markdown in ("bare", "python", "tilde"):
        assert received[1].text.endswith(code) and code in chunks[1].text
        # "angle" also appears in the original page 3 prose. Locate the code hit.
        for snippet in snippets:
            hits = retrieval.retrieve(snippet, chunks)
            assert [h.chunk.locator.page for h in hits if snippet in h.chunk.text] == [2]
    if markdown == "blocks":
        assert all(block in received[3].text for block in (formula, table, html))
        for word in ("vacuum", "duration"):
            assert word in chunks[3].text and retrieval.retrieve(word, chunks)[0].chunk.locator.page == 4
        assert "n = c/v" in chunks[3].text
    if structured == "bracketed":
        assert "The final spectrum depends on the glass." in chunks[1].text
    for rows in (received, drafts, chunks):
        for n, lines in full.items():
            for line in lines:
                pages = [r.locator.page for r in rows for _ in range(r.text.count(line))]
                present = line in versions.get(expected, full).get(n, [])
                assert pages == ([None if expected == "plain" else n] if present else [])
    for page, term in enumerate(["telescope", "prism", "incident", "transmitted", "preserves"], 1):
        hits = retrieval.retrieve(term, chunks)
        if expected == "partial" and page in (2, 4, 5):
            assert not any(term in h.chunk.text.lower() for h in hits)
        else:
            assert hits and term in hits[0].chunk.text.lower()
            assert hits[0].chunk.locator.page == (None if expected == "plain" else page)


def test_mineru_aligned_page_preserves_math_table_order_and_missing_paragraph():
    rows = [
        {"page_idx": 0, "text": "2.1 折射定律"},
        {"page_idx": 0, "type": "equation", "text": "n = c/v"},
        {"page_idx": 0, "type": "table", "table_caption": ["折射率"], "table_body": "|玻璃|1.5|"},
    ]
    body = "2.1 折射定律\n\n光在两种介质的界面改变方向。\n\n$$\nn = c/v\n$$\n\n折射率\n|玻璃|1.5|"
    result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, "--- page 1 ---\n" + body))
    assert [(s.locator.page, s.text, s.raw_text) for s in result] == [(1, body, body)]


@pytest.mark.parametrize("md", [
    "标题\n\n无页正文",
    "--- page 2 ---\n标题\n\n错页正文",
    "--- page 1 ---\n不同标题\n\n冲突",
    "--- page 1 ---\n标题\n\n标题\n\n重复",
    "--- page 1 ---\n标题\n\n正文\n--- page 1 ---\n另一段",
    "--- page 1 ---\n标题\n--- page -1 ---\n错页",
    "--- page 1 ---\n标题\n--- page 2 ---",
    "--- page 0 ---\n标题\n\n错误页码",
    "--- page 1 ---\n标题\n--- page 2 ---\n无后续页佐证",
])
def test_mineru_uncertain_alignment_keeps_original(md):
    data = _result_zip([{"page_idx": 0, "text": "标题"}], md)
    result = mineru._extract_segments_from_mineru_zip(data)
    assert [(s.locator.page, s.text) for s in result] == [(1, "标题")]


def test_mineru_multiple_documents_and_archive_limits(monkeypatch):
    rows = [{"page_idx": 0, "text": "标题"}]
    md = "--- page 1 ---\n标题\n\n正文"
    data = _result_zip(rows, md, other={"other.md": md + "异文", "other_content_list.json": "[]"})
    assert [s.text for s in mineru._extract_segments_from_mineru_zip(data)] == ["标题"]
    with pytest.raises(zipfile.BadZipFile):
        mineru._extract_segments_from_mineru_zip(b"not a zip")
    monkeypatch.setattr(mineru, "MAX_MINERU_TEXT_BYTES", 120)
    data = _result_zip(rows, md + "abc" * 100)
    assert [s.text for s in mineru._extract_segments_from_mineru_zip(data)] == ["标题"]


def test_mineru_single_newline_and_corrupt_optional_member():
    rows = [{"page_idx": 0, "text": "标题"}]
    body = "标题\n可见光通过棱镜发生色散。"
    md = "--- page 1 ---\n" + body
    assert [s.text for s in mineru._extract_segments_from_mineru_zip(_result_zip(rows, md))] == [body]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo_content_list.json", json.dumps(rows))
        zf.writestr("demo.md", md)
    corrupt = buf.getvalue().replace(b"--- page", b"--- xxxx")
    assert [s.text for s in mineru._extract_segments_from_mineru_zip(corrupt)] == ["标题"]


def test_mineru_repeated_formatting_is_not_duplicate_content():
    rows = [{"page_idx": i, "text": title} for i, title in enumerate(["光路与波速", "透射与反射"])]
    blocks = [
        "解：\n$$\nn = c/v\n$$\n\n|物质|折射率|\n|---|---|\n|玻璃|1.5|",
        "解：\n$$\nv = c/n\n$$\n\n|介质|速度|\n|---|---|\n|真空|c|",
    ]
    html = "<table>\n<tr>\n<td>距离</td>\n</tr>\n<tr>\n<td>时间</td>\n</tr>\n</table>"
    blocks[1] += "\n\n" + html
    pages = [r["text"] + "\n\n" + b for r, b in zip(rows, blocks)]
    md = "\n\n".join(f"--- page {n} ---\n{body}" for n, body in enumerate(pages, 1))
    result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, md))
    assert [(s.locator.page, s.text) for s in result] == list(enumerate(pages, 1))


@pytest.mark.parametrize("case", ["repeat", "conflict", "other", "cross", "gap", "edge", "wrong", "duplicate"])
def test_mineru_unproven_continuous_gaps_keep_structured_text(case):
    left, right = "第一束光沿法线入射。", "最终得到完整的光谱。"
    rows = [{"page_idx": 0, "text": left}, {"page_idx": 0, "text": right}]
    md = f"{left}\n\n可见光发生色散。\n\n{right}"
    other = None
    if case == "repeat":
        md = left + "\n" + md
    elif case == "conflict":
        md = md.replace(right, "无法得出结论。")
    elif case == "other":
        other = {"b.md": md}
    elif case in ("cross", "gap"):
        rows[1]["page_idx"] = 1 if case == "cross" else 2
    elif case == "edge":
        md += "\n\n不明尾页。"
    elif case == "wrong":
        md = "--- page 2 ---\n" + md
    else:
        md = md.replace("可见光发生色散。", "可见光发生色散。\n\n可见光发生色散。")
    result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, md, generic=True, other=other))
    assert "\n\n".join(s.text for s in result) == left + "\n\n" + right


@pytest.mark.parametrize("block", ["|材料|速度|\n|---|---|\n|真空|c|", "<table>\n<tr><td>折射</td></tr>\n</table>"])
def test_mineru_duplicate_whole_tables_are_not_supplements(block):
    rows = [{"page_idx": 0, "text": "光线改变方向。"}]
    md = f"--- page 1 ---\n光线改变方向。\n\n{block}\n\n{block}"
    assert [s.text for s in mineru._extract_segments_from_mineru_zip(_result_zip(rows, md))] == ["光线改变方向。"]


def test_mineru_generic_member_needs_more_than_a_shared_heading():
    rows = [{"page_idx": 0, "text": "课程复习重点"}]
    md = "--- page 1 ---\n# 课程复习重点\n\n其他课程的正文。"
    result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, md, generic=True))
    assert [s.text for s in result] == ["课程复习重点"]


@pytest.mark.parametrize("case", ["duplicate", "cross", "repeat_code", "open", "repeat_prose"])
def test_mineru_multiline_ambiguous_supplements(case):
    first, last = "A known incident direction.", "Another verified condition."
    block = "$$\nx = y\n$$"
    rows = [{"page_idx": 0, "type": "equation", "text": "x = y"},
            {"page_idx": 1, "text": first}, {"page_idx": 1, "text": last}]
    fence = "~" * 3
    code = f"{fence}\nx = 3\n{fence}"
    gap = {"duplicate": block, "cross": "Uncertain result.", "repeat_code": code + "\n\n" + code,
           "open": fence + "\nx = 3", "repeat_prose": code + "\nNote.\nNote."}[case]
    if case == "cross":
        rows[2]["page_idx"] = 2
    md = "\n\n".join([block, first, gap, last])
    result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, md, generic=True))
    assert "\n\n".join(s.text for s in result) == "\n\n".join([block, first, last])


def test_mineru_many_equal_table_headers_use_distinct_bodies():
    blocks = [f"|name|value|\n|---|---|\n|sample|{i}|" for i in range(1500)]
    md = "\n\n".join(blocks)
    assert mineru._anchored_pages(md, {1: blocks}) == [(1, md)]
    assert mineru._anchored_pages(md + "\n" + blocks[0], {1: blocks}) is None


def test_mineru_open_fence_and_duplicate_code_are_not_missing_pages():
    rows = [{"page_idx": 0, "text": "First page."}, {"page_idx": 2, "text": "Last page."}]
    for code in ("~~~\nx = 1", "~~~\n|x|\n~~~\n~~~\n|x|\n~~~"):
        md = f"--- page 1 ---\nFirst page.\n--- page 2 ---\n{code}\n--- page 3 ---\nLast page."
        result = mineru._extract_segments_from_mineru_zip(_result_zip(rows, md))
        assert [s.locator.page for s in result] == [1, 3]
