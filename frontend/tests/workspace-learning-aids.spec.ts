import { citationButton } from "./citation-test-utils"
import { spawn, type ChildProcess } from "node:child_process"
import { existsSync, mkdtempSync, rmSync } from "node:fs"
import net from "node:net"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import {
  expect,
  test,
  type APIRequestContext,
  type Page,
} from "@playwright/test"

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
    .poll(async () => {
      const response = await request.get(sourcesUrl)
      expect(response.ok()).toBe(true)
      const sources: { id: string; index_status: string }[] =
        await response.json()
      return sources.find((source) => source.id === sourceId)?.index_status
    })
    .toBe("ready")
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

interface SimulatedLearningServer {
  baseURL: string
  stop: () => Promise<void>
}

const SIMULATED_LEARNING_RUNNER = String.raw`
import json, socket, sys, time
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
    "access_token": "e2e-learning-synthetic-token",
    "expires_at": time.time() + 3600,
    "sub": "e2e-learning-user",
}

def sse_completed(payload_dict):
    raw_text = json.dumps(payload_dict, ensure_ascii=False)
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp_learning_e2e",
            "status": "completed",
            "model": "gpt-5-mini-sim",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": raw_text}],
                }
            ],
            "usage": {"input_tokens": 220, "output_tokens": 180},
        },
    }
    return (
        "event: response.completed\n"
        f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")

def mock_handler(request: httpx.Request) -> httpx.Response:
    if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
        return httpx.Response(
            200,
            json={"models": [{"slug": "gpt-5-mini-sim", "visibility": "list"}]},
        )
    if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"] == []
        assert body["store"] is False
        assert body["stream"] is True
        assert body["text"]["format"]["strict"] is True
        schema_props = body["text"]["format"]["schema"]["properties"]
        # Only dispatch on the current question. The same user message can include
        # recalled course memories containing earlier fixture questions.
        last_text = body["input"][-1]["content"].split("\n\n", 1)[0]

        if "越权返回学习块" in last_text:
            assert "learning_blocks" not in schema_props
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "尝试附带未启用组件。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [
                            {
                                "kind": "quiz",
                                "title": "未授权小测",
                                "prompt": "不应通过校验的题目",
                                "options": [
                                    {"id": "A", "text": "选项 A"},
                                    {"id": "B", "text": "选项 B"},
                                ],
                                "correct_option_id": "A",
                                "explanation": "未启用功能必须被拒绝。",
                                "citation_ids": ["S1"],
                            }
                        ],
                    }
                ),
            )

        if "关闭时纯文本" in last_text:
            assert "learning_blocks" not in schema_props
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "纯文字回答：根据讲义，当需求量等于供给量时市场达到均衡，均衡价格 $P^*=20$。",
                                "citation_ids": ["S1"],
                            }
                        ]
                    }
                ),
            )

        if "示例参数演示" in last_text:
            assert "learning_blocks" in schema_props
            items = schema_props["learning_blocks"]["items"]
            assert items["properties"]["kind"]["enum"] == ["supply_demand"]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "讲义说明需求量与供给量相等时形成市场均衡。",
                                "citation_ids": ["S1"],
                            },
                            {
                                "origin": "general",
                                "markdown": "下方使用一组教学示例参数直观演示均衡移动。",
                                "citation_ids": [],
                            },
                        ],
                        "learning_blocks": [
                            {
                                "kind": "supply_demand",
                                "title": "教学示例供需演示",
                                "data_origin": "example",
                                "citation_ids": [],
                                "params": {
                                    "demand_intercept": 120,
                                    "demand_slope": 2,
                                    "supply_intercept": 20,
                                    "supply_slope": 2,
                                },
                                "caption": "提高需求截距会推高均衡价格与数量。",
                            }
                        ],
                    }
                ),
            )

        if "完整学习辅助" in last_text:
            assert "learning_blocks" in schema_props
            variants = schema_props["learning_blocks"]["items"]["anyOf"]
            assert [v["properties"]["kind"]["enum"][0] for v in variants] == [
                "chart",
                "quiz",
            ]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "根据《市场均衡讲义》，需求函数 $Q_d = 100 - 2P$ 与供给函数 $Q_s = 20 + 2P$ 在均衡价格 $P^* = 20$、均衡数量 $Q^* = 60$ 处出清。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [
                            {
                                "kind": "chart",
                                "chart_type": "line",
                                "title": "讲义价格与供需数量对照",
                                "data_origin": "course",
                                "citation_ids": ["S1"],
                                "x_label": "价格",
                                "y_label": "数量",
                                "y_unit": "件",
                                "categories": ["10元", "20元", "30元"],
                                "series": [
                                    {"name": "需求量", "values": [80, 60, 40]},
                                    {"name": "供给量", "values": [40, 60, 80]},
                                ],
                                "caption": "价格 20 元时需求量与供给量均为 60 件。",
                            },
                            {
                                "kind": "quiz",
                                "title": "随堂小测：均衡价格计算",
                                "prompt": "已知需求 Qd = 100 - 2P、供给 Qs = 20 + 2P，市场均衡价格 P* 为多少？",
                                "options": [
                                    {"id": "A", "text": "10 元"},
                                    {"id": "B", "text": "20 元"},
                                    {"id": "C", "text": "30 元"},
                                    {"id": "D", "text": "60 元"},
                                ],
                                "correct_option_id": "B",
                                "explanation": "令 100 - 2P = 20 + 2P，得 4P = 80，因此均衡价格 P* = 20 元。",
                                "citation_ids": ["S1"],
                            },
                        ],
                    }
                ),
            )

        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_completed(
                [{"origin": "general", "markdown": "默认回应", "citation_ids": []}]
            ),
        )
    return httpx.Response(404)

knowledge_provider.DEFAULT_RESPONSES_TRANSPORT = httpx.MockTransport(mock_handler)
port = int(sys.argv[1])
uvicorn.run(backend_app.app, host="127.0.0.1", port=port, log_level="warning")
`

