import { startMockOpenAISseServer } from "./mock-openai-sse"
import { createHash, randomUUID } from "node:crypto"
import { citationButton } from "./citation-test-utils"
import { execFileSync, spawn, type ChildProcess } from "node:child_process"
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs"
import net from "node:net"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type APIRequestContext, type Page } from "@playwright/test"

const REPO_ROOT = fileURLToPath(new URL("../..", import.meta.url))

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

async function waitForIndex(
  request: APIRequestContext,
  sourcesUrl: string,
  sourceId: string,
) {
  await expect
    .poll(
      async () => {
        const res = await request.get(sourcesUrl)
        expect(res.ok()).toBe(true)
        const list: { id: string; index_status: string }[] = await res.json()
        return list.find((item) => item.id === sourceId)?.index_status
      },
      { timeout: 25_000 },
    )
    .toBe("ready")
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

interface VisualFixtures {
  pptx: string
  docx: string
  pptx_trend_sha256: string
  docx_arrow_sha256: string
}

function generateVisualFixtures(outDir: string): VisualFixtures {
  const python = resolvePythonExecutable()
  const stdout = execFileSync(
    python,
    ["-m", "backend.tests.fixtures.visual_review_fixtures", outDir],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      encoding: "utf-8",
    },
  )
  return JSON.parse(stdout.trim()) as VisualFixtures
}

const SIMULATED_VISUAL_RUNNER = String.raw`
import base64, hashlib, json, os, socket, sys, time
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
    "access_token": "e2e-visual-synthetic-grant",
    "expires_at": time.time() + 3600,
    "sub": "e2e-visual-user",
}

EXPECTED_TREND_SHA = os.environ["SN_E2E_TREND_SHA"]
EXPECTED_ARROW_SHA = os.environ["SN_E2E_ARROW_SHA"]
CALL_LOG_PATH = os.environ["SN_E2E_CALL_LOG"]

def record_call(entry):
    with open(CALL_LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

def sse_completed(parts, model="gpt-4.1-mini"):
    payload = "\n".join(p["markdown"] + "".join(f"[{cid}]" for cid in p["citation_ids"]) for p in parts)
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp_visual_e2e",
            "status": "completed",
            "model": model,
            "output": [
                {"type": "reasoning", "id": "rs_v", "summary": []},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": payload}],
                },
            ],
            "usage": {"input_tokens": 240, "output_tokens": 64},
        },
    }
    return (
        "event: response.completed\n"
        f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")

def mock_handler(request: httpx.Request) -> httpx.Response:
    if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
        record_call({"method": "GET", "path": "/models"})
        return httpx.Response(
            200,
            json={
                "models": [
                    {"slug": "gpt-5-mini-sim", "visibility": "list"},
                    {"slug": "gpt-4.1-mini", "visibility": "list"},
                ]
            },
        )
    if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"] == []
        assert body["store"] is False
        assert body["stream"] is True
        assert not body.get("text", {}).get("format", {}).get("name"), "V4 should use Markdown"

        last_content = body["input"][-1]["content"]
        image_shas = []
        bound_cids = []
        if isinstance(last_content, list):
            for blk in last_content:
                if blk.get("type") == "input_text" and "【附图证据 " in blk.get("text", ""):
                    bound_cids.append(blk["text"].split("【附图证据 ", 1)[1].split("】", 1)[0])
                elif blk.get("type") == "input_image":
                    url = blk["image_url"]
                    assert url.startswith("data:image/"), url[:32]
                    _, b64 = url.split(";base64,", 1)
                    image_shas.append(hashlib.sha256(base64.b64decode(b64)).hexdigest())

        record_call(
            {
                "method": "POST",
                "path": "/responses",
                "model": body["model"],
                "input_len": len(body["input"]),
                "image_shas": image_shas,
                "has_prior_visual_text": "原图折线呈明显上升趋势" in json.dumps(body["input"], ensure_ascii=False),
            }
        )

        if image_shas:
            assert body["model"] == "gpt-4.1-mini"
            cid = bound_cids[0]
            if image_shas[0] == EXPECTED_TREND_SHA:
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_completed(
                        [
                            {
                                "origin": "course",
                                "markdown": "结合视觉复核原图：季度营收原图折线呈明显上升趋势（图中未标注精确坐标数值，不额外推断具体金额）。",
                                "citation_ids": [cid],
                            }
                        ],
                        model="gpt-4.1-mini",
                    ),
                )
            if image_shas[0] == EXPECTED_ARROW_SHA:
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_completed(
                        [
                            {
                                "origin": "course",
                                "markdown": "结合视觉复核原图：风控审核箭头从左侧蓝色圆形向右指向中间琥珀色菱形，再向右指向右侧绿色方形。",
                                "citation_ids": [cid],
                            }
                        ],
                        model="gpt-4.1-mini",
                    ),
                )
            raise AssertionError(f"Unexpected image SHA: {image_shas}")

        # Ordinary text turn (visual review off): must use catalog default model and NOT see prior visual context!
        assert body["model"] == "gpt-5-mini-sim"
        assert len(body["input"]) == 1, f"Expected isolated text turn without visual context, got {len(body['input'])}"
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_completed(
                [
                    {
                        "origin": "course",
                        "markdown": "普通文本回答：第一章课程导论说明了平时作业占比与期末考试时间。",
                        "citation_ids": ["S1"],
                    }
                ],
                model="gpt-5-mini-sim",
            ),
        )
    return httpx.Response(404)

knowledge_provider.DEFAULT_RESPONSES_TRANSPORT = httpx.MockTransport(mock_handler)
port = int(sys.argv[1])
uvicorn.run(backend_app.app, host="127.0.0.1", port=port, log_level="warning")
`

