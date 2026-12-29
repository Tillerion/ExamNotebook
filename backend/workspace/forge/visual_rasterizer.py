"""V2-6d Cross-platform offline visual rasterizer (Mermaid, ECharts, SVG, KaTeX) and 16:9 slide PDF exporter."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Literal

_LOGGER = logging.getLogger(__name__)

RENDER_SCRIPT_PATH = (
    Path(__file__).resolve().parent
    / "skills"
    / "visual_render"
    / "render_visuals.mjs"
)

VisualBlockKind = Literal["mermaid", "chart", "echarts", "svg", "formula"]


@dataclass(frozen=True)
class VisualBlockSpec:
    id: str
    kind: VisualBlockKind
    code: str
    width: int = 820
    height: int = 420
    background: str = "#ffffff"
    color: str = "#0f172a"
    accent: str = "#1d4ed8"
    accent_soft: str = "#dbeafe"
    mono: bool = False
    handout: bool = False


def _resolve_node_executable() -> str | None:
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return None
    return shutil.which("node") or shutil.which("node.exe")


def sanitize_svg_markup(raw_svg: str) -> str | None:
    """Strip unsafe script/event/external-url constructs from SVG so it is safe for Typst or headless Chromium."""
    text = (raw_svg or "").strip()
    m = re.search(r"<svg\b[\s\S]*?</svg>", text, flags=re.IGNORECASE)
    if not m:
        return None
    svg = m.group(0)
    # Remove dangerous elements
    svg = re.sub(r"<(?:script|foreignObject|iframe|object|embed)\b[\s\S]*?</(?:script|foreignObject|iframe|object|embed)>", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"<(?:script|iframe|object|embed)\b[^>]*/?>", "", svg, flags=re.IGNORECASE)
    # Strip inline JS event handlers and external href/src references
    svg = re.sub(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"\s+(?:xlink:)?href\s*=\s*(['\"])\s*(?:javascript:|https?:|//)[^'\"]*\1", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"url\(\s*['\"]?\s*(?:https?:|//)[^)]*\)", "none", svg, flags=re.IGNORECASE)
    # Ensure xmlns attribute exists for Typst standalone SVG parsing
    if "xmlns=" not in svg[:180]:
        svg = re.sub(r"<svg\b", '<svg xmlns="http://www.w3.org/2000/svg"', svg, count=1, flags=re.IGNORECASE)
    return svg.strip()


def rasterize_visual_blocks(
    items: list[VisualBlockSpec],
    output_dir: Path,
    *,
    timeout_sec: float = 45.0,
) -> dict[str, Path]:
    """Batch-rasterize Mermaid / ECharts / SVG / KaTeX visuals into 2x PNGs using offline headless Chromium.

    Returns mapping `{item.id: png_path}` for items that succeeded; gracefully returns `{}` if Node/Playwright
    is unavailable so PDF/PPT exports never crash.
    """
    if not items:
        return {}
    node_exe = _resolve_node_executable()
    if not node_exe or not RENDER_SCRIPT_PATH.exists():
        return {}

    output_dir.mkdir(parents=True, exist_ok=True)
    job_payload: dict[str, Any] = {
        "output_dir": str(output_dir),
        "items": [
            {
                "id": it.id,
                "kind": it.kind,
                "code": it.code,
                "width": it.width,
                "height": it.height,
                "background": it.background,
                "color": it.color,
                "accent": it.accent,
                "accent_soft": it.accent_soft,
                "mono": it.mono,
                "handout": it.handout,
            }
            for it in items
        ],
    }

    job_file: str | None = None
    try:
        fd, job_file = tempfile.mkstemp(prefix="forge_vis_job_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(job_payload, fh, ensure_ascii=False)

        proc = subprocess.run(
            [node_exe, str(RENDER_SCRIPT_PATH), job_file],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        raw_out = (proc.stdout or "").strip()
        if not raw_out:
            _LOGGER.warning("visual_rasterizer returned no output: %s", (proc.stderr or "")[:240])
            return {}
        parsed: dict[str, Any] | None = None
        for line in reversed(raw_out.splitlines()):
            sline = line.strip()
            if sline.startswith("__VIS_JSON__:"):
                parsed = json.loads(sline[len("__VIS_JSON__:") :])
                break
        if parsed is None:
            parsed = json.loads(raw_out)
        out_map: dict[str, Path] = {}
        for item_id, res in (parsed.get("results") or {}).items():
            if isinstance(res, dict) and res.get("ok") and res.get("path"):
                p = Path(str(res["path"]))
                if p.exists() and p.stat().st_size > 0:
                    out_map[str(item_id)] = p
        return out_map
    except subprocess.TimeoutExpired as exc:
        # Recover only acknowledged files from this run, never stale or half-written PNGs.
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        completed = set(output.splitlines())
        recovered = {
            it.id: output_dir / f"{it.id}.png"
            for it in items
            if "__VIS_DONE__:" + json.dumps(it.id, ensure_ascii=False) in completed
            and (output_dir / f"{it.id}.png").is_file()
        }
        _LOGGER.warning("Visual render timed out, kept %d of %d images", len(recovered), len(items))
        return recovered
    except Exception as exc:
        _LOGGER.warning("visual_rasterizer failed gracefully: %s", exc)
        return {}
    finally:
        if job_file:
            try:
                os.unlink(job_file)
            except OSError:
                pass


def render_html_to_slides_pdf(
    html_doc: str,
    *,
    timeout_sec: float = 45.0,
) -> bytes | None:
    """Render a standalone 16:9 HTML slide deck to vector PDF via offline headless Chromium."""
    node_exe = _resolve_node_executable()
    if not node_exe or not RENDER_SCRIPT_PATH.exists():
        return None

    with tempfile.TemporaryDirectory(prefix="forge_slides_pdf_") as tmp_dir:
        tmp = Path(tmp_dir)
        html_path = tmp / "deck.html"
        pdf_path = tmp / "deck.pdf"
        job_path = tmp / "job.json"
        html_path.write_text(html_doc, encoding="utf-8")
        job_path.write_text(
            json.dumps(
                {
                    "items": [],
                    "pdf_html_path": str(html_path),
                    "pdf_out_path": str(pdf_path),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        try:
            proc = subprocess.run(
                [node_exe, str(RENDER_SCRIPT_PATH), str(job_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
            if pdf_path.exists() and pdf_path.stat().st_size > 100:
                return pdf_path.read_bytes()
            _LOGGER.warning("Slides PDF Chromium render empty: %s", (proc.stderr or proc.stdout or "")[:240])
            return None
        except Exception as exc:
            _LOGGER.warning("Slides PDF Chromium render failed gracefully: %s", exc)
            return None
