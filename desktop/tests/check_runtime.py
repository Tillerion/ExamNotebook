"""Exercise native modules and the *shipped* interpreter, with disposable paths."""
import asyncio
import contextlib
import os
from pathlib import Path
import sys
import tempfile

root = Path(sys.argv[1]).resolve()
assert sys.flags.isolated and Path(sys.executable).resolve() == root / "runtime/python/python.exe"
assert all(Path(s).resolve().is_relative_to(root / "runtime/python") for s in sys.path)
with tempfile.TemporaryDirectory(prefix="exam-desktop-runtime-") as temp, contextlib.chdir(temp):
    os.environ.update(LOCALAPPDATA=temp, EXAMNOTEBOOK_CONFIG_DIR=temp, EXAMNOTEBOOK_DATA_DIR="",
                      EXAMNOTEBOOK_DISABLE_EMBEDDINGS="1", EXAMNOTEBOOK_WORKSPACE_RESPONSES="0",
                      EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW="0", HF_HUB_OFFLINE="1")
    sys.path.insert(0, str(root / "desktop"))
    import sidecar
    sidecar.configure_runtime()
    import personal_host, argon2, jwt, cryptography
    from backend.cloud import gateway
    import onnxruntime
    import pypdfium2
    import pythoncom
    import tkinter
    import typst
    from backend.app import app
    from backend.workspace.forge.verification_sandbox import run_python_sandbox
    from backend.workspace.forge.html_verifier import verify_bundled_html_async

    assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
    pdf = typst.compile(b"= ExamNotebook\nSample", format="pdf")
    with pypdfium2.PdfDocument(pdf) as document:
        assert len(document) == 1
    result = run_python_sandbox("import numpy as np\nprint(np.arange(5).sum())", timeout_seconds=10)
    assert result.ok and "10" in result.stdout, result
    print("Native libraries and python -I sandbox OK")
    if os.environ.get("EXAMNOTEBOOK_DESKTOP_BROWSER"):
        report = asyncio.run(verify_bundled_html_async(
            "<!doctype html><html><body><h1>ExamNotebook</h1><p>" +
            "Offline browser rendering and content verification. " * 5 + "</p></body></html>"
        ))
        assert report.checked_at and report.status == "passed", report
        print("Offline system browser OK")
    os.environ["EXAMNOTEBOOK_DESKTOP_BROWSER"] = ""
    report = asyncio.run(verify_bundled_html_async("<!doctype html><p>Offline</p>"))
    assert report.status == "skipped" and "Edge" in report.summary, report
    print("Missing browser fallback OK")
