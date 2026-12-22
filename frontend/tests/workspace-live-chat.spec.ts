import { citationButton } from "./citation-test-utils"
import { randomUUID } from "node:crypto"
import { spawn, type ChildProcess } from "node:child_process"
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs"
import net from "node:net"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type APIRequestContext, type Browser, type Page } from "@playwright/test"

const REPO_ROOT = fileURLToPath(new URL("../..", import.meta.url))

async function waitForIndex(request: APIRequestContext, sourcesUrl: string, sourceId: string) {
  await expect.poll(async () => {
    const response = await request.get(sourcesUrl)
    expect(response.ok()).toBe(true)
    const sources: { id: string; index_status: string }[] = await response.json()
    return sources.find((source) => source.id === sourceId)?.index_status
  }).toBe("ready")
}

function resolvePythonExecutable(): string {
  const fromEnv = process.env.EXAMNOTEBOOK_TEST_PYTHON?.trim()
  if (fromEnv && existsSync(fromEnv)) {
    return fromEnv
  }
  const localVenv = join(REPO_ROOT, ".venv", "Scripts", "python.exe")
  if (existsSync(localVenv)) {
    return localVenv
  }
  return "python"
}

function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once("error", reject)
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address()
      if (!addr || typeof addr === "string") {
        server.close()
        reject(new Error("Failed to allocate free loopback port"))
        return
      }
      const { port } = addr
      server.close((err) => (err ? reject(err) : resolve(port)))
    })
  })
}

async function buildSyntheticPdf(
  browser: Browser,
  title: string,
  pages: string[],
): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 520, height: 360 } })
  const html = pages
    .map((body, index) => {
      const pageBreak = index === 0 ? "" : ' style="break-before: page"'
      return `<section${pageBreak}><h1>${title} - 第 ${index + 1} 页</h1><p>${body}</p></section>`
    })
    .join("")
  await fixture.setContent(html)
  const buffer = await fixture.pdf({ format: "A4" })
  await fixture.close()
  return buffer
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

interface SimulatedLiveServer {
  baseURL: string
  firstCitation: () => string
  stop: () => Promise<void>
}

