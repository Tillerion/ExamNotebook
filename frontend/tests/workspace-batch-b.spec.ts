import { expect, test } from "@playwright/test"
import { spawn, type ChildProcess } from "node:child_process"
import fs from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { randomUUID } from "node:crypto"
import { once } from "node:events"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.resolve(__dirname, "../..")
const pythonBin =
  process.platform === "win32"
    ? path.join(repoRoot, ".venv", "Scripts", "python.exe")
    : path.join(repoRoot, ".venv", "bin", "python")

const WRITE_HEADERS = {
  "X-ExamNotebook-Action": "workspace",
}

function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.unref()
    server.on("error", reject)
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address()
      if (!addr || typeof addr === "string") {
        server.close()
        reject(new Error("无法分配本地端口"))
        return
      }
      const { port } = addr
      server.close(() => resolve(port))
    })
  })
}

async function waitForReady(baseUrl: string, timeoutMs = 20_000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${baseUrl}/api/v1/knowledge/provider`)
      if (res.ok) {
        const body = (await res.json()) as { responses_available?: boolean }
        if (body.responses_available === true) return
      }
    } catch {
      // Retry until ready
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  throw new Error(`Batch B 模拟服务未能在 ${timeoutMs}ms 内就绪`)
}

const MOCK_SERVER_SCRIPT = String.raw`
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
import httpx
import uvicorn

from backend import subscription
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.rich_reply import parse_answer_draft_v3
from backend.app import app

FAKE_GRANT = {
    "client_id": "batch-b-e2e-client",
    "access_token": "batch-b-e2e-token",
    "expires_at": 9_999_999_999.0,
}
subscription.grant = lambda: FAKE_GRANT
subscription.clear_model_catalog_cache()

def sse_completed(payload, model="gpt-6.2-sol", in_tok=340, out_tok=290):
    evt = {
        "type": "response.completed",
        "response": {
            "status": "completed",
            "model": model,
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)}
                    ],
                }
            ],
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
        },
    }
    return f"data: {json.dumps(evt, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8")

