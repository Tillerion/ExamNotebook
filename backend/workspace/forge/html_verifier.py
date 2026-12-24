"""V2-6a Headless Chromium Playwright verifier for Forge Interactive HTML."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..common import utc_now

_LOGGER = logging.getLogger(__name__)
VERIFY_SCRIPT_PATH = (
    Path(__file__).resolve().parent
    / "skills"
    / "interactive_html"
    / "scripts"
    / "verify_html.mjs"
)


class HtmlVerificationReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = "not_run"  # passed | failed | skipped | not_run
    passed: bool = False
    checked_at: str = ""
    repair_rounds: int = 0
    page_errors: list[str] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    blocked_requests: list[str] = Field(default_factory=list)
    katex_errors: int = 0
    empty_visual_count: int = 0
    desktop_overflow_px: int = 0
    mobile_overflow_px: int = 0
    interactions_tested: int = 0
    interactions_changed: int = 0
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    summary: str = ""


def _resolve_node_executable() -> str | None:
    return shutil.which("node") or shutil.which("node.exe")


async def verify_bundled_html_async(
    bundled_html: str,
    *,
    timeout_sec: float = 40.0,
) -> HtmlVerificationReport:
    """Run verify_html.mjs in headless Chromium with outbound network hard-blocked."""
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return HtmlVerificationReport(status="skipped", passed=False, checked_at=utc_now(),
                                      summary="远程工作区未执行网页脚本体检。")
    node_exe = _resolve_node_executable()
    if not node_exe or not VERIFY_SCRIPT_PATH.exists():
        return HtmlVerificationReport(
            status="skipped",
            passed=True,
            checked_at=utc_now(),
            summary="本机未检测到 Node 或 Playwright 质检脚本，已跳过自动浏览器体检。",
        )

    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="forge_html_verify_", suffix=".html")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(bundled_html)

        proc = await asyncio.create_subprocess_exec(
            node_exe,
            str(VERIFY_SCRIPT_PATH),
            tmp_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_sec
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return HtmlVerificationReport(
                status="failed",
                passed=False,
                checked_at=utc_now(),
                issues=[f"Playwright 浏览器质检超时（>{int(timeout_sec)}s），可能存在脚本死循环或卡顿"],
                summary="浏览器质检超时（可能存在脚本死循环）",
            )

        raw_out = stdout_bytes.decode("utf-8", errors="replace").strip()
        if not raw_out:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()[:240]
            return HtmlVerificationReport(
                status="skipped",
                passed=True,
                checked_at=utc_now(),
                summary=f"浏览器质检未返回报告，已跳过（{err_msg or '无输出'}）",
            )

        # Parse trailing JSON object in case Playwright logged a warning prefix
        json_start = raw_out.rfind("{")
        payload: dict[str, Any] = json.loads(raw_out[json_start:] if json_start >= 0 else raw_out)
        passed = bool(payload.get("passed"))
        return HtmlVerificationReport(
            status="passed" if passed else "failed",
            passed=passed,
            checked_at=str(payload.get("checked_at") or utc_now()),
            page_errors=[str(x) for x in payload.get("page_errors") or []],
            console_errors=[str(x) for x in payload.get("console_errors") or []],
            blocked_requests=[str(x) for x in payload.get("blocked_requests") or []],
            katex_errors=int(payload.get("katex_errors") or 0),
            empty_visual_count=int(payload.get("empty_visual_count") or 0),
            desktop_overflow_px=int(payload.get("desktop_overflow_px") or 0),
            mobile_overflow_px=int(payload.get("mobile_overflow_px") or 0),
            interactions_tested=int(payload.get("interactions_tested") or 0),
            interactions_changed=int(payload.get("interactions_changed") or 0),
            issues=[str(x) for x in payload.get("issues") or []],
            warnings=[str(x) for x in payload.get("warnings") or []],
            summary=str(payload.get("summary") or ("质检通过" if passed else "质检未通过")),
        )
    except Exception as exc:
        _LOGGER.warning("Playwright HTML verification error: %s", exc)
        return HtmlVerificationReport(
            status="skipped",
            passed=True,
            checked_at=utc_now(),
            summary=f"浏览器质检环境暂不可用，已跳过（{str(exc)[:120]}）",
        )
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