const SIMULATED_UPSTREAM_RUNNER = String.raw`
import asyncio, json, os, re, socket, sys, time
from pathlib import Path
import httpx, uvicorn
from backend import app as backend_app, subscription
from backend.workspace.knowledge import provider as knowledge_provider

_orig_connect = socket.socket.connect
def _guarded_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else None
    if host in ("127.0.0.1", "::1", None):
        return _orig_connect(sock, address)
    raise RuntimeError(f"Blocked non-loopback connect: {address!r}")
socket.socket.connect = _guarded_connect

subscription.grant = lambda: {
    "access_token": "e2e-synthetic-grant-token",
    "expires_at": time.time() + 3600,
    "sub": "e2e-synthetic-user",
}

rate_limit_failed_once = False
format_version = sys.argv[2]

def citation_for(text, term):
    # Whole-source evidence follows source order, not necessarily relevance order.
    blocks = re.split(r"\n\[(S\d+)\]\r?\n", text)
    matches = [cid for cid, block in zip(blocks[1::2], blocks[2::2]) if term in block]
    assert matches, f"Missing evidence for {term}"
    return matches[0]

def sse_completed(parts):
    if format_version == "v3":
        payload = json.dumps({"blocks": [{"kind": "markdown", "basis": None, **part} for part in parts]}, ensure_ascii=False)
    else:
        payload = "\n\n".join(p["markdown"] + "\n\n" + "".join(f"[{c}]" for c in p["citation_ids"]) for p in parts)
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp_e2e",
            "status": "completed",
            "model": "gpt-5-mini-sim",
            "output": [
                {"type": "reasoning", "id": "rs_e2e", "summary": []},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": payload}],
                },
            ],
            "usage": {"input_tokens": 110, "output_tokens": 55},
        },
    }
    return (
        "event: response.completed\n"
        f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")

class SlowAbortableStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'event: response.created\ndata: {"type":"response.created"}\n\n'
        await asyncio.sleep(6.0)
        yield sse_completed([{"origin": "general", "markdown": "延迟结果", "citation_ids": []}])

    async def aclose(self):
        return None

def mock_handler(request: httpx.Request) -> httpx.Response:
    global rate_limit_failed_once
    if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
        return httpx.Response(
            200,
            json={
                "models": [
                    {"slug": "internal-hidden", "visibility": "hide"},
                    {"slug": "gpt-5-mini-sim", "visibility": "list"},
                ]
            },
        )
    if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "gpt-5-mini-sim"
        assert body["tools"] == []
        assert body["store"] is False
        assert body["stream"] is True
        if format_version == "v3":
            assert body["text"]["format"]["strict"] is True
        else:
            assert not body.get("text", {}).get("format", {}).get("name")
        raw_dump = json.dumps(body, ensure_ascii=False)
        inputs = body["input"]
        last_text = inputs[-1]["content"]
        if "触发限额重试" in last_text or "慢速停止测试" in last_text:
            assert "fillna" not in raw_dump and "pd.concat" not in raw_dump
        if format_version == "v3" or "触发限额重试" in last_text or "慢速停止测试" in last_text:
            assert "数据清洗.pdf" not in raw_dump
            assert "表格处理.md" not in raw_dump
        elif "按列合并怎么写" in last_text:
            assert "本轮已选资料档案袋（共 1 份资料" in last_text
            assert "表格处理.md" in last_text
            assert "数据清洗.pdf" not in raw_dump
            assert "fillna" not in raw_dump
        else:
            assert "本轮已选资料档案袋（共 2 份资料" in last_text
            assert "数据清洗.pdf" in last_text and "表格处理.md" in last_text

        if "慢速停止测试" in last_text:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=SlowAbortableStream(),
            )

        if "触发限额重试" in last_text:
            if not rate_limit_failed_once:
                rate_limit_failed_once = True
                return httpx.Response(429, text="RAW_SECRET_RATE_LIMIT_BODY")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    [
                        {
                            "origin": "general",
                            "markdown": "重试成功：当前回答来自订阅通道，未发生静默降级。",
                            "citation_ids": [],
                        }
                    ]
                ),
            )

        if "它具体怎么用" in last_text:
            # Must carry Turn 1 proven-scope context (user + assistant + current user = 3)
            # and fresh retrieval evidence for fillna.
            assert len(inputs) == 3, f"Expected 3 input items for follow-up, got {len(inputs)}"
            assert "缺失值填补" in inputs[0]["content"]
            assert "[S1]" in last_text and "fillna" in last_text
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    [
                        {
                            "origin": "course",
                            "markdown": (
                                "承接上一轮问题，使用中位数填补缺失值可写成：\n\n"
                                "\x60\x60\x60python\n"
                                "df['score'] = df['score'].fillna(df['score'].median())\n"
                                "\x60\x60\x60"
                            ),
                            "citation_ids": [citation_for(last_text, "fillna")],
                        }
                    ]
                ),
            )

        if "按列合并怎么写" in last_text:
            # Scope changed from [pdf, md] to [md] -> prior context MUST be discarded!
            assert len(inputs) == 1, f"Expected 1 input item after scope change, got {len(inputs)}"
            assert "[S1]" in last_text and "concat" in last_text
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    [
                        {
                            "origin": "course",
                            "markdown": "范围切换后仅依据表格资料：使用 \x60pd.concat([df1, df2], axis=1)\x60 按列横向合并。",
                            "citation_ids": ["S1"],
                        }
                    ]
                ),
            )

        if "缺失值填补用什么函数" in last_text:
            assert len(inputs) == 1
            assert "[S1]" in last_text and "fillna" in last_text
            pdf_id = citation_for(last_text, "fillna")
            Path(sys.argv[3]).write_text(pdf_id, encoding="ascii")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    [
                        {
                            "origin": "course",
                            "markdown": (
                                "课程资料说明：缺失值填补可使用 \x60fillna()\x60 函数，常用均值或中位数。\n\n"
                                "**结论：**先核对数据，再按情形选择填补方式。\n\n"
                                "| 填补方式 | 适用条件 | 计算表达式 | 实施前核对项目 |\n"
                                "| --- | --- | ---: | --- |\n"
                                "| 中位数 | 存在少量异常数据时 | $|x-m|$ | 检查异常值与缺失比例 |\n"
                                "| 均值 | 数据分布接近对称时 | $\\bar{x}$ | 检查样本数量和测量单位 |\n\n"
                                "> 先保留原始数据，再处理缺失记录。\n\n"
                                "- [x] 确认字段\n"
                                "- [ ] 复核分布"
                            ),
                            "citation_ids": [pdf_id],
                        }
                    ]
                ),
            )

        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_completed(
                [{"origin": "general", "markdown": "默认模拟回答", "citation_ids": []}]
            ),
        )
    return httpx.Response(404)

knowledge_provider.DEFAULT_RESPONSES_TRANSPORT = httpx.MockTransport(mock_handler)
port = int(sys.argv[1])
uvicorn.run(backend_app.app, host="127.0.0.1", port=port, log_level="warning")
`