def mock_handler(request: httpx.Request) -> httpx.Response:
    if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "slug": "gpt-6.2-sol",
                        "display_name": "GPT-6.2 Sol",
                        "visibility": "list",
                        "supported_reasoning_levels": [
                            {"effort": "low"},
                            {"effort": "medium"},
                            {"effort": "high"},
                        ],
                        "default_reasoning_level": "medium",
                        "input_modalities": ["text", "image"],
                        "context_window": 200000,
                    },
                    {
                        "slug": "gpt-6-luna",
                        "display_name": "GPT-6 Luna",
                        "visibility": "list",
                        "supported_reasoning_levels": ["low", "high"],
                        "default_reasoning_level": "low",
                        "input_modalities": ["text", "image"],
                        "context_window": 128000,
                    },
                ]
            },
        )
    if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
        body = json.loads(request.content.decode("utf-8"))
        model = body.get("model", "gpt-6.2-sol")
        reasoning = body.get("reasoning") or {}
        effort = reasoning.get("effort", "default")
        if "交互验收" in json.dumps(body, ensure_ascii=False):
            if not body.get("text", {}).get("format", {}).get("name"):
                return httpx.Response(
                    200, headers={"Content-Type": "text/event-stream"},
                    content=sse_completed("当前交互学习验收完成 [S1]", model=model),
                )
            assert body["text"]["format"]["strict"] is True
            raw = Path("backend/tests/fixtures/batch_c_reply.json").read_text(encoding="utf-8")
            payload = parse_answer_draft_v3(raw).model_dump()
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"},
                content=sse_completed(payload, model=model),
            )

        safe_svg = (
            '<svg viewBox="0 0 240 80" xmlns="http://www.w3.org/2000/svg">'
            '<rect x="8" y="16" width="90" height="44" rx="6" fill="#e2efec" stroke="#145c52"/>'
            '<text x="53" y="43" text-anchor="middle" font-size="13" fill="#16211e">供给 Qs</text>'
            '<line x1="98" y1="38" x2="142" y2="38" stroke="#145c52" stroke-width="2"/>'
            '<rect x="142" y="16" width="90" height="44" rx="6" fill="#ffffff" stroke="#145c52"/>'
            '<text x="187" y="43" text-anchor="middle" font-size="13" fill="#16211e">均衡 E*</text>'
            '</svg>'
        )
        unsafe_svg = (
            '<svg viewBox="0 0 120 40" xmlns="http://www.w3.org/2000/svg">'
            '<script>window.__xss=1</script><rect x="0" y="0" width="100" height="30"/>'
            '</svg>'
        )
        py_code = "\n".join([f"line_{i} = {i} * 2  # Python 示例行" for i in range(1, 22)])

        fence = chr(96) * 3
        md_intro = (
            f"## 均衡与代码图解（{model} / {effort}）\n\n"
            "需求量等于供给量时市场出清：\n\n"
            "$$P^* = \\frac{a - c}{b + d},\\quad Q^* = a - bP^*$$\n\n"
            f"{fence}svg\n" + safe_svg + f"\n{fence}\n\n"
            f"{fence}svg\n" + unsafe_svg + f"\n{fence}"
        )
        md_tail = (
            "**结论**：均衡点同时决定价格与销量。\n\n"
            f"{fence}python\n" + py_code + f"\n{fence}"
        )

        payload = {
            "blocks": [
                {
                    "kind": "markdown",
                    "origin": "course",
                    "basis": "course_excerpt",
                    "markdown": md_intro,
                    "citation_ids": ["S1"],
                },
                {
                    "kind": "diagram",
                    "diagram_type": "flowchart",
                    "title": "价格传导流程",
                    "data_origin": "course",
                    "citation_ids": ["S1"],
                    "caption": "超额需求推动市场出清。",
                    "direction": "LR",
                    "nodes": [
                        {"id": "n1", "label": "需求增加", "sublabel": "Qd > Qs", "tone": "accent"},
                        {"id": "n2", "label": "价格上涨", "sublabel": "P 上行", "tone": "neutral"},
                        {"id": "n3", "label": "新均衡", "sublabel": "P*=20", "tone": "highlight"},
                    ],
                    "edges": [
                        {"from_id": "n1", "to_id": "n2", "label": "竞价", "style": "solid"},
                        {"from_id": "n2", "to_id": "n3", "label": "出清", "style": "solid"},
                    ],
                    "x_label": "",
                    "y_label": "",
                    "x_min": None,
                    "x_max": None,
                    "y_min": None,
                    "y_max": None,
                    "curves": [],
                    "shaded_regions": [],
                    "annotations": [],
                },
                {
                    "kind": "metric_cards",
                    "title": "均衡核心指标",
                    "data_origin": "derived",
                    "citation_ids": ["S1"],
                    "cards": [
                        {"label": "均衡价格 P*", "value": "20", "unit": "元", "delta": "+4", "trend": "up", "note": "讲义推导"},
                        {"label": "均衡数量 Q*", "value": "60", "unit": "件", "delta": "+10", "trend": "up", "note": "出清产量"},
                    ],
                    "linked_chart_title": "不同价格供需对比",
                    "caption": "基于讲义方程计算。",
                },
                {
                    "kind": "chart",
                    "chart_type": "bar",
                    "title": "不同价格供需对比",
                    "data_origin": "derived",
                    "citation_ids": ["S1"],
                    "x_label": "价格",
                    "y_label": "数量",
                    "y_unit": "件",
                    "categories": ["10元", "20元", "30元"],
                    "series": [
                        {"name": "需求量", "values": [80, 60, 40]},
                        {"name": "供给量", "values": [40, 60, 80]},
                    ],
                    "annotations": [{"category_index": 1, "value": 60, "label": "均衡点 E*"}],
                    "caption": "可切换柱状、堆叠与折线视图。",
                },
                {
                    "kind": "markdown",
                    "origin": "course",
                    "basis": "course_derived",
                    "markdown": md_tail,
                    "citation_ids": ["S1"],
                },
            ]
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_completed(payload, model=model),
        )
    return httpx.Response(404)

knowledge_provider.DEFAULT_RESPONSES_TRANSPORT = httpx.MockTransport(mock_handler)