interface SimulatedVisualServer {
  baseURL: string
  callLogPath: string
  stop: () => Promise<void>
}

async function startSimulatedVisualServer(
  fixtures: VisualFixtures,
): Promise<SimulatedVisualServer> {
  const port = await getFreePort()
  const sandbox = mkdtempSync(join(tmpdir(), "examnotebook-visual-e2e-"))
  const callLogPath = join(sandbox, "upstream-calls.jsonl")
  const python = resolvePythonExecutable()
  const baseURL = `http://127.0.0.1:${port}`
  const stderrLines: string[] = []

  const proc: ChildProcess = spawn(
    python,
    ["-c", SIMULATED_VISUAL_RUNNER, String(port)],
    {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        EXAMNOTEBOOK_WORKSPACE_RESPONSES: "1",
        EXAMNOTEBOOK_DISABLE_EMBEDDINGS: "1",
        EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW: "1",
        EXAMNOTEBOOK_WORKSPACE_VISION_MODEL: "gpt-4.1-mini",
        SN_E2E_TREND_SHA: fixtures.pptx_trend_sha256,
        SN_E2E_ARROW_SHA: fixtures.docx_arrow_sha256,
        SN_E2E_CALL_LOG: callLogPath,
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

  const deadline = Date.now() + 25_000
  let ready = false
  while (Date.now() < deadline) {
    if (proc.exitCode !== null) {
      throw new Error(
        `Simulated visual server exited early (${proc.exitCode}): ${stderrLines.join("")}`,
      )
    }
    try {
      const res = await fetch(`${baseURL}/api/v1/knowledge/provider`)
      if (res.ok) {
        const body = (await res.json()) as {
          responses_available?: boolean
          visual_review_available?: boolean
        }
        if (body.responses_available === true && body.visual_review_available === true) {
          ready = true
          break
        }
      }
    } catch {
      // booting
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  if (!ready) {
    proc.kill()
    rmSync(sandbox, { recursive: true, force: true, maxRetries: 2 })
    throw new Error(`Timed out waiting for simulated visual server: ${stderrLines.join("")}`)
  }

  return {
    baseURL,
    callLogPath,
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
      try {
        rmSync(sandbox, { recursive: true, force: true, maxRetries: 3 })
      } catch {
        // Ignore transient Windows file lock during temp cleanup
      }
    },
  }
}

function readCallLog(callLogPath: string): Array<Record<string, unknown>> {
  if (!existsSync(callLogPath)) return []
  return readFileSync(callLogPath, "utf-8")
    .split("\n")
    .filter((line) => line.trim().length > 0)
    .map((line) => JSON.parse(line) as Record<string, unknown>)
}

test.describe("Phase 2 第二轮：按轮视觉复核工作台与原图引用闭环", () => {
  test("显式勾选同意、无额外请求、PPTX 趋势原图引用、自动复位与桌面/窄屏布局验收", async ({
    browser,
  }, testInfo) => {
    test.setTimeout(90_000)
    const fixtureDir = mkdtempSync(join(tmpdir(), "sn-visual-fixtures-"))
    const fixtures = generateVisualFixtures(fixtureDir)
    const server = await startSimulatedVisualServer(fixtures)
    const context = await browser.newContext({ baseURL: server.baseURL })
    const page = await context.newPage()

    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error" && !/net::ERR_FAILED/i.test(msg.text())) {
        consoleErrors.push(msg.text())
      }
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    try {
      const origin = server.baseURL
      const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
      await page.route("**/*", (route) => {
        const url = new URL(route.request().url())
        return url.origin === origin ? route.continue() : route.abort()
      })

      // Seed course, conversation, and indexed PPTX + DOCX + text note
      const nb = await (
        await context.request.post(`${origin}/api/v1/notebooks`, {
          headers,
          data: { title: "视觉复核联调课程" },
        })
      ).json()
      const conv = await (
        await context.request.post(
          `${origin}/api/v1/notebooks/${nb.id}/conversations`,
          { headers, data: { title: "图表视觉复核会话" } },
        )
      ).json()

      for (const item of [
        {
          name: "季度营收走势.pptx",
          mimeType:
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
          buffer: readFileSync(fixtures.pptx),
        },
        {
          name: "风控审核拓扑.docx",
          mimeType:
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          buffer: readFileSync(fixtures.docx),
        },
        {
          name: "纯文字补充.md",
          mimeType: "text/markdown",
          buffer: Buffer.from("# 补充说明\n纯文本资料不包含内嵌图片。\n", "utf-8"),
        },
      ]) {
        const up = await context.request.post(
          `${origin}/api/v1/notebooks/${nb.id}/sources`,
          { headers, multipart: { file: item } },
        )
        expect(up.status()).toBe(201)
        const uploaded = await up.json()
        await waitForIndex(
          context.request,
          `${origin}/api/v1/notebooks/${nb.id}/sources`,
          uploaded.id,
        )
      }

      await page.setViewportSize({ width: 1440, height: 900 })
      await page.goto("/")
      await selectCourse(page, "视觉复核联调课程")
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page
        .getByTestId("left-conversations-drawer")
        .getByRole("button", { name: /图表视觉复核会话/ })
        .click()

      const thread = page.locator(`[data-conversation-id="${conv.id}"]`)

      page.setDefaultTimeout(8000)
      const sourcesTrigger = thread.getByTestId("composer-sources-trigger")
      const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
      const modelTrigger = thread.getByTestId("composer-model-trigger")
      await expect(modelTrigger).toContainText("gpt-5-mini-sim")
      await sourcesTrigger.click()
      await picker.getByRole("radio", { name: "自由问答" }).click()
      await expect(thread.getByRole("checkbox", { name: "同时查看课件原图" })).toHaveCount(0)
      await picker.getByRole("radio", { name: "仅限资料" }).click()
      await picker.getByLabel(/季度营收走势\.pptx/).check()
      await picker.getByLabel(/风控审核拓扑\.docx/).check()

      const visualToggle = thread.getByRole("checkbox", { name: "同时查看课件原图" })
      await expect(visualToggle).toBeVisible()
      await expect(visualToggle).not.toBeChecked()
      await expect(thread.getByTestId("visual-review-consent")).toHaveCount(0)

      // 3. Checking the control shows explicit pre-send consent naming selected files and triggers ZERO upstream requests!
      await visualToggle.check()
      const consent = thread.getByTestId("visual-review-consent")
      await expect(consent).toBeVisible()
      await expect(consent).toContainText("季度营收走势.pptx")
      await expect(consent).toContainText("最多 2 张")
      await expect(consent).toContainText("订阅配置的视觉模型")
      expect(readCallLog(server.callLogPath).filter((call) => call.method === "POST")).toEqual([])

      // Keeping the text file selected must not carry consent over to another image source.
      await picker.getByLabel(/季度营收走势\.pptx/).uncheck()
      await expect(visualToggle).not.toBeChecked()
      await visualToggle.check()
      await picker.getByLabel(/风控审核拓扑\.docx/).uncheck()
      await expect(visualToggle).toHaveCount(0)
      await expect(consent).toHaveCount(0)
      await picker.getByLabel(/季度营收走势\.pptx/).check()
      await expect(visualToggle).not.toBeChecked()
      await picker.getByLabel(/风控审核拓扑\.docx/).check()
      await visualToggle.check()
      await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
      await expect(consent).toContainText("风控审核拓扑.docx")
      const input = thread.getByLabel("输入课程问题")
      const sendBtn = thread.getByRole("button", { name: "发送", exact: true })

      // 4. Send PPTX visual-review turn -> verified PNG sent -> answer rendered -> checkbox auto-resets OFF!
      await input.fill("季度营收折线走势截图是上升还是下降趋势？")
      await sendBtn.click()
      await expect(thread).toContainText("原图折线呈明显上升趋势")
      await expect(thread.getByTestId("visual-review-consent")).toHaveCount(0)
      await sourcesTrigger.click()
      await expect(visualToggle).not.toBeChecked()
      await thread.getByRole("button", { name: "关闭资料选择菜单" }).click()

      // 5. Follow-up ordinary turn (without visual review) -> zero image sent, zero prior visual text leaked!
      await input.fill("第一章课程导论说明了哪些考核安排？")
      await sendBtn.click()
      await expect(thread).toContainText("普通文本回答：第一章课程导论")
      const calls = readCallLog(server.callLogPath).filter(
        (c) => c.method === "POST",
      )
      expect(calls).toHaveLength(2)
      expect(calls[0].image_shas).toEqual([fixtures.pptx_trend_sha256])
      expect(calls[1].image_shas).toEqual([])
      expect(calls[1].has_prior_visual_text).toBe(false)

      // 6. Click saved visual citation -> opens actual original PPTX trend PNG in reader!
      const slideImgCite = await citationButton(thread, /定位引用 S\d：季度营收走势\.pptx 第 2 页幻灯片 · 图片/)
      await expect(slideImgCite).toBeVisible()
      await slideImgCite.click()
      const evidenceImg = page.getByTestId("reader-evidence-image")
      await expect(evidenceImg).toBeVisible()
      await expect
        .poll(() =>
          evidenceImg.evaluate((el) => {
            const img = el as HTMLImageElement
            return img.complete && img.naturalWidth > 0 && img.naturalHeight > 0
          }),
        )
        .toBe(true)

      // Pin conversation, switch back to conversation, capture desktop screenshot with consent re-checked
      await page.getByRole("tab", { name: "图表视觉复核会话", exact: true }).dblclick()
      await page.getByRole("tab", { name: "图表视觉复核会话", exact: true }).click()
      await sourcesTrigger.click()
      await visualToggle.check()
      await expect(consent).toBeVisible()
      await page.screenshot({
        path: testInfo.outputPath("visual-review-desktop.png"),
        animations: "disabled",
      })
      await visualToggle.uncheck()
      await thread.getByRole("button", { name: "关闭资料选择菜单" }).click()

      // 7. Reload browser -> history restores cleanly and saved citation still opens original image!
      await page.reload()
      await selectCourse(page, "视觉复核联调课程")
      await expect(thread).toContainText("原图折线呈明显上升趋势")
      await expect(thread).toContainText("普通文本回答：第一章课程导论")

      // 8. Narrow 390px viewport check: visual toggle + consent bar stay compact with zero horizontal overflow
      await page.setViewportSize({ width: 390, height: 844 })
      await expect(modelTrigger).toContainText("gpt-5-mini-sim")
      await sourcesTrigger.click()
      const mobilePicker = picker
      await mobilePicker.getByLabel(/风控审核拓扑\.docx/).check()
      const mobileToggle = thread.getByRole("checkbox", { name: "同时查看课件原图" })
      await mobileToggle.check()
      await thread.getByRole("button", { name: "关闭资料选择菜单" }).click()
      await expect(thread.getByTestId("visual-review-consent")).toBeVisible()
      await expect
        .poll(() =>
          page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
          ),
        )
        .toBe(true)
      await page.screenshot({
        path: testInfo.outputPath("visual-review-mobile.png"),
        animations: "disabled",
      })

      // Stop before transport completes. Only an explicit visual retry may resubmit the image.
      await page.setViewportSize({ width: 1440, height: 900 })
      const endpoint = origin + "/api/v1/notebooks/" + nb.id + "/conversations/" + conv.id + "/turns"
      const runs: { run_id: string; visual_review: boolean; selected_source_ids: string[] }[] = []
      let release!: () => void
      const held = new Promise<void>(resolve => { release = resolve })
      await page.route(endpoint, async route => {
        runs.push(route.request().postDataJSON())
        if (runs.length > 1) return route.continue()
        await held
        await route.abort()
      })
      await page.route(endpoint + "/*/cancel", async route => {
        expect(route.request().url()).toContain(runs[0].run_id)
        await route.fulfill({ json: { run_id: runs[0].run_id, state: "cancelled" } })
      })
      await input.fill("季度营收折线走势截图是上升还是下降趋势？")
      await sendBtn.click()
      await expect.poll(() => runs.length).toBe(1)
      expect(runs[0].visual_review).toBe(true)
      await expect(consent).toHaveCount(0)
      const live = thread.getByTestId("turn-live-status")
      await live.getByRole("button", { name: "停止", exact: true }).click()
      await expect(live).toContainText("已停止本次回答")
      release()
      await sourcesTrigger.click()
      await expect(visualToggle).not.toBeChecked()
      await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
      expect(readCallLog(server.callLogPath).filter(c => c.method === "POST")).toHaveLength(2)
      await live.getByRole("button", { name: "重试并重新发送课件原图" }).click()
      await expect.poll(() => runs.length).toBe(2)
      expect(runs[1].run_id).not.toBe(runs[0].run_id)
      expect(runs[1].visual_review).toBe(true)
      expect(runs[1].selected_source_ids).toEqual(runs[0].selected_source_ids)
      await expect(thread.getByText(/原图折线呈明显上升趋势/)).toHaveCount(2)
      expect(readCallLog(server.callLogPath).filter(c => c.method === "POST")[2].image_shas)
        .toEqual([fixtures.pptx_trend_sha256])

      await page.route("**/api/v1/knowledge/provider", route => route.fulfill({
        json: { default_provider: "offline", responses_available: false, visual_review_available: false },
      }))
      await page.reload()
      await selectCourse(page, "视觉复核联调课程")
      await sourcesTrigger.click()
      await expect(picker).toBeVisible()
      await expect(visualToggle).toHaveCount(0)
      expect(readCallLog(server.callLogPath).filter(c => c.method === "POST")).toHaveLength(3)
      expect(pageErrors).toEqual([])
      expect(consoleErrors).toEqual([])
    } finally {
      await context.close()
      await server.stop()
      rmSync(fixtureDir, { recursive: true, force: true })
    }
  })
})

test("Hub 课件原图按当前模型判断，独立图片提示随选源改变", async ({ page, request, baseURL }, info) => {
  test.setTimeout(60000)
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const dir = mkdtempSync(join(tmpdir(), "sn-hub-visual-"))
  const upstream = await startMockOpenAISseServer([], n => ({ chunks: ["合成本机答复" + n + " [S1]"] }))
  let provider: string | undefined
  try {
    const fixtures = generateVisualFixtures(dir)
    const title = "Hub 原图复核"
    const nb = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
    const course = "/api/v1/notebooks/" + nb.id
    const conv = await (await request.post(course + "/conversations", {
      headers, data: { title: "图像复核" },
    })).json()
    await page.setContent('<h1 style="font-size:54px">Raster data 2050</h1>')
    const raster = await page.screenshot({ clip: { x: 0, y: 0, width: 600, height: 140 } })
    const sourceIds: string[] = []
    for (const file of [
      { name: "营收折线.pptx", mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation", buffer: readFileSync(fixtures.pptx) },
      { name: "独立数据图.png", mimeType: "image/png", buffer: raster },
    ]) {
      const uploaded = await request.post(course + "/sources", { headers, multipart: { file } })
      expect(uploaded.status()).toBe(201)
      const id = (await uploaded.json()).id
      sourceIds.push(id)
      await waitForIndex(request, course + "/sources", id)
    }
    const created = await request.post("/api/v1/providers", {
      headers, data: {
        preset_id: "vllm", name: "本机图文", protocol: "openai_compat",
        base_url: "http://127.0.0.1:" + upstream.port + "/v1", api_key: "synthetic-fixture", enabled: true,
        models: [
          { id: "fixture-image", display_name: "图文模型", supports_vision: true, input_modalities: ["text", "image"] },
          { id: "fixture-text", display_name: "文字模型", supports_vision: false, input_modalities: ["text"] },
        ],
      },
    })
    expect(created.status()).toBe(201)
    const selected = await created.json()
    provider = selected.id
    const slots = async (includeVision: boolean) => {
      const res = await request.put("/api/v1/providers/slots", {
        headers, data: { slots: (includeVision ? ["chat", "vision"] : ["chat"]).map(slot => ({
          slot, provider_id: provider, model_id: "fixture-image",
        })) },
      })
      expect(res.ok()).toBe(true)
    }
    await slots(false)
    const thread = page.locator('[data-conversation-id="' + conv.id + '"]')
    const sources = thread.getByTestId("composer-sources-trigger")
    const model = thread.getByTestId("composer-model-trigger")
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    const toggle = thread.getByRole("checkbox", { name: "同时查看课件原图" })
    const close = picker.getByRole("button", { name: "关闭资料选择菜单" })
    const image = picker.getByLabel(/独立数据图\.png/)
    const ppt = picker.getByLabel(/营收折线\.pptx/)
    const open = async () => {
      await page.goto("/")
      await selectCourse(page, title)
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator('[data-conversation-row-id="' + conv.id + '"]').click()
      await expect(model).toContainText("图文模型")
      await sources.click()
      await picker.getByRole("radio", { name: "仅限资料" }).click()
      await ppt.check()
      await image.uncheck()
    }
    await open()
    await expect.soft(toggle).toBeVisible({ timeout: 1500 })
    await close.click()
    await slots(true)
    await open()
    await toggle.check()
    await close.click()
    const choose = async (name: string) => {
      await model.click()
      await thread.getByRole("option", { name: new RegExp(name) }).click()
      await expect(model).toContainText(name)
    }
    await choose("文字模型")
    await sources.click()
    await expect.soft(toggle).toHaveCount(0, { timeout: 1500 })
    await close.click()
    await choose("图文模型")
    await sources.click()
    await expect(toggle).not.toBeChecked()
    await toggle.check()
    await close.click()
    expect(upstream.requests).toHaveLength(0)
    const send = async (question: string, n: number) => {
      await thread.getByLabel("输入课程问题").fill(question)
      await thread.getByRole("button", { name: "发送", exact: true }).click()
      await expect(thread).toContainText("合成本机答复" + n)
      expect(upstream.requests).toHaveLength(n)
      const body = upstream.requests[n - 1].body
      const messages = body.messages as { content: string | { type: string; image_url?: { url: string } }[] }[]
      const content = messages.at(-1)!.content
      return typeof content === "string" ? [] : content.filter(part => part.type === "image_url")
    }
    const photos = await send("季度营收折线走势截图是上升还是下降趋势？", 1)
    expect(photos).toHaveLength(1)
    expect(createHash("sha256").update(Buffer.from(photos[0].image_url!.url.split(",")[1], "base64")).digest("hex"))
      .toBe(fixtures.pptx_trend_sha256)
    await sources.click()
    await expect(toggle).not.toBeChecked()
    await image.check()
    await ppt.uncheck()
    await close.click()
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole("button", { name: "工作区", exact: true }).click()
    const notice = thread.getByTestId("standalone-image-notice")
    await expect(notice).toBeInViewport({ ratio: 1 })
    await notice.click({ trial: true })
    await expect.soft(notice).toContainText("独立数据图.png", { timeout: 1200 })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath("hub-image.png"), animations: "disabled" })
    await page.setViewportSize({ width: 1440, height: 900 })
    expect(await send("独立数据图中的 Raster data 是多少？", 2)).toHaveLength(1)
    await choose("文字模型")
    await expect(notice).toHaveCount(0)
    expect(await send("独立数据图中的 Raster data 是多少？", 3)).toHaveLength(0)
    expect(upstream.requests.map(call => call.body.model)).toEqual(["fixture-image", "fixture-image", "fixture-text"])
    const stale = await request.post(course + "/conversations/" + conv.id + "/turns", {
      headers, data: {
        provider: "hub", provider_id: provider, model: "fixture-text", mode: "sources_only",
        recipients: { primary: selected.recipient_revision, backup: null, vision: null },
        question: "季度营收折线走势截图是上升还是下降趋势？", run_id: randomUUID(),
        selected_source_ids: [sourceIds[0]], response_format: "v4", visual_review: true,
      },
    })
    expect.soft(stale.status()).toBe(422)
    expect(upstream.requests).toHaveLength(3)
    expect((await stale.json()).detail.code).toBe("visual_review_unavailable")
  } finally {
    if (provider) await request.delete("/api/v1/providers/" + provider, { headers })
    await upstream.close()
    rmSync(dir, { recursive: true, force: true })
  }
})