async function startSimulatedLiveServer(format: "v3" | "v4"): Promise<SimulatedLiveServer> {
  const port = await getFreePort()
  const sandbox = mkdtempSync(join(tmpdir(), "examnotebook-live-e2e-"))
  const python = resolvePythonExecutable()
  const baseURL = `http://127.0.0.1:${port}`

  const stderrLines: string[] = []
  const proc: ChildProcess = spawn(
    python,
    ["-c", SIMULATED_UPSTREAM_RUNNER, String(port), format, join(sandbox, "first-citation")],
    {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        EXAMNOTEBOOK_WORKSPACE_RESPONSES: "1",
        EXAMNOTEBOOK_DISABLE_EMBEDDINGS: "1",
        LOCALAPPDATA: join(sandbox, "app-data"),
        EXAMNOTEBOOK_CONFIG_DIR: join(sandbox, "workspace-config"),
        EXAMNOTEBOOK_DATA_DIR: join(sandbox, "workspace-data"),
        EXAMNOTEBOOK_MAX_UPLOAD_MIB: "",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  )
  proc.stderr?.on("data", (chunk: Buffer) => {
    stderrLines.push(chunk.toString("utf-8"))
  })

  const deadline = Date.now() + 20_000
  let ready = false
  while (Date.now() < deadline) {
    if (proc.exitCode !== null) {
      throw new Error(
        `Simulated live server exited early (${proc.exitCode}): ${stderrLines.join("")}`,
      )
    }
    try {
      const res = await fetch(`${baseURL}/api/v1/knowledge/provider`)
      if (res.ok) {
        const body = (await res.json()) as { responses_available?: boolean }
        if (body.responses_available === true) {
          ready = true
          break
        }
      }
    } catch {
      // Server still booting
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  if (!ready) {
    proc.kill()
    rmSync(sandbox, { recursive: true, force: true, maxRetries: 2 })
    throw new Error(
      `Timed out waiting for simulated live server: ${stderrLines.join("")}`,
    )
  }

  return {
    baseURL,
    firstCitation: () => readFileSync(join(sandbox, "first-citation"), "ascii"),
    stop: async () => {
      if (proc.exitCode === null) {
        proc.kill()
        await new Promise<void>((resolve) => {
          const timer = setTimeout(resolve, 3000)
          proc.once("exit", () => {
            clearTimeout(timer)
            resolve()
          })
        })
      }
      rmSync(sandbox, { recursive: true, force: true, maxRetries: 3 })
    },
  }
}

test.describe("Phase 2 第二轮：真实文本对话、多轮上下文与摘录排版", () => {
  test("默认关闭真实通道且离线正文摘录使用工作台正文字体、真正代码块保持等宽（桌面与窄屏）", async ({
    page,
    request,
  }, testInfo) => {
    const origin = testInfo.project.use.baseURL!
    const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }

    // 1. Default backend has responses_available=false and visual_review_available=false without hitting upstream
    const capRes = await request.get("/api/v1/knowledge/provider")
    expect(capRes.status()).toBe(200)
    expect(await capRes.json()).toEqual({
      default_provider: "offline",
      responses_available: false,
      visual_review_available: false,
      hub_available: false,
      hub_vision_available: false,
      responses_visual_review_available: false,
      attachment_chat_backup: null,
      attachment_vision_helper: null,
    })

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "摘录字体排版测试" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    const convRes = await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
      headers,
      data: { title: "离线摘录与代码对照" },
    })
    expect(convRes.status()).toBe(201)
    const conv = await convRes.json()

    const txtContent = [
      "第一行：缺失值填补可使用 fillna 并在中文正文里保留清晰换行。",
      "第二行：# 井号与 <script>alert(1)</script> 必须按字面文本显示。",
    ].join("\r\n")
    const uploadRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "excerpt-typography.txt",
          mimeType: "text/plain",
          buffer: Buffer.from(txtContent, "utf-8"),
        },
      },
    })
    expect(uploadRes.status()).toBe(201)
    const src = await uploadRes.json()

    await waitForIndex(request, `/api/v1/notebooks/${nb.id}/sources`, src.id)

    // The UI retired offline sending. Exercise the legacy endpoint and load
    // the resulting real persisted excerpt alongside the older fixture.
    const offline = await request.post(`/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`, {
      headers,
      data: {
        run_id: randomUUID(), question: "缺失值填补怎么处理？", provider: "offline",
        mode: "sources_only", selected_source_ids: [src.id],
      },
    })
    expect(offline.ok()).toBeTruthy()
    expect(await offline.text()).toContain("event: completed")

    // Overlay one saved message pair (an older saved v2 offline excerpt + a responses message
    // containing BOTH a true python code block AND a non-offline ```text fenced block)
    // while keeping the real offline turn live against the backend!
    const syntheticHistory = [
      {
        id: "saved-v2-u-1",
        conversation_id: conv.id,
        position: 10,
        role: "user",
        content_json: { text: "旧版离线保存摘录对比" },
        created_at: "2026-11-25T09:00:00Z",
        status: "complete",
      },
      {
        id: "saved-v2-a-1",
        conversation_id: conv.id,
        position: 11,
        role: "assistant",
        content_json: {
          schema_version: 2,
          mode: "sources_only",
          provider: "offline",
          parts: [
            {
              origin: "course",
              markdown:
                "```text\n旧版保存摘录第一行\n旧版保存摘录第二行：# 不应解析为标题\n```",
              citation_ids: ["S1"],
            },
          ],
          citations: [
            {
              citation_id: "S1",
              source_id: src.id,
              source_version: 1,
              index_version: 1,
              filename: "excerpt-typography.txt",
              locator: { kind: "text", line_start: 1, line_end: 2 },
              excerpt: "旧版保存摘录第一行\n旧版保存摘录第二行：# 不应解析为标题",
              origin: "course",
            },
          ],
        },
        created_at: "2026-11-25T09:00:02Z",
        status: "complete",
      },
      {
        id: "saved-v2-u-2",
        conversation_id: conv.id,
        position: 12,
        role: "user",
        content_json: { text: "展示真正代码块与普通围栏块" },
        created_at: "2026-11-25T09:05:00Z",
        status: "complete",
      },
      {
        id: "saved-v2-a-2",
        conversation_id: conv.id,
        position: 13,
        role: "assistant",
        content_json: {
          schema_version: 2,
          mode: "free",
          provider: "responses",
          parts: [
            {
              origin: "general",
              markdown:
                "示例代码应保留等宽字体：\n\n```python\ndf['x'] = df['x'].fillna(0)\n```\n\n普通回答里的 text 围栏也不应被全局改写：\n\n```text\nmonospace_log_line = 42\n```",
              citation_ids: [],
            },
          ],
          citations: [],
        },
        created_at: "2026-11-25T09:05:02Z",
        status: "complete",
      },
    ]

    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/messages`,
      async (route) => {
        const realRes = await route.fetch()
        const realList = (await realRes.json()) as Array<Record<string, unknown>>
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([...realList, ...syntheticHistory]),
        })
      },
    )

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "摘录字体排版测试")
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page
      .getByTestId("left-conversations-drawer")
      .getByRole("button", { name: /离线摘录与代码对照/ })
      .click()

    const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
    await expect(thread.getByTestId("composer-model-trigger")).toHaveAttribute("title", "切换模型厂商或订阅回答，选择模型与推理强度")
    await expect(thread.getByTestId("composer-model-trigger")).toContainText("未配置模型")
    await thread.getByTestId("composer-tools-trigger").click()
    await expect(thread.getByText(/请先配置可用模型/)).toBeVisible()
    await expect(thread.getByText(/当前为本地离线演示/)).toHaveCount(0)
    await thread.getByRole("button", { name: "关闭工具箱" }).click()
    await thread.getByTestId("composer-model-trigger").click()
    const providerGroup = thread.getByRole("radiogroup", { name: "回答通道" })
    await expect(
      providerGroup.getByRole("radio", { name: "离线演示" }),
    ).toHaveCount(0)
    await expect(providerGroup.getByRole("radio", { name: "模型厂商" })).toBeDisabled()
    await expect(
      providerGroup.getByRole("radio", { name: "订阅回答" }),
    ).toBeDisabled()

    await thread.getByRole("button", { name: "关闭模型菜单" }).click()
    await thread.getByTestId("composer-sources-trigger").click()
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("checkbox", { name: /excerpt-typography\.txt/ }).check()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await thread.getByLabel("输入课程问题").fill("缺失值填补怎么处理？")
    await thread.getByRole("button", { name: "发送", exact: true }).click()

    await expect(thread.getByText(/尚未配置可用的 AI 模型/)).toBeVisible()
    await expect(thread.getByLabel("输入课程问题")).toHaveValue("缺失值填补怎么处理？")

    // Wait for real offline excerpt to render alongside saved v2 offline excerpt
    const plainExcerpts = thread.locator('[data-excerpt-display="plain"]')
    await expect(plainExcerpts).toHaveCount(2)
    await expect(plainExcerpts.nth(0)).toContainText(
      "第二行：# 井号与 <script>alert(1)</script> 必须按字面文本显示。",
    )
    await expect(plainExcerpts.nth(1)).toContainText(
      "旧版保存摘录第二行：# 不应解析为标题",
    )

    // Verify typography: offline excerpts use workspace body font & preserve line breaks & literal text,
    // while true fenced python code AND non-offline text fenced block stay monospace!
    const typographyCheck = await thread.evaluate((root) => {
      const bodyFont = getComputedStyle(root).fontFamily
      const excerpts = Array.from(
        root.querySelectorAll<HTMLElement>('[data-excerpt-display="plain"]'),
      )
      const pres = Array.from(
        root.querySelectorAll<HTMLElement>(".sn-journal-message-markdown pre"),
      )
      const preCodes = Array.from(
        root.querySelectorAll<HTMLElement>(".sn-journal-message-markdown pre code"),
      )
      return {
        bodyFont,
        excerptFonts: excerpts.map((el) => getComputedStyle(el).fontFamily),
        excerptWhiteSpaces: excerpts.map((el) => getComputedStyle(el).whiteSpace),
        excerptHeadingCount: excerpts.reduce(
          (sum, el) => sum + el.querySelectorAll("h1,h2,script").length,
          0,
        ),
        preCount: pres.length,
        preFonts: pres.map((el) => getComputedStyle(el).fontFamily),
        preCodeFonts: preCodes.map((el) => getComputedStyle(el).fontFamily),
      }
    })

    expect(typographyCheck.excerptHeadingCount).toBe(0)
    for (const font of typographyCheck.excerptFonts) {
      expect(font).toBe(typographyCheck.bodyFont)
      expect(font.toLowerCase()).not.toContain("mono")
      expect(font.toLowerCase()).not.toContain("consolas")
    }
    for (const ws of typographyCheck.excerptWhiteSpaces) {
      expect(ws).toBe("pre-wrap")
    }
    // Both the python block and the non-offline ```text block remain monospace!
    expect(typographyCheck.preCount).toBe(2)
    for (const font of [...typographyCheck.preFonts, ...typographyCheck.preCodeFonts]) {
      expect(font.toLowerCase()).toMatch(/mono|consolas/)
    }

    await page.screenshot({
      path: testInfo.outputPath("typography-desktop.png"),
      animations: "disabled",
    })

    // Narrow mobile viewports (390x844 and 320x568): clean wrapping, no horizontal overflow
    for (const [width, height] of [
      [390, 844],
      [320, 568],
    ]) {
      await page.setViewportSize({ width, height })
      await expect
        .poll(() =>
          page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
          ),
        )
        .toBe(true)
      const layoutCheck = await thread.evaluate((root) => {
        const toolbar = root.querySelector<HTMLElement>(".sn-journal-toolbar")!
        const wrap = root.querySelector<HTMLElement>(".sn-journal-messages-wrap")!
        const excerpt = root.querySelector<HTMLElement>('[data-excerpt-display="plain"]')!
        const excerptRect = excerpt.getBoundingClientRect()
        return {
          toolbarClearOfMessages:
            toolbar.getBoundingClientRect().bottom <= wrap.getBoundingClientRect().top + 1,
          excerptFits:
            excerptRect.left >= 0 && excerptRect.right <= window.innerWidth + 1,
        }
      })
      expect(layoutCheck.toolbarClearOfMessages).toBe(true)
      expect(layoutCheck.excerptFits).toBe(true)
      if (width === 390) {
        await page.screenshot({
          path: testInfo.outputPath("typography-mobile.png"),
          animations: "disabled",
        })
      }
    }
  })

  for (const format of ["v3", "v4"] as const) {
    test(`${format} 模拟订阅问答、连续追问、切换资料、引用、限额重试、停止与刷新恢复`, async ({
      browser,
    }, testInfo) => {
      const liveServer = await startSimulatedLiveServer(format)
      const context = await browser.newContext({ baseURL: liveServer.baseURL })
      const page = await context.newPage()

      try {
        const origin = liveServer.baseURL
        const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }

        // Block every non-loopback request in Chromium too
        await page.route("**/*", (route) => {
          const url = new URL(route.request().url())
          return url.origin === origin ? route.continue() : route.abort()
        })

        // Seed synthetic course + indexed PDF & Markdown via real API
        const nbRes = await context.request.post(`${origin}/api/v1/notebooks`, {
          headers,
          data: { title: "真实文本对话联调课" },
        })
        expect(nbRes.status()).toBe(201)
        const nb = await nbRes.json()

        const convRes = await context.request.post(
          `${origin}/api/v1/notebooks/${nb.id}/conversations`,
          { headers, data: { title: "多轮订阅问答" } },
        )
        expect(convRes.status()).toBe(201)
        const conv = await convRes.json()

        const pdfBuffer = await buildSyntheticPdf(browser, "数据清洗", [
          "缺失值填补可使用 fillna() 函数，常用均值或中位数填补空单元格。",
          "整行缺失比例过高时使用 dropna() 删除缺失行。",
        ])
        const mdBuffer = Buffer.from(
          [
            "# 表格处理",
            "",
            "## 按列合并",
            "使用 pd.concat([df1, df2], axis=1) 可按列横向合并表格。",
            "合并前建议检查索引对齐情况。",
          ].join("\r\n") + "\r\n",
          "utf-8",
        )

        for (const file of [
          { name: "数据清洗.pdf", mimeType: "application/pdf", buffer: pdfBuffer },
          { name: "表格处理.md", mimeType: "text/markdown", buffer: mdBuffer },
        ]) {
          const up = await context.request.post(
            `${origin}/api/v1/notebooks/${nb.id}/sources`,
            { headers, multipart: { file } },
          )
          expect(up.status()).toBe(201)
          const src = await up.json()
          await waitForIndex(context.request, `${origin}/api/v1/notebooks/${nb.id}/sources`, src.id)
        }

        await page.setViewportSize({ width: 1440, height: 900 })
        await page.goto("/")
        await selectCourse(page, "真实文本对话联调课")
        await page.getByRole("tab", { name: /^对话/ }).click()
        await page
          .getByTestId("left-conversations-drawer")
          .getByRole("button", { name: /多轮订阅问答/ })
          .click()

        const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
        await thread.getByTestId("composer-model-trigger").click()
        const providerGroup = thread.getByRole("radiogroup", { name: "回答通道" })
        const offlineRadio = providerGroup.getByRole("radio", { name: "离线演示" })
        const liveRadio = providerGroup.getByRole("radio", { name: "订阅回答" })

        await expect(offlineRadio).toHaveCount(0)
        await expect(providerGroup.getByRole("radio", { name: "模型厂商" })).toBeDisabled()
        await expect(liveRadio).toBeEnabled()
        await liveRadio.click()
        await expect(liveRadio).toHaveAttribute("aria-checked", "true")

        await thread.getByRole("button", { name: "关闭模型菜单" }).click()
        // V4 runs unchanged. The compatibility pass uses the same intents with a V3 response request.
        await page.route("**/turns", async route => {
          const current = route.request().postDataJSON()
          expect(current.response_format).toBe("v4")
          expect(current.provider).toBe("responses")
          if (format === "v4") return route.continue()
          await route.continue({ postData: JSON.stringify({ ...current, response_format: "v3" }) })
        })
        await thread.getByTestId("composer-sources-trigger").click()
        const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
        await picker.getByLabel(/数据清洗\.pdf/).check()
        await picker.getByLabel(/表格处理\.md/).check()
        const disclosure = picker.getByText(/所选文件名和相关内容/)
        await expect(disclosure).toBeVisible()
        if (format === "v4") {
          await page.setViewportSize({ width: 390, height: 844 })
          await expect(disclosure).toBeInViewport({ ratio: 1 })
          await expect(picker.getByRole("checkbox", { name: /表格处理/ })).toBeInViewport()
          await page.screenshot({ path: testInfo.outputPath("source-disclosure.png"), animations: "disabled" })
          await page.setViewportSize({ width: 1440, height: 900 })
        }
        await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()

        const input = thread.getByLabel("输入课程问题")
        const sendBtn = thread.getByRole("button", { name: "发送", exact: true })

        // 1. Initial question -> cited PDF page 1 + 订阅回答 badge
        await input.fill("缺失值填补用什么函数？")
        await sendBtn.click()
        await expect(thread).toContainText("缺失值填补可使用")
        const tableRegion = thread.getByRole("region", { name: "表格", exact: true })
        const table = tableRegion.getByRole("table")
        await expect(table.getByRole("columnheader", { name: "计算表达式" })).toBeVisible()
        await expect(table.getByRole("columnheader", { name: "计算表达式" })).toHaveCSS("text-align", "right")
        await expect(tableRegion).toHaveCSS("border-top-width", "1px")
        await expect(table.locator('[data-math-rendered="katex"]')).toHaveCount(2)
        await expect(thread.locator("strong").filter({ hasText: /^结论$/ })).toBeVisible()
        await expect(thread).not.toContainText("**结论：**")
        await expect(thread.getByRole("checkbox").filter({ visible: true })).toHaveCount(2)
        await expect(thread.getByRole("checkbox").first()).toBeChecked()
        await expect(thread.getByRole("checkbox").last()).toBeDisabled()
        await expect(thread.locator("blockquote").filter({ hasText: "先保留原始数据" })).toHaveCSS("border-inline-start-width", "2px")
        await tableRegion.scrollIntoViewIfNeeded()
        await page.screenshot({ path: testInfo.outputPath("rich-answer-desktop.png"), animations: "disabled" })
        const pdfId = liveServer.firstCitation()
        expect(pdfId).toMatch(/^S[1-9]\d*$/)
        const pdfCite = await citationButton(thread, new RegExp("^定位引用 " + pdfId + "：数据清洗\\.pdf 第 1 页$"))
        await expect(pdfCite).toBeVisible()
        if(format==="v4"){
          await page.setViewportSize({width:390,height:844})
          await pdfCite.click()
          const excerpt=page.getByRole("dialog",{name:"引用原文"})
          await expect(excerpt).toContainText("数据清洗.pdf")
          await page.screenshot({path:testInfo.outputPath("citation-390.png")})
          await excerpt.getByText("定位原件").click()
          await page.getByRole("button",{name:"文字重排"}).click()
          await expect(page.locator(".fusion-pdf-text")).toContainText("fillna")
          await page.getByRole("button",{name:"回到原页"}).click()
          await page.setViewportSize({width:1440,height:900})
        } else await pdfCite.click({ timeout: 5000 })
        await expect(page.getByLabel("数据清洗.pdf 第 1 页", { exact: true })).toBeVisible()

        // 2. Real follow-up wording ("它具体怎么用？") on same source set -> reuses Turn 1 context + fresh retrieval + monospace code block!
        await page.getByRole("tab", { name: "多轮订阅问答", exact: true }).click()
        await input.fill("它具体怎么用？")
        await sendBtn.click()
        await expect(thread).toContainText("承接上一轮问题")
        const gaps = await thread.locator(".sn-journal-messages > .sn-journal-message").evaluateAll((items) => {
          const [question, answer, nextQuestion] = items.map((item) => item.getBoundingClientRect())
          return {
            sameTurn: answer.top - question.bottom,
            betweenTurns: nextQuestion.top - answer.bottom,
          }
        })
        expect(gaps.betweenTurns).toBeGreaterThan(gaps.sameTurn + 7)
        const codeBlock = thread.locator("pre code").filter({ hasText: "df['score']" })
        await expect(codeBlock).toContainText("df['score'].fillna")
        const codeFont = await codeBlock.evaluate((el) => getComputedStyle(el).fontFamily)
        expect(codeFont.toLowerCase()).toMatch(/mono|consolas/)

        // 3. Change source scope (remove 数据清洗.pdf, keep only 表格处理.md) -> discards old context & cites Markdown line!
        await thread.getByRole("button", { name: "移除资料 数据清洗.pdf" }).click()
        await input.fill("按列合并怎么写？")
        await sendBtn.click()
        await expect(thread).toContainText("范围切换后仅依据表格资料")
        const mdCite = await citationButton(thread, /定位引用 S1：表格处理\.md 第 \d+–\d+ 行/)
        await expect(mdCite).toBeVisible()
        await mdCite.click()
        await expect(page.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()
        await page.getByRole("button", { name: "原文行", exact: true }).click()
        await expect(page.getByRole("list", { name: "原文行视图" })).toBeVisible()
        await expect(page.getByRole("list", { name: "原文行视图" })).toContainText(
          "pd.concat([df1, df2], axis=1)",
        )

        // 4. Rate limit error -> sanitized message, NO silent downgrade to offline, Retry succeeds on 订阅回答!
        await page.getByRole("tab", { name: "多轮订阅问答", exact: true }).click()
        await thread.getByTestId("composer-sources-trigger").click()
        await picker.getByRole("radio", { name: "自由问答" }).click()
        await expect(disclosure).toHaveCount(0)
        await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
        await input.fill("触发限额重试")
        await sendBtn.click()
        const statusBar = thread.getByTestId("turn-live-status")
        await expect(statusBar).toContainText("用量限制")
        await expect(statusBar).not.toContainText("RAW_SECRET_RATE_LIMIT_BODY")
        await thread.getByTestId("composer-model-trigger").click()
        await expect(
          thread.getByRole("radiogroup", { name: "回答通道" }).getByRole("radio", { name: "订阅回答" }),
        ).toHaveAttribute("aria-checked", "true")
        await thread.getByRole("button", { name: "关闭模型菜单" }).click()
        await expect(input).toHaveValue("触发限额重试")
        await statusBar.getByRole("button", { name: "重试", exact: true }).click()
        await expect(thread).toContainText("重试成功：当前回答来自订阅通道，未发生静默降级。")

        // 5. Stop/cancel mid-flight -> cancels cleanly, does not persist cancelled question
        await input.fill("慢速停止测试")
        await sendBtn.click()
        await expect(statusBar).toBeVisible()
        await thread.getByRole("button", { name: "停止", exact: true }).click()
        await expect(statusBar).toContainText("已停止本次回答")

        await page.screenshot({
          path: testInfo.outputPath("live-chat-desktop.png"),
          animations: "disabled",
        })

        // 6. Pin conversation and reload browser -> full history restores cleanly from SQLite
        await page.getByRole("tab", { name: "多轮订阅问答" }).dblclick()
        await page.reload()
        await selectCourse(page, "真实文本对话联调课")
        await expect(thread).toContainText("承接上一轮问题")
        await expect(thread).toContainText("范围切换后仅依据表格资料")
        await expect(thread).toContainText("重试成功：当前回答来自订阅通道")
        await expect(thread.locator(".sn-journal-messages-wrap")).not.toContainText("慢速停止测试")
        await expect(input).toHaveValue("慢速停止测试")

        // 7. Narrow viewport check
        await page.setViewportSize({ width: 390, height: 844 })
        await page.getByTestId("composer-attach-trigger").click()
        await page.getByRole("button", { name: "更多对话操作" }).click()
        await page.getByText("显示或收起工作区标签").click()
        await page.locator(".sn-settings-trigger").click()
        await page.locator(".sn-settings-nav-btn").filter({hasText:"外观"}).click()
        await page.getByRole("button", { name: "深色", exact: true }).click()
        await page.getByRole("button", { name: "关闭设置", exact: true }).click()
        await tableRegion.scrollIntoViewIfNeeded()
        await expect.poll(() => tableRegion.evaluate((e) => {
          e.scrollLeft = 100
          return e.scrollLeft > 0 && e.getBoundingClientRect().right <= window.innerWidth
        })).toBe(true)
        await tableRegion.evaluate((e) => { e.scrollLeft = 0 })
        await expect
          .poll(() =>
            page.evaluate(
              () => document.documentElement.scrollWidth <= window.innerWidth,
            ),
          )
          .toBe(true)
        await page.screenshot({
          path: testInfo.outputPath("rich-answer-dark-mobile.png"),
          animations: "disabled",
        })
      } finally {
        try {
          await context.close()
        } finally {
          await liveServer.stop()
        }
      }
    })
  }
})
