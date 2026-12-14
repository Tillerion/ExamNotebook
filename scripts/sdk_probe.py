"""Inspect actual SDK requests in a private, local capture sink; never return a model answer."""

import asyncio
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox

from backend.messages import ProbeAnswer

PROMPT = "用两句中文说明供需市场如何达到均衡，给出一般形式的均衡价格 LaTeX 公式。"
DISABLED = (
    "shell_tool",
    "unified_exec",
    "apply_patch_freeform",
    "view_image",
    "web_search",
    "multi_agent",
    "multi_agent_v2",
    "apps",
    "plugins",
    "code_mode",
    "tool_search",
    "image_generation",
    "browser_use",
    "memory_tool",
)


def config(root, base_url, model_provider="isolation_probe"):
    work, home = root / "work", root / "codex"
    work.mkdir()
    home.mkdir()
    settings = {
        "model_provider": model_provider,
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        "shell_environment_policy.inherit": "none",
        "features.skip_host_skill_discovery": True,
        **{f"features.{flag}": False for flag in DISABLED},
        f"model_providers.{model_provider}.name": "ExamNotebook",
        f"model_providers.{model_provider}.base_url": base_url,
        f"model_providers.{model_provider}.wire_api": "responses",
        f"model_providers.{model_provider}.requires_openai_auth": False,
        f"model_providers.{model_provider}.supports_websockets": False,
        f"model_providers.{model_provider}.request_max_retries": 0,
        f"model_providers.{model_provider}.stream_max_retries": 0,
    }
    return CodexConfig(
        cwd=str(work),
        env={"CODEX_HOME": str(home)},
        client_name="ExamNotebook",
        client_title="ExamNotebook",
        client_version="0.0.1",
        config_overrides=tuple(f"{k}={json.dumps(v)}" for k, v in settings.items()),
    )


async def inspect_request(root, endpoint, incoming, observed):
    settings = config(root, endpoint)
    async with AsyncCodex(settings) as sdk:
        catalog = await sdk.models()
        if not catalog.data:
            raise RuntimeError("Empty SDK catalog")
        model = next((m for m in catalog.data if m.is_default), catalog.data[0])
        thread = await sdk.thread_start(
            cwd=str(root / "work"),
            model=model.model,
            sandbox=Sandbox.read_only,
            approval_mode=ApprovalMode.deny_all,
            base_instructions="Return only the requested explanation.",
        )
        handle = await thread.turn(
            PROMPT, output_schema=ProbeAnswer.model_json_schema()
        )
        # A local receiver holds the HTTP request open without inventing model output.
        if not await asyncio.to_thread(incoming.wait, 18):
            await handle.interrupt()
            raise RuntimeError("Local receiver did not observe an SDK request")
        pending = asyncio.create_task(handle.run())
        try:
            await asyncio.wait_for(asyncio.shield(pending), timeout=0.25)
            raise RuntimeError("Held request unexpectedly finished")
        except TimeoutError:
            observed["deadline_triggered"] = True
            await handle.interrupt()
        result = await asyncio.wait_for(pending, timeout=12)
    async with AsyncCodex(settings) as restarted:
        resumed = await restarted.thread_resume(
            thread.id,
            cwd=str(root / "work"),
            sandbox=Sandbox.read_only,
            approval_mode=ApprovalMode.deny_all,
        )
        print(
            json.dumps(
                dict(
                    catalog_count=len(catalog.data),
                    model=model.model,
                    cancelled=result.status.value,
                    resumed_after_restart=resumed.id == thread.id,
                    **observed,
                ),
                ensure_ascii=False,
            )
        )
        if (
            result.status.value != "interrupted"
            or resumed.id != thread.id
            or not observed["schema_sent"]
        ):
            raise RuntimeError("SDK lifecycle/schema mismatch")


def tool_names(tools, prefix=""):
    for tool in tools:
        name = prefix + tool.get("name", tool["type"])
        if "tools" in tool:
            yield from tool_names(tool["tools"], name + ".")
        else:
            yield name


def main():
    incoming, finish = threading.Event(), threading.Event()
    observed = {}

    class Capture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools = [t.get("name", t.get("type")) for t in data.get("tools", [])]
            extra = [x for x in data["input"] if x.get("type") == "additional_tools"]
            nested = [
                name for item in extra for name in tool_names(item.get("tools", []))
            ]
            observed.update(
                additional_tool_names=nested,
                tool_names=tools,
                schema_sent=(
                    data.get("text", {}).get("format", {}).get("schema")
                    == ProbeAnswer.model_json_schema()
                ),
                route=self.path,
                extra_tool_items=sum(
                    x.get("type") == "additional_tools" for x in data["input"]
                ),
            )
            incoming.set()
            finish.wait(35)
            self.close_connection = True

    # The SDK merges its child env with the process env. Drop development credentials and MCP hints.
    for key in tuple(os.environ):
        if key.startswith(("CODEX_", "OPENAI_", "CHATGPT_")) or key == "ACCESS_TOKEN":
            os.environ.pop(key)
    with (
        tempfile.TemporaryDirectory(prefix="study-sdk-") as directory,
        ThreadingHTTPServer(("127.0.0.1", 0), Capture) as server,
    ):
        server.daemon_threads = True
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            asyncio.run(
                asyncio.wait_for(
                    inspect_request(
                        Path(directory),
                        f"http://127.0.0.1:{server.server_port}/v1",
                        incoming,
                        observed,
                    ),
                    timeout=55,
                )
            )
        finally:
            finish.set()
            server.shutdown()


if __name__ == "__main__":
    main()
