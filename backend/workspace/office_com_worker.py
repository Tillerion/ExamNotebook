"""Isolated Windows COM worker for high-fidelity native MS Office / WPS PDF export.

Supports both one-shot conversion (``--input ... --output ...``) and warm daemon
mode (``--daemon --idle-timeout 90``), where a single Word or PowerPoint COM
instance stays warm across consecutive documents and automatically quits after
idle timeout or EOF. Macros and UI prompts are unconditionally disabled.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Any

# Office automation constants
_MSO_AUTOMATION_SECURITY_FORCE_DISABLE = 3
_WD_ALERTS_NONE = 0
_WD_EXPORT_FORMAT_PDF = 17
_WD_DO_NOT_SAVE_CHANGES = 0
_PP_SAVE_AS_PDF = 32
_PP_ALERTS_NONE = 1
_MSO_FALSE = 0
_MSO_TRUE = -1


def _emit(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=True), flush=True)


def _create_word_app(prog_id: str) -> Any:
    import win32com.client  # type: ignore[import-untyped]

    app = win32com.client.DispatchEx(prog_id)
    for attr, val in (
        ("Visible", False),
        ("DisplayAlerts", _WD_ALERTS_NONE),
        ("AutomationSecurity", _MSO_AUTOMATION_SECURITY_FORCE_DISABLE),
    ):
        try:
            setattr(app, attr, val)
        except Exception:
            pass
    try:
        app.Options.ConfirmConversions = False
    except Exception:
        pass
    return app


def _export_word_with_app(app: Any, input_path: Path, output_path: Path) -> None:
    doc = None
    try:
        doc = app.Documents.Open(
            str(input_path),
            False,  # ConfirmConversions
            True,   # ReadOnly
            False,  # AddToRecentFiles
            "__examnotebook_nopass__",  # PasswordDocument
            "",     # PasswordTemplate
            False,  # Revert
            "__examnotebook_nopass__",  # WritePasswordDocument
            "",     # WritePasswordTemplate
            0,      # Format
            0,      # Encoding
            False,  # Visible
            False,  # OpenAndRepair
            0,      # DocumentDirection
            True,   # NoEncodingDialog
        )
        try:
            doc.ExportAsFixedFormat(
                OutputFileName=str(output_path),
                ExportFormat=_WD_EXPORT_FORMAT_PDF,
                OpenAfterExport=False,
                OptimizeFor=0,
                CreateBookmarks=1,
                DocStructureTags=True,
                BitmapMissingFonts=True,
                UseISO19005_1=False,
            )
        except Exception:
            doc.SaveAs(str(output_path), FileFormat=_WD_EXPORT_FORMAT_PDF)
    finally:
        if doc is not None:
            try:
                doc.Close(SaveChanges=_WD_DO_NOT_SAVE_CHANGES)
            except Exception:
                pass


def _quit_word_app(app: Any) -> None:
    try:
        app.Quit(SaveChanges=_WD_DO_NOT_SAVE_CHANGES)
    except Exception:
        try:
            app.Quit()
        except Exception:
            pass


def _create_ppt_app(prog_id: str) -> Any:
    import win32com.client  # type: ignore[import-untyped]

    app = win32com.client.DispatchEx(prog_id)
    for attr, val in (
        ("DisplayAlerts", _PP_ALERTS_NONE),
        ("AutomationSecurity", _MSO_AUTOMATION_SECURITY_FORCE_DISABLE),
    ):
        try:
            setattr(app, attr, val)
        except Exception:
            pass
    return app


def _export_ppt_with_app(app: Any, input_path: Path, output_path: Path) -> None:
    pres = None
    try:
        pres = app.Presentations.Open(
            str(input_path),
            _MSO_TRUE,   # ReadOnly
            _MSO_TRUE,   # Untitled
            _MSO_FALSE,  # WithWindow
        )
        try:
            pres.ExportAsFixedFormat(
                str(output_path),
                2,
                Intent=1,
                FrameSlides=_MSO_FALSE,
                PrintHiddenSlides=_MSO_FALSE,
                IncludeDocProperties=True,
                KeepIRMSettings=False,
                DocStructureTags=True,
                BitmapMissingFonts=True,
                UseISO19005_1=False,
            )
        except Exception:
            pres.SaveAs(str(output_path), _PP_SAVE_AS_PDF)
    finally:
        if pres is not None:
            try:
                pres.Close()
            except Exception:
                pass


def _quit_ppt_app(app: Any) -> None:
    try:
        app.Quit()
    except Exception:
        pass


def _run_daemon(
    engine: str,
    prog_id: str,
    create_app,
    export_fn,
    quit_app,
    idle_timeout: float,
) -> int:
    req_queue: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        try:
            for line in sys.stdin:
                req_queue.put(line)
        finally:
            req_queue.put(None)

    threading.Thread(target=_reader, daemon=True).start()

    app = create_app(prog_id)
    try:
        _emit({"ready": True, "engine": engine})
        while True:
            try:
                raw_line = req_queue.get(timeout=idle_timeout)
            except queue.Empty:
                break
            if raw_line is None:
                break
            text = raw_line.strip()
            if not text:
                continue
            try:
                req = json.loads(text)
            except ValueError:
                _emit({"ok": False, "error": "Invalid JSON command."})
                continue
            if req.get("cmd") == "quit":
                break
            try:
                in_path = Path(req["input"]).resolve()
                out_path = Path(req["output"]).resolve()
                out_path.parent.mkdir(parents=True, exist_ok=True)
                export_fn(app, in_path, out_path)
                if not out_path.is_file() or out_path.stat().st_size < 64:
                    _emit({"ok": False, "error": "COM exporter produced no valid PDF output."})
                else:
                    _emit({"ok": True, "engine": engine, "size": out_path.stat().st_size})
            except Exception as exc:
                msg = str(exc)[:300]
                _emit({"ok": False, "error": msg})
                # RPC server unavailable / disconnected -> exit so parent restarts cleanly.
                if "-2147023174" in msg or "-2147417848" in msg or "-2147418111" in msg:
                    break
        return 0
    finally:
        quit_app(app)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=("ms_office", "wps"), required=True)
    parser.add_argument("--kind", choices=("document", "presentation"), required=True)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--idle-timeout", type=float, default=90.0)
    parser.add_argument("--input")
    parser.add_argument("--output")
    args = parser.parse_args()

    if os.name != "nt":
        _emit({"ok": False, "error": "COM conversion is only supported on Windows."})
        return 2

    prog_map = {
        ("ms_office", "document"): ("Word.Application", _create_word_app, _export_word_with_app, _quit_word_app),
        ("ms_office", "presentation"): ("PowerPoint.Application", _create_ppt_app, _export_ppt_with_app, _quit_ppt_app),
        ("wps", "document"): ("KWPS.Application", _create_word_app, _export_word_with_app, _quit_word_app),
        ("wps", "presentation"): ("KWPP.Application", _create_ppt_app, _export_ppt_with_app, _quit_ppt_app),
    }
    prog_id, create_app, export_fn, quit_app = prog_map[(args.engine, args.kind)]

    try:
        import pythoncom  # type: ignore[import-untyped]
    except ImportError as exc:
        _emit({"ok": False, "error": f"pywin32 unavailable: {exc}"})
        return 3

    pythoncom.CoInitialize()
    try:
        if args.daemon:
            return _run_daemon(
                args.engine, prog_id, create_app, export_fn, quit_app, max(5.0, args.idle_timeout)
            )
        if not args.input or not args.output:
            _emit({"ok": False, "error": "Missing --input or --output."})
            return 2
        input_path = Path(args.input).resolve()
        output_path = Path(args.output).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        app = create_app(prog_id)
        try:
            export_fn(app, input_path, output_path)
        finally:
            quit_app(app)
        if not output_path.is_file() or output_path.stat().st_size < 64:
            _emit({"ok": False, "error": "COM exporter produced no valid PDF output."})
            return 1
        _emit({"ok": True, "engine": args.engine, "size": output_path.stat().st_size})
        return 0
    except Exception as exc:
        _emit({"ok": False, "error": str(exc)[:300]})
        return 1
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