async function startSimulatedLearningServer(): Promise<SimulatedLearningServer> {
  const port = await getFreePort()
  const sandbox = mkdtempSync(join(tmpdir(), "examnotebook-learning-e2e-"))
  const python = resolvePythonExecutable()
  const baseURL = `http://127.0.0.1:${port}`

  const stderrLines: string[] = []
  const proc: ChildProcess = spawn(
    python,
    ["-c", SIMULATED_LEARNING_RUNNER, String(port)],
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
        `Simulated learning server exited early (${proc.exitCode}): ${stderrLines.join("")}`,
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
      // Booting
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  if (!ready) {
    proc.kill()
    rmSync(sandbox, { recursive: true, force: true, maxRetries: 2 })
    throw new Error(
      `Timed out waiting for simulated learning server: ${stderrLines.join("")}`,
    )
  }

  return {
    baseURL,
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

test.describe("Phase 2 第二轮：可选学习辅助（SVG 图表、供需演示、随堂小测）", () => {
  test("v2 学习辅助兼容：越权拒绝、图表与小测本地交互、历史恢复及窄屏布局", async ({
    browser,
  }, testInfo) => {
    const server = await startSimulatedLearningServer()
    const context = await browser.newContext({ baseURL: server.baseURL })
    const page = await context.newPage()

    try {
      const origin = server.baseURL
      const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }

      await page.route("**/*", (route) => {
        const url = new URL(route.request().url())
        return url.origin === origin ? route.continue() : route.abort()
      })

      const nbRes = await context.request.post(`${origin}/api/v1/notebooks`, {
        headers,
        data: { title: "西方经济学学习辅助课" },
      })
      expect(nbRes.status()).toBe(201)
      const nb = await nbRes.json()

      const convRes = await context.request.post(
        `${origin}/api/v1/notebooks/${nb.id}/conversations`,
        { headers, data: { title: "市场均衡专题" } },
      )
      expect(convRes.status()).toBe(201)
      const conv = await convRes.json()

      const mdContent = [
        "# 市场均衡讲义",
        "",
        "当需求量等于供给量时，市场达到均衡。需求函数 Qd = 100 - 2P，供给函数 Qs = 20 + 2P，均衡价格 P* = 20，均衡数量 Q* = 60。",
        "对照表：价格 10 元时需求量 80 件、供给量 40 件；价格 20 元时需求量 60 件、供给量 60 件；价格 30 元时需求量 40 件、供给量 80 件。",
      ].join("\r\n")

      const uploadRes = await context.request.post(
        `${origin}/api/v1/notebooks/${nb.id}/sources`,
        {
          headers,
          multipart: {
            file: {
              name: "市场均衡讲义.md",
              mimeType: "text/markdown",
              buffer: Buffer.from(mdContent, "utf-8"),
            },
          },
        },
      )
      expect(uploadRes.status()).toBe(201)
      const src = await uploadRes.json()
      await waitForIndex(
        context.request,
        `${origin}/api/v1/notebooks/${nb.id}/sources`,
        src.id,
      )

      await page.setViewportSize({ width: 1440, height: 900 })
      await page.goto("/")
      await selectCourse(page, "西方经济学学习辅助课")

      // The current composer uses v4. Keep exercising v2 via the supported API and stored history.
      await page.getByRole("button", { name: "设置", exact: true }).click()
      await expect(page.getByRole("tab", { name: "学习辅助", exact: true })).toHaveCount(0)
      await page.getByRole("tab", { name: "个性化", exact: true }).click()
      await expect(page.getByRole("combobox", { name: "回答交互与图表偏好" })).toBeVisible()
      await expect(page.getByTestId("ui-preference-select").locator("option")).toHaveCount(3)
      await page.getByRole("button", { name: "关闭设置", exact: true }).click()

      await page.getByRole("button", { name: "会话", exact: true }).click()
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conv.id}"]`).getByRole("button", { name: /市场均衡专题/ }).click()

      const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
      const sendLegacy = async (question: string, requested: string[] = []) => {
        const response = await context.request.post(
          `${origin}/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`,
          { headers, data: {
            run_id: crypto.randomUUID(), question, mode: "sources_only",
            provider: "responses", selected_source_ids: [src.id],
            learning_aids: { requested, auto: [] },
          } },
        )
        expect(response.status()).toBe(200)
        return response.text()
      }

      // 2. When all disabled -> bare answer + citations, zero learning blocks
      expect(await sendLegacy("市场均衡关闭时纯文本回答")).toContain("event: completed")
      await thread.getByRole("button", { name: "更多对话操作" }).click()
      await thread.getByRole("button", { name: "刷新", exact: true }).click()
      await expect(thread).toContainText("纯文字回答：根据讲义")
      await expect(thread.locator(".sn-learning-block")).toHaveCount(0)

      // 3. Disallowed block returned by rogue upstream when disabled -> rejected, nothing saved
      const rejected = await sendLegacy("市场均衡越权返回学习块")
      expect(rejected).toContain("invalid_provider_answer")
      expect(rejected).not.toContain("event: completed")

      // 4. Send a sourced v2 explanation with an SVG chart and inline quiz.
      expect(await sendLegacy("请根据市场均衡讲义给出完整学习辅助", ["chart", "quiz"])).toContain("event: completed")
      await thread.getByRole("button", { name: "更多对话操作" }).click()
      await thread.getByRole("button", { name: "刷新", exact: true }).click()

      const chartBlock = thread.locator('[data-learning-kind="chart"]').first()
      const quizBlock = thread.locator('[data-learning-kind="quiz"]').first()

      await expect(chartBlock).toBeVisible()
      await expect(quizBlock).toBeVisible()

      // Verify zero raw HTML/script/iframe inside learning blocks
      await expect(
        thread.locator(".sn-learning-block script, .sn-learning-block iframe, .sn-learning-block a"),
      ).toHaveCount(0)

      // Let the independent composer-default save settle before tracking widget interactions.
      await expect.poll(async () => {
        const saved = await context.request.get(`${origin}/api/v1/notebooks/${nb.id}/composer-defaults`)
        return (await saved.json()).provider
      }).toBe("responses")
      // 6. Prove zero follow-up API calls during chart inspection and quiz grading.
      const localApiCalls: string[] = []
      const onRequest = (req: { url: () => string }) => {
        if (req.url().includes("/api/")) {
          localApiCalls.push(req.url())
        }
      }
      page.on("request", onRequest)

      // Chart local inspection
      await chartBlock.getByRole("button", { name: "20元", exact: true }).click()
      await expect(chartBlock).toContainText("需求量: 60 件")
      await expect(chartBlock).toContainText("供给量: 60 件")

      // Quiz select wrong -> submit -> grade -> reset -> select right -> submit -> grade
      const submitQuizBtn = quizBlock.getByRole("button", {
        name: "提交作答",
        exact: true,
      })
      await expect(submitQuizBtn).toBeDisabled()
      await expect(quizBlock).not.toContainText("回答正确")
      await quizBlock.getByRole("radio", { name: /10 元/ }).check()
      await expect(submitQuizBtn).toBeEnabled()
      await submitQuizBtn.click()
      await expect(quizBlock.locator('[data-quiz-result="incorrect"]')).toContainText(
        "回答有误，正确答案：B",
      )
      await expect(quizBlock).toContainText("因此均衡价格 P* = 20 元")

      await quizBlock.getByRole("button", { name: "重做", exact: true }).click()
      await quizBlock.getByRole("radio", { name: /20 元/ }).check()
      await quizBlock.getByRole("button", { name: "提交作答", exact: true }).click()
      await expect(quizBlock.locator('[data-quiz-result="correct"]')).toContainText(
        "回答正确",
      )

      page.off("request", onRequest)
      expect(localApiCalls).toEqual([])

      // Capture desktop screenshots showing the chart and graded quiz.
      await chartBlock.scrollIntoViewIfNeeded()
      await page.screenshot({
        path: testInfo.outputPath("learning-aids-desktop.png"),
        animations: "disabled",
      })
      await quizBlock.scrollIntoViewIfNeeded()
      await page.screenshot({
        path: testInfo.outputPath("learning-aids-quiz-desktop.png"),
        animations: "disabled",
      })

      // 7. Click optional evidence reference inside quiz -> jumps to source reader line view
      await quizBlock.getByRole("button", { name: /查看本段的/ }).click()
      await (await citationButton(thread, /定位引用 S1：市场均衡讲义\.md/)).click()
      await expect(page.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()
      await page.getByRole("button", { name: "原文行", exact: true }).click()
      await expect(page.getByRole("list", { name: "原文行视图" })).toBeVisible()
      await expect(page.getByRole("list", { name: "原文行视图" })).toContainText(
        "Qd = 100 - 2P",
      )

      // 8. Store a reply through the legacy contract and verify history still renders it.
      await page.getByRole("tab", { name: "市场均衡专题", exact: true }).click()
      const legacy = await context.request.post(
        `${origin}/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`,
        { headers, data: {
          run_id: crypto.randomUUID(),
          question: "市场均衡示例参数演示",
          mode: "mixed",
          provider: "responses",
          selected_source_ids: [src.id],
          learning_aids: { requested: [], auto: ["supply_demand"] },
        } },
      )
      expect(legacy.status()).toBe(200)
      expect(await legacy.text()).toContain("event: completed")
      await thread.getByRole("button", { name: "更多对话操作" }).click()
      await thread.getByRole("button", { name: "刷新", exact: true }).click()
      const exampleSim = thread.locator(
        '[data-learning-kind="supply_demand"][data-data-origin="example"]',
      )
      await expect(exampleSim).toBeVisible()
      await expect(exampleSim).toContainText("示例参数")
      await expect(exampleSim).toContainText("示例参数（非课程原值）")
      await expect(exampleSim.locator(".sn-journal-citation-btn")).toHaveCount(0)
      await expect(exampleSim.locator(".plot svg")).toBeVisible()
      const demandSlider = exampleSim.getByRole("slider", { name: "需求截距" })
      await demandSlider.press("Home")
      await expect(exampleSim.getByText("无有效内点解")).toBeVisible()
      await exampleSim.getByRole("button", { name: "重置参数", exact: true }).click()
      await expect(exampleSim.getByText("无有效内点解")).toHaveCount(0)

      // 9. Pin conversation & reload -> saved history restores cleanly (bare + full learning + example; quiz ungraded)
      await page.getByRole("tab", { name: "市场均衡专题" }).dblclick()
      await page.reload()
      await selectCourse(page, "西方经济学学习辅助课")
      await expect(thread).toContainText("纯文字回答：根据讲义")
      await expect(thread.locator('[data-learning-kind="chart"]')).toHaveCount(1)
      await expect(
        thread.locator('[data-learning-kind="supply_demand"]'),
      ).toHaveCount(1)
      await expect(thread.locator('[data-learning-kind="quiz"]')).toHaveCount(1)
      // No attempt storage: quiz returns to fresh unanswered state after reload
      await expect(
        thread
          .locator('[data-learning-kind="quiz"]')
          .getByRole("button", { name: "提交作答", exact: true }),
      ).toBeVisible()

      // 10. Narrow mobile (390x844) & tiny-width (320x568) layout checks + mobile screenshot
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

        const boundsOk = await thread.evaluate((root) => {
          const vw = window.innerWidth
          const blocks = Array.from(
            root.querySelectorAll<HTMLElement>(".sn-learning-block"),
          )
          return (
            blocks.length >= 3 &&
            blocks.every((el) => {
              const r = el.getBoundingClientRect()
              return r.left >= -1 && r.right <= vw + 1
            })
          )
        })
        expect(boundsOk).toBe(true)

        if (width === 390) {
          await thread
            .locator('[data-learning-kind="chart"]')
            .first()
            .scrollIntoViewIfNeeded()
          await page.screenshot({
            path: testInfo.outputPath("learning-aids-mobile.png"),
            animations: "disabled",
          })
          await thread
            .locator('[data-learning-kind="quiz"]')
            .first()
            .scrollIntoViewIfNeeded()
          await page.screenshot({
            path: testInfo.outputPath("learning-aids-sim-quiz-mobile.png"),
            animations: "disabled",
          })
        }
      }
    } finally {
      await context.close()
      await server.stop()
    }
  })
})