port = int(sys.argv[1])
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
`

test.describe("Phase 2 Batch B · 完整富回复、模型与推理选择、上下文用量与 /compact", () => {
  let serverProc: ChildProcess | null = null
  let tempRoot = ""
  let baseUrl = ""

  async function startServer(port: number) {
    baseUrl = `http://127.0.0.1:${port}`
    const scriptPath = path.join(tempRoot, "run_mock_batch_b.py")
    fs.writeFileSync(scriptPath, MOCK_SERVER_SCRIPT, "utf-8")

    serverProc = spawn(pythonBin, [scriptPath, String(port)], {
      cwd: repoRoot,
      env: {
        ...process.env,
        EXAMNOTEBOOK_CONFIG_DIR: path.join(tempRoot, "cfg"),
        EXAMNOTEBOOK_DATA_DIR: path.join(tempRoot, "data"),
        LOCALAPPDATA: path.join(tempRoot, "app-data"),
        EXAMNOTEBOOK_WORKSPACE_RESPONSES: "1",
        EXAMNOTEBOOK_DISABLE_EMBEDDINGS: "1",
      },
      stdio: "pipe",
    })
    await waitForReady(baseUrl)
  }

  async function stopServer() {
    const proc = serverProc
    serverProc = null
    if (!proc || proc.exitCode !== null) return
    const closed = once(proc, "close")
    proc.kill()
    await closed
  }

  test.beforeAll(async () => {
    tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "sn-batch-bc-e2e-"))
    await startServer(await getFreePort())
  })

  test.afterAll(async () => {
    await stopServer()
    if (tempRoot) {
      fs.rmSync(tempRoot, { recursive: true, force: true })
    }
  })

  test("完整富回复 v3、模型推理选择、安全 SVG、代码折叠、存笔记、选段追问与 /compact 端到端验收", async ({
    page,
  }) => {
    // 1. Seed a course + Markdown source + index + conversation via real API
    const nbRes = await page.request.post(`${baseUrl}/api/v1/notebooks`, {
      headers: { ...WRITE_HEADERS, Origin: baseUrl },
      data: { title: "微观经济学 B 批验收" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = (await nbRes.json()) as { id: string }

    const srcRes = await page.request.post(`${baseUrl}/api/v1/notebooks/${nb.id}/sources`, {
      headers: { ...WRITE_HEADERS, Origin: baseUrl },
      multipart: {
        file: {
          name: "市场均衡讲义.md",
          mimeType: "text/markdown",
          buffer: Buffer.from(
            "# 市场均衡\n\n需求函数 $Q_d = 100 - 2P$，供给函数 $Q_s = 20 + 2P$。\n当 $Q_d = Q_s$ 时，均衡价格 $P^* = 20$ 元，均衡销量 $Q^* = 60$ 件。\n",
            "utf-8",
          ),
        },
      },
    })
    expect(srcRes.status()).toBe(201)
    const src = (await srcRes.json()) as { id: string }

    // Wait for automatic background indexing to finish
    await expect
      .poll(
        async () => {
          const listRes = await page.request.get(`${baseUrl}/api/v1/notebooks/${nb.id}/sources`)
          const items = (await listRes.json()) as { id: string; index_status: string }[]
          return items.find((item) => item.id === src.id)?.index_status
        },
        { timeout: 10_000 },
      )
      .toBe("ready")

    const convRes = await page.request.post(
      `${baseUrl}/api/v1/notebooks/${nb.id}/conversations`,
      {
        headers: { ...WRITE_HEADERS, Origin: baseUrl },
        data: { title: "Batch B 富回复验证" },
      },
    )
    expect(convRes.status()).toBe(201)

    const conversationId = (await convRes.json()).id
    const openConversation = async () => {
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conversationId}"]`).getByRole("button", {name: /^Batch B 富回复验证/}).click()
    }
    // 2. Open workspace on desktop 1440x900
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto(baseUrl)
    await openConversation()

    // 3. Switch to 订阅回答, load model catalog on demand, select gpt-6.2-sol + reasoning high, save as conversation default
    await page.getByTestId("composer-model-trigger").click()
    await page.getByRole("radio", { name: "订阅回答" }).click()
    await page.getByRole("button", { name: "刷新模型目录" }).click()
    const modelSelect = page.getByLabel("选择订阅模型")
    await expect(modelSelect).toBeEnabled()
    await expect(modelSelect.locator('option[value="gpt-6.2-sol"]')).toBeAttached({ timeout: 10_000 })
    await modelSelect.selectOption("gpt-6.2-sol")
    await page.getByRole("group", { name: "选择推理强度快捷档位" }).getByRole("button", { name: "高", exact: true }).click()
    await page.getByRole("button", { name: "关闭模型菜单" }).click()
    const course = `${baseUrl}/api/v1/notebooks/${nb.id}`
    await expect.poll(async () => (await page.request.get(`${course}/composer-defaults`)).json())
      .toMatchObject({provider:"responses", model:"gpt-6.2-sol", reasoning_effort:"high"})

    await page.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByLabel("市场均衡讲义.md").check()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await page.getByTestId("composer-tools-trigger").click()
    await page.getByTestId("toolbox-aid-chart").click()
    await page.getByRole("button", { name: "关闭工具箱" }).click()
    // The current composer sends V4. Explicitly exercise the supported legacy
    // response format for this fixture, keeping the selected model and aids.
    await page.route(`**/conversations/${conversationId}/turns`, async route => {
      const body = route.request().postDataJSON()
      expect(body).toMatchObject({response_format:"v4", model:"gpt-6.2-sol", reasoning_effort:"high",
        learning_aids: {requested:["chart"]}})
      await route.continue({postData: JSON.stringify({...body, response_format:"v3"})})
    }, { times: 1 })

    // 4. Send question and verify ordered rich v3 reply
    await page.getByLabel("输入课程问题").fill("请结合图解、数据卡和图表完整讲解市场均衡")
    await page.getByRole("button", { name: "发送", exact:true }).click()

    const assistantMsg = page.locator('li[data-role="assistant"][data-schema-version="3"]')
    await expect(assistantMsg).toBeVisible({ timeout: 15_000 })

    // Verify model & reasoning badges preserved on message
    await expect(assistantMsg.locator('[data-msg-model="gpt-6.2-sol"]')).toBeVisible()
    await expect(assistantMsg.locator('[data-msg-effort="high"]')).toBeVisible()

    // Verify Safe SVG rendered + malicious SVG safely blocked without executing script
    await expect(assistantMsg.locator('[data-svg-status="rendered"] svg[viewBox="0 0 240 80"]')).toBeVisible()
    await expect(assistantMsg.locator('[data-svg-status="blocked"]')).toBeVisible()
    const xssTriggered = await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)
    expect(xssTriggered).toBeUndefined()

    // Verify SVG source toggle works
    await assistantMsg.locator('[data-svg-status="rendered"]').getByRole("button", { name: "查看源码" }).click()
    await expect(assistantMsg.locator('[data-svg-status="rendered"] pre')).toBeVisible()

    // Verify ordered blocks: flowchart diagram, metric cards, switchable chart, collapsible Python code
    await expect(assistantMsg.locator('[data-rich-kind="diagram"][data-diagram-type="flowchart"]')).toBeVisible()
    await expect(assistantMsg.locator('[data-rich-kind="metric_cards"]')).toBeVisible()
    const chartBlock = assistantMsg.locator('[data-rich-kind="chart"]')
    await expect(chartBlock).toBeVisible()
    await chartBlock.getByRole("button", { name: "堆叠" }).click()
    await expect(chartBlock).toHaveAttribute("data-chart-view", "stacked_bar")
    await chartBlock.getByRole("button", { name: "折线" }).click()
    await expect(chartBlock).toHaveAttribute("data-chart-view", "line")

    // Verify long Python code block collapsed by default & expandable
    const codeBlock = assistantMsg.locator('[data-code-lang="python"]')
    await expect(codeBlock).toHaveAttribute("data-code-collapsed", "true")
    await codeBlock.getByRole("button", { name: /展开全部/ }).click()
    await expect(codeBlock).toHaveAttribute("data-code-collapsed", "false")

    // 5. Test Save to Note (create new note) & verify persistence in NotesPanel
    await assistantMsg.getByRole("button", { name: "保存到笔记" }).click()
    await expect(page.getByRole("dialog", { name: "保存到本课程笔记" })).toBeVisible()
    await page.getByRole("button", { name: "确认保存" }).click()
    await expect(page.getByTestId("compact-status-notice")).toContainText("已新建本课程笔记")
    await page.getByRole("button", { name: "关闭对话框" }).click()

    // 6. Test block follow-up button prefills composer
    await assistantMsg.locator('[data-rich-kind="diagram"]').getByRole("button", { name: "追问此图" }).click()
    await expect(page.getByLabel("输入课程问题")).toHaveValue(/关于图解「价格传导流程」/)

    // 7. Test Context Usage Window + /compact slash command
    const contextControl = page.getByTestId("context-usage-control")
    await expect(contextControl).toContainText(/上下文 \d+%/)
    await page.getByLabel("输入课程问题").fill("/compact 保留均衡公式")
    await expect(page.getByRole("listbox", { name: "快捷斜杠指令" })).toBeVisible()
    await page.getByLabel("输入课程问题").press("Enter")
    await expect(page.getByTestId("compaction-divider")).toBeVisible({ timeout: 10_000 })

    // Open context popover to verify compacted stats
    await contextControl.getByRole("button").click()
    await expect(page.getByRole("dialog", { name: "上下文窗口用量与压缩" })).toBeVisible()
    await expect(page.getByRole("dialog", { name: "上下文窗口用量与压缩" })).toContainText("已压缩 1")

    const shotDir = process.env.EXAMNOTEBOOK_CAPTURE_BATCH_B_SHOTS
    if (shotDir) {
      fs.mkdirSync(shotDir, { recursive: true })
      await page.screenshot({ path: path.join(shotDir, "batch-b-desktop.png"), fullPage: false })
      await page.getByRole("button", { name: "关闭上下文用量窗口" }).click()
      await page.screenshot({ path: path.join(shotDir, "composer-plan-a-desktop.png"), fullPage: false })
      await page.getByTestId("composer-tools-trigger").click()
      await page.screenshot({ path: path.join(shotDir, "composer-plan-a-tools-menu.png"), fullPage: false })
      await page.getByRole("button", { name: "关闭工具菜单" }).click()
    }

    // 8. Reload page and verify v3 rich reply + compaction divider + conversation defaults survive refresh
    await page.reload()
    await openConversation()
    await expect(page.locator('li[data-role="assistant"][data-schema-version="3"]')).toBeVisible()
    await expect(page.getByTestId("compaction-divider")).toBeVisible()

    // 9. Verify narrow mobile viewport (390x844) has no horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForTimeout(200)
    if (shotDir) {
      await page.screenshot({ path: path.join(shotDir, "batch-b-mobile.png"), fullPage: false })
    }
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow).toBeLessThanOrEqual(2)
  })

  test("Batch C：从量税与抛体联动、学习组件、SVG 与会话默认值", async ({ page, context }) => {
    test.setTimeout(90_000)
    const headers = { ...WRITE_HEADERS, Origin: baseUrl }
    const api = `${baseUrl}/api/v1/notebooks`
    const title = "交互式学习验收课程"
    const created = await page.request.post(api, { headers, data: { title } })
    expect(created.status()).toBe(201)
    const course = `${api}/${(await created.json()).id}`

    const filenames = ["从量税市场均衡.md", "抛体运动.md"]
    for (const [index, name] of filenames.entries()) {
      const text = index === 0
        ? "# 从量税市场均衡\n需求价格 P = 50 - Q/2，供给价格 P = 10 + Q/2。每件征税 t 元。\n\n# 成本与抛体补充算例\n产量 1、2、3、4、6、8 对应的 AVC 为 16、12、10、10、14、18，SMC 为 10、8、8、10、20、30。抛体高度为 h = v*x - 5*x^2，低重力时为 h = v*x - 2.5*x^2。"
        : "# 抛体运动\n高度 h = v*x - 5*x^2，从初速度和重力计算。"
      const upload = await page.request.post(`${course}/sources`, {
        headers, multipart: { file: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } },
      })
      expect(upload.status()).toBe(201)
    }
    await expect.poll(async () => {
      const sources = await (await page.request.get(`${course}/sources`)).json()
      return sources.filter((source: { index_status: string }) => source.index_status === "ready").length
    }).toBe(2)
    const conversationTitle = "C 批交互回复"
    const conv = await page.request.post(`${course}/conversations`, { headers, data: { title: conversationTitle } })
    expect(conv.status()).toBe(201)
    const other = await page.request.post(api, { headers, data: { title: "C 批跨课隔离" } })
    expect(other.status()).toBe(201)

    await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: baseUrl })
    await page.setViewportSize({ width: 1440, height: 900 })
    const shotDir = process.env.EXAMNOTEBOOK_CAPTURE_BATCH_C_SHOTS
    if (shotDir) fs.mkdirSync(shotDir, { recursive: true })
    await page.goto(baseUrl)
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: new RegExp(title) }).click()
    const conversationId = (await conv.json()).id
    const openConversation = async () => {
      await page.getByRole("button", { name: "会话", exact: true }).click()
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conversationId}"]`).getByRole("button", { name: new RegExp(conversationTitle) }).click()
    }
    await openConversation()

    const sourcePicker = page.getByRole("region", { name: "课程资料与回答依据" })
    await page.getByTestId("composer-sources-trigger").click()
    if (await sourcePicker.getByRole("button", { name: "清空", exact: true }).isVisible()) {
      await sourcePicker.getByRole("button", { name: "清空", exact: true }).click()
    }
    await sourcePicker.getByRole("button", { name: "全选", exact: true }).click()
    await expect(sourcePicker.getByRole("checkbox", { name: /\.md/ }).and(page.locator(":checked"))).toHaveCount(2)
    await sourcePicker.getByRole("button", { name: "清空", exact: true }).click()
    await expect(sourcePicker.getByRole("checkbox", { name: /\.md/ }).and(page.locator(":checked"))).toHaveCount(0)
    await sourcePicker.getByRole("checkbox", { name: /从量税市场均衡\.md/ }).check()
    await sourcePicker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await page.getByTestId("composer-model-trigger").click()
    await page.getByRole("radio", { name: "订阅回答", exact: true }).click()
    await page.getByLabel("选择订阅模型").selectOption("gpt-6.2-sol")
    await page.getByRole("group", { name: "选择推理强度快捷档位" }).getByRole("button", { name: "高", exact: true }).click()
    await page.getByRole("button", { name: "关闭模型菜单" }).click()
    await expect.poll(async () => await (await page.request.get(`${course}/composer-defaults`)).json())
      .toMatchObject({ provider: "responses", model: "gpt-6.2-sol", reasoning_effort: "high", source_ids: [expect.any(String)] })

    const turnRequests: unknown[] = []
    const legacyRequests: unknown[] = []
    page.on("request", (request) => {
      if (request.method() !== "POST" || !request.url().endsWith("/turns")) return
      const body = request.postDataJSON()
      const requests = body.response_format === "v3" ? legacyRequests : turnRequests
      requests.push(body)
    })
    await page.getByTestId("composer-tools-trigger").click()
    for (const label of ["chart", "interactive", "flashcards", "quiz"]) {
      await page.getByTestId("toolbox-aid-" + label).click()
    }
    await page.getByRole("button", { name: "关闭工具箱" }).click()
    await page.getByLabel("输入课程问题").fill("交互验收：讲解从量税和税额变动时的市场均衡")
    await page.getByRole("button", { name: "发送", exact: true }).click()
    await expect(page.locator('li[data-role="assistant"]')).toContainText("交互学习验收", { timeout: 15_000 })
    // Replay the same selection with the supported V3 API to exercise historical widgets.
    const current = turnRequests[0] as Record<string, unknown>
    expect(current).toMatchObject({ response_format: "v4", model: "gpt-6.2-sol", reasoning_effort: "high",
      learning_aids: { requested: ["chart", "interactive", "flashcards", "quiz"] } })
    const legacy = { ...current, run_id: randomUUID(), response_format: "v3" }
    const replay = await page.evaluate(async ({ url, data, action }) => {
      const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json", ...action }, body: JSON.stringify(data),
      })
      return { status: response.status, text: await response.text() }
    }, { url: `${course}/conversations/${conversationId}/turns`, data: legacy, action: WRITE_HEADERS })
    expect(replay.status).toBe(200)
    expect(replay.text).toContain("event: completed")
    await page.getByRole("button", { name: "更多对话操作" }).click()
    await page.getByRole("button", { name: "刷新", exact: true }).click()
    await expect(page.locator('[data-role="assistant"][data-schema-version="3"]')).toContainText("交互学习验收")
    const tax = page.getByRole("region", { name: "动态交互实验：从量税与市场均衡" })
    const metrics = tax.locator(".sn-lab-metric-value")
    await expect(metrics).toHaveText(["30", "30", "40", "0", "0"], { timeout: 15_000 })
    expect(legacyRequests).toEqual([expect.objectContaining({
      response_format: "v3", model: "gpt-6.2-sol", reasoning_effort: "high",
      learning_aids: expect.objectContaining({ requested: ["chart", "interactive", "flashcards", "quiz"] }),
    })])
    await page.getByTestId("composer-tools-trigger").click()
    for (const label of ["chart", "interactive", "flashcards", "quiz"]) {
      await expect(page.getByTestId("toolbox-aid-" + label)).toHaveAttribute("aria-pressed", "false")
    }
    await page.getByRole("button", { name: "关闭工具箱" }).click()
    const curve = tax.locator('path[stroke-dasharray="6 4"]')
    const point = tax.locator('circle[r="4.5"]').first()
    const startCurve = await curve.getAttribute("d")
    const startPoint = await point.getAttribute("cy")
    const slider = tax.getByRole("slider", { name: "税额" })
    await slider.scrollIntoViewIfNeeded()
    const sliderBox = (await slider.boundingBox())!
    await page.mouse.move(sliderBox.x + 8, sliderBox.y + sliderBox.height / 2)
    await page.mouse.down()
    await page.mouse.move(sliderBox.x + sliderBox.width / 2, sliderBox.y + sliderBox.height / 2, { steps: 8 })
    await page.mouse.up()
    await expect(slider).toHaveValue("10")
    await expect(metrics).toHaveText(["35", "25", "30", "300", "50"])
    await expect(curve).not.toHaveAttribute("d", startCurve!)
    await expect(point).not.toHaveAttribute("cy", startPoint!)
    await expect(tax.locator("polygon")).toHaveCount(2)
    if (shotDir) {
      await page.setViewportSize({ width: 1440, height: 1100 })
      await tax.screenshot({ path: path.join(shotDir, "batch-c-tax-t10.png"), animations: "disabled" })
      await page.setViewportSize({ width: 1440, height: 900 })
    }

    const physics = page.getByRole("region", { name: "动态交互实验：抛体运动" })
    const height = physics.locator(".sn-lab-metric-value")
    await expect(height).toHaveText("5")
    await physics.getByRole("spinbutton", { name: "初速度 数值" }).fill("20")
    await expect(height).toHaveText("20")
    await physics.getByRole("checkbox", { name: "低重力" }).check()
    await expect(height).toHaveText("40")
    await physics.getByRole("button", { name: /重置/ }).click()
    await expect(height).toHaveText("5")

    const table = page.getByRole("region", { name: "数据表：销量比较" })
    await table.getByRole("button", { name: /销量/ }).click()
    await expect(table.locator("tbody tr").first()).toContainText("高税")
    await table.getByRole("button", { name: "复制 CSV" }).click()
    await expect(table.getByRole("button", { name: "已复制 CSV" })).toBeVisible()
    expect((await page.evaluate(() => navigator.clipboard.readText())).replace(/\r\n/g, "\n"))
      .toBe("方案,销量\n高税,8\n征税,30\n无税,40")

    const term = page.locator(".sn-glossary-chip").filter({ hasText: "税收楔子" })
    const definition = page.getByRole("region", { name: "税收楔子 释义" })
    await term.hover()
    await expect(definition).toContainText("买卖两方价格差")
    await term.focus()
    await term.press("Escape")
    await expect(definition).toHaveCount(0)
    await term.blur()
    await term.focus()
    await expect(definition.locator(".katex")).toBeVisible()
    await term.click()
    await page.mouse.move(0, 0)
    await expect(definition.getByRole("button", { name: "收起" })).toBeVisible()
    await term.press("Escape")
    await expect(definition).toHaveCount(0)

    const flashcards = page.getByRole("region", { name: "知识闪卡：税收考点" })
    await flashcards.getByRole("button", { name: "看提示" }).click()
    await expect(flashcards).toContainText("比卖价高。")
    await flashcards.getByRole("button", { name: /闪卡正面/ }).press("Space")
    await expect(flashcards).toContainText("买方支付。")
    await flashcards.getByRole("button", { name: "标记已掌握" }).click()
    await flashcards.getByRole("button", { name: /闪卡背面/ }).press("ArrowRight")
    await expect(flashcards).toContainText("闪卡 2 / 2 · 已掌握 1")

    const quiz = page.getByRole("region", { name: "随堂测验：从量税测验" })
    await quiz.getByRole("radio", { name: /35 元/ }).click()
    await quiz.getByRole("radio", { name: /正确/ }).click()
    await quiz.getByRole("textbox", { name: "第 3 题数值作答" }).fill("300.05 元")
    await quiz.getByRole("button", { name: "提交并自动判分" }).click()
    await expect(quiz).toContainText("本次得分：2 / 3（67%）")
    await expect(quiz).toContainText("待巩固：成交量")
    await expect(quiz).toContainText("征税后销量减少。")
    await quiz.getByRole("button", { name: "保存错题到笔记" }).click()
    const note = page.getByRole("dialog", { name: "保存到本课程笔记" })
    await expect(note).toContainText("征税之后销量增加。")
    await note.getByRole("button", { name: "确认保存" }).click()
    await expect(note.getByRole("status")).toHaveText("已保存")
    await expect(note.getByRole("button", { name: "确认保存" })).toBeDisabled()
    await note.getByRole("button", { name: "关闭对话框" }).click()
    await expect(note).toHaveCount(0)
    expect(JSON.stringify(await (await page.request.get(`${course}/notes`)).json())).toContain("从量税测验 错题复盘")
    expect(turnRequests).toHaveLength(1)
    expect(legacyRequests).toHaveLength(1)

    const diagram = page.getByRole("region", { name: "图解：短期供给与平均可变成本" })
    await expect(diagram.locator(".sn-rich-legend-label")).toHaveText(["平均可变成本 AVC", "短期边际成本 SMC"])
    await expect(diagram.locator(".sn-rich-curve-short-label")).toHaveText(["AVC", "SMC"])
    const matchFonts = await diagram.locator("svg").evaluate((svg) => {
      const spans = Array.from(svg.querySelectorAll("tspan"))
      return ["Source Han Serif SC", "KaTeX_Main", "KaTeX_Math"].every((family) =>
        spans.some((span) => getComputedStyle(span).fontFamily.includes(family)),
      )
    })
    expect(matchFonts).toBe(true)
    if (shotDir) await diagram.screenshot({ path: path.join(shotDir, "batch-c-svg-light.png"), animations: "disabled" })
    const svgFile = page.waitForEvent("download")
    await diagram.getByRole("button", { name: "导出 SVG" }).click()
    const downloaded = fs.readFileSync((await (await svgFile).path())!, "utf-8")
    expect(await page.evaluate(async (xml) => {
      const svg = new DOMParser().parseFromString(xml, "image/svg+xml")
      const img = new Image()
      img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(xml)}`
      await img.decode()
      return !svg.querySelector("parsererror") && img.naturalWidth > 0
    }, downloaded)).toBe(true)
    expect(downloaded).toContain("KaTeX_Math")
    expect(downloaded).toContain("font-style: italic")

    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("button", { name: "深色", exact: true }).click()
    await page.getByRole("button", { name: "关闭设置", exact: true }).click()
    if (shotDir) await diagram.screenshot({ path: path.join(shotDir, "batch-c-svg-dark.png"), animations: "disabled" })
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await expect(page.getByRole("tab", { name: "学习辅助", exact: true })).toHaveCount(0)
    await page.getByRole("tab", { name: "个性化", exact: true }).click()
    await expect(page.locator(".sn-personalize-preset-card")).toHaveCount(6)
    await expect(page.locator(".sn-personalize-section-card")).toHaveCount(5)
    for (const section of ["guidance", "presentation", "memory", "workbench"]) {
      await expect(page.locator(`[data-personalize-section="${section}"]`)).toBeVisible()
    }
    await expect(page.getByRole("combobox", { name: "回答交互与图表偏好" })).toBeVisible()
    await expect(page.getByTestId("ui-preference-select").locator("option")).toHaveCount(3)
    const sectionContrast = await page.locator(".sn-personalize-section-title").first().evaluate((title) => {
      const luminance = (color: string) => {
        const rgb = color.match(/[\d.]+/g)!.slice(0, 3).map((component) => {
          const s = Number(component) / 255
          return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
        })
        return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722
      }
      const ink = luminance(getComputedStyle(title).color)
      const surface = luminance(getComputedStyle(title.closest(".sn-personalize-section-card")!).backgroundColor)
      return (Math.max(ink, surface) + 0.05) / (Math.min(ink, surface) + 0.05)
    })
    expect(sectionContrast).toBeGreaterThanOrEqual(4.5)
    if (shotDir) await page.screenshot({ path: path.join(shotDir, "batch-c-personalization-desktop.png"), animations: "disabled" })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    if (shotDir) await page.screenshot({ path: path.join(shotDir, "batch-c-personalization-mobile.png"), animations: "disabled" })
    await page.getByRole("button", { name: "关闭设置", exact: true }).click()
    await page.setViewportSize({ width: 1440, height: 900 })

    await page.getByRole("tab", { name: conversationTitle, exact: true }).dblclick()
    await page.reload()
    if (!await tax.isVisible()) await openConversation()
    await expect(metrics).toHaveText(["30", "30", "40", "0", "0"])
    await tax.getByRole("spinbutton", { name: "税额 数值" }).fill("10")
    await expect(metrics).toHaveText(["35", "25", "30", "300", "50"])
    expect(turnRequests).toHaveLength(1)
    expect(legacyRequests).toHaveLength(1)

    // Restart the server on the same isolated SQLite database and use a fresh browser profile.
    const port = Number(new URL(baseUrl).port)
    await stopServer()
    await startServer(port)
    const fresh = await context.browser()!.newContext({ viewport: { width: 1440, height: 900 } })
    try {
      const restored = await fresh.newPage()
      restored.setDefaultTimeout(10000)
      const activeThread = restored.locator("[data-conversation-id]:visible")
      await restored.goto(baseUrl)
      await restored.getByRole("button", { name: "切换课程", exact: true }).click()
      await restored.getByRole("button", { name: new RegExp(title) }).click()
      await restored.getByRole("button", { name: "会话", exact: true }).click()
      await restored.getByRole("tab", { name: /^对话/ }).click()
      const createdThread = restored.waitForResponse(r => r.url() === course + "/conversations" && r.request().method() === "POST")
      await restored.getByRole("button", { name: "新建专题会话", exact: true }).click()
      const newId = (await (await createdThread).json()).id
      await expect(activeThread).toHaveAttribute("data-conversation-id", newId)
      await expect(activeThread.getByRole("button", { name: /移除资料 从量税市场均衡/ })).toBeVisible()
      await expect(activeThread.getByRole("button", { name: /移除资料 抛体运动/ })).toHaveCount(0)
      await activeThread.getByTestId("composer-model-trigger").click()
      await expect(restored.getByRole("radio", { name: "订阅回答" })).toHaveAttribute("aria-checked", "true")
      await expect(restored.getByLabel("选择订阅模型")).toHaveValue("gpt-6.2-sol")
      await expect(restored.getByRole("slider", { name: "选择推理强度", exact: true })).toHaveAttribute("aria-valuetext", "高")

      await restored.route("**/api/v1/knowledge/provider", (route) => route.fulfill({
        json: { default_provider: "offline", responses_available: false, visual_review_available: false },
      }))
      await restored.reload()
      await expect(activeThread).toHaveAttribute("data-conversation-id", newId)
      await expect(activeThread.getByTestId("composer-model-trigger")).toBeVisible()
      await activeThread.getByTestId("composer-model-trigger").click()
      await expect(restored.getByRole("radio", { name: "离线演示" })).toHaveCount(0)
      await expect(restored.getByRole("radio", { name: "模型厂商" })).toBeDisabled()
      await expect(restored.getByRole("radio", { name: "订阅回答" })).toBeDisabled()
      expect((await (await page.request.get(`${course}/composer-defaults`)).json()).provider).toBe("responses")

      await restored.getByRole("button", { name: "关闭模型菜单" }).click()
      await restored.getByRole("button", { name: "切换课程", exact: true }).click()
      await restored.getByRole("button", { name: /C 批跨课隔离/ }).click()
      const otherId = (await other.json()).id
      await restored.getByRole("button", { name: "会话", exact: true }).click()
      await restored.getByRole("tab", { name: /^对话/ }).click()
      const otherThread = restored.waitForResponse(r => r.url() === api + "/" + otherId + "/conversations" && r.request().method() === "POST")
      await restored.getByRole("button", { name: "新建专题会话", exact: true }).click()
      await expect(activeThread).toHaveAttribute("data-conversation-id", (await (await otherThread).json()).id)
      await expect(activeThread.getByTestId("composer-sources-trigger")).toBeVisible()
      await expect(restored.getByRole("button", { name: /移除资料 从量税市场均衡/ })).toHaveCount(0)
    } catch (error) {
      if (shotDir && fresh.pages().length) await fresh.pages()[0].screenshot({ path: path.join(shotDir, "failure.png") })
      throw error
    } finally {
      await fresh.close()
    }
  })
})
