import { testWithMockChat } from "./mock-openai-sse"
import { citationButton, citationForEvidence } from "./citation-test-utils"
import { execFileSync } from "node:child_process"
import { mkdtempSync, readFileSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type Page } from "@playwright/test"

const repoRoot = fileURLToPath(new URL("../..", import.meta.url))
const venvPython = join(repoRoot, ".venv", "Scripts", "python.exe")

interface FixturePaths {
  pptx: string
  docx: string
  scanned_pdf: string
  legacy_doc: string
  legacy_ppt: string
}

function generateMultimodalFixtures(outDir: string): FixturePaths {
  const stdout = execFileSync(
    venvPython,
    ["-m", "backend.tests.fixtures.multimodal_fixtures", outDir],
    { cwd: repoRoot, encoding: "utf-8" },
  )
  return JSON.parse(stdout.trim()) as FixturePaths
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

const testWithEvidence = testWithMockChat("合成多模态问答", [], (_, body) => {
  const messages = body.messages as { content: string }[]
  const question = messages.at(-1)?.content.split(/\n\[S\d+\]/)[0] ?? ""
  const target = question.includes("Q4") ? "214.8" : question.includes("学习率") ? "420"
    : question.includes("临界比值") ? "2.75" : "0.87"
  const citation = citationForEvidence(body, target)
  return { chunks: [citation ? `摘录值为 ${target}${target === "214.8" ? "万元" : ""}。[${citation}]` : "当前所选资料中没有找到足够依据。"] }
})

const testWithRtf = testWithMockChat("中文 RTF 取证", [], (_, body) => {
  const id = citationForEvidence(body, "中文73592")
  return { chunks: [id ? `找到中文标记 73592。[${id}]` : "中文标记缺失"] }
})

testWithRtf("中文 RTF 从导入到重开仍可检索本机摘录", async ({ baseURL, page, request, upstream }) => {
  const origin = new URL(baseURL!).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const title = "中文 RTF 讲义"
  const course = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(course.status()).toBe(201)
  const root = "/api/v1/notebooks/" + (await course.json()).id
  const conv = await request.post(root + "/conversations", { headers, data: { title: "中文摘录" } })
  expect(conv.status()).toBe(201)
  const { id } = await conv.json()
  await page.route("**/*", route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  await page.goto("/")
  await selectCourse(page, title)
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "中文讲义.rtf", mimeType: "application/rtf",
    buffer: Buffer.from(String.raw`{\rtf1\ansi\ansicpg936 \'d6\'d0\'ce\'c4 73592}`, "ascii"),
  })
  await expect(page.getByRole("button", { name: /中文讲义\.rtf/ }).first())
    .toContainText("可检索", { timeout: 20000 })
  async function openThread() {
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator('[data-conversation-row-id="' + id + '"]').click()
  }
  await openThread()
  const thread = page.locator('[data-conversation-id="' + id + '"]')
  await thread.getByTestId("composer-sources-trigger").click()
  const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(/中文讲义\.rtf/).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await thread.getByLabel("输入课程问题").fill("中文标记是什么？")
  await thread.getByRole("button", { name: "发送", exact: true }).click()
  await expect(thread).toContainText("找到中文标记 73592")
  expect(upstream.requests).toHaveLength(1)
  expect(citationForEvidence(upstream.requests[0].body, "中文73592")).toBeTruthy()
  await page.reload()
  await selectCourse(page, title)
  await openThread()
  const cite = await citationButton(thread, /定位引用 S\d+：中文讲义\.rtf 内置解析摘录/)
  await cite.click()
  await expect(page.getByTestId("reader-citation-unavailable")).toContainText("中文 73592")
})

const testWithLegacyEvidence = testWithMockChat("本机旧文档取证", [], (_, body) => {
  const id = citationForEvidence(body, "73592")
  return { chunks: [id ? `本页核对值 73592。[${id}]` : "未命中旧文档正文。"] }
})

testWithLegacyEvidence("本机旧版 Word 正文可索引且引用正确标记内置解析器", async ({
  baseURL, page, request, upstream,
}, testInfo) => {
  test.setTimeout(60000)
  const origin = new URL(baseURL!).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const path = testInfo.outputPath("synthetic.doc")
  const result = execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON || venvPython, ["-c", String.raw`
from pathlib import Path
import subprocess, sys
from backend.workspace.common import WorkspaceError
from backend.workspace.office_preview import discover_soffice
try:
    soffice = discover_soffice()
except WorkspaceError:
    print("not-installed")
    raise SystemExit
doc = Path(sys.argv[1])
doc.parent.mkdir(parents=True, exist_ok=True)
rtf = doc.with_suffix(".rtf")
rtf.write_bytes(br"{\rtf1\ansi Cover page for local course.\page Course evidence code 73592.}")
subprocess.run([str(soffice), "--headless", "--nologo",
                "-env:UserInstallation=" + (doc.parent / "profile").as_uri(),
                "--convert-to", "doc", "--outdir", str(doc.parent), str(rtf)],
               capture_output=True, check=True, timeout=25)
assert doc.read_bytes().startswith(bytes.fromhex("d0cf11e0a1b11ae1"))
`, path], { cwd: repoRoot, encoding: "utf-8" })
  test.skip(result.trim() === "not-installed", "生成真实二进制 DOC 需要 LibreOffice")
  await page.route("**/*", route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort())
  const title = "旧文档本机正文"
  const course = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(course.status()).toBe(201)
  const root = "/api/v1/notebooks/" + (await course.json()).id
  const conv = await request.post(root + "/conversations", { headers, data: { title: "旧格式引用" } })
  expect(conv.status()).toBe(201)
  const { id } = await conv.json()
  await page.goto("/")
  await selectCourse(page, title)
  await page.getByLabel("选择要导入的资料文件").setInputFiles(path)
  await expect(page.getByRole("button", { name: /synthetic\.doc/ }).first())
    .toContainText("可检索", { timeout: 25000 })
  const [source] = await (await request.get(root + "/sources")).json()
  expect(source.index_status).toBe("ready")
  const original = await request.get(root + "/sources/" + source.id + "/file?download=1")
  expect(await original.body()).toEqual(readFileSync(path))
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator('[data-conversation-row-id="' + id + '"]').click()
  const thread = page.locator('[data-conversation-id="' + id + '"]')
  await thread.getByTestId("composer-sources-trigger").click()
  const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(/synthetic\.doc/).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await thread.getByLabel("输入课程问题").fill("What is the course evidence code?")
  await thread.getByRole("button", { name: "发送", exact: true }).click()
  await expect(thread).toContainText("本页核对值 73592")
  expect(upstream.requests).toHaveLength(1)
  const cite = await citationButton(thread, /定位引用 S\d+：synthetic\.doc/)
  await expect(cite).toHaveAccessibleName(/内置解析第 2 页/)
  const messages = await (await request.get(root + "/conversations/" + id + "/messages")).json()
  expect(messages.at(-1).content_json.citations[0].locator).toEqual({ kind: "parsed", parser_id: "builtin", page: 2 })
  await cite.click()
  await expect(page.getByTestId("reader-citation-unavailable")).toContainText("73592")
  await expect(page.getByTestId("reader-citation-unavailable")).toContainText("内置解析第 2 页")
  await page.screenshot({ path: testInfo.outputPath("legacy-doc-citation.png"), animations: "disabled" })
})

test.describe("Phase 2 第二轮：本地图文索引、OCR 与可点击证据定位", () => {
  testWithEvidence("真实 PPTX 图表/内嵌图、DOCX 内嵌图、扫描 PDF 与旧版 .doc 支持状态及桌面/窄屏阅读验收", async ({
    baseURL,
    upstream,
    page,
    request,
  }, testInfo) => {
    test.setTimeout(90000)
    if (!baseURL) throw new Error("Playwright workspace server URL is required")
    const origin = new URL(baseURL).origin
    const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }

    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error" && !/net::ERR_FAILED/i.test(msg.text())) {
        consoleErrors.push(msg.text())
      }
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    // Block all external fetches to prove local-only extraction and rendering
    await page.route("**/*", (route) => {
      const url = new URL(route.request().url())
      return url.origin === origin ||
        url.protocol === "data:" ||
        url.protocol === "blob:"
        ? route.continue()
        : route.abort()
    })

    const fixtureDir = mkdtempSync(join(tmpdir(), "examnotebook-mm-fixtures-"))
    try {
      const fixtures = generateMultimodalFixtures(fixtureDir)

      const nbRes = await request.post(`${origin}/api/v1/notebooks`, {
        headers,
        data: { title: "图文索引实测课程" },
      })
      expect(nbRes.status()).toBe(201)
      const { id: notebookId } = await nbRes.json()

      const convRes = await request.post(
        `${origin}/api/v1/notebooks/${notebookId}/conversations`,
        { headers, data: { title: "多模态证据问答" } },
      )
      expect(convRes.status()).toBe(201)
      const { id: conversationId } = await convRes.json()

      await page.setViewportSize({ width: 1440, height: 900 })
      await page.goto(origin)
      await selectCourse(page, "图文索引实测课程")

      // 1. Upload PPTX, DOCX, scanned PDF, and legacy .doc through the real file input
      const fileInput = page.getByLabel("选择要导入的资料文件")
      await fileInput.setInputFiles([
        {
          name: "实验经费与优化.pptx",
          mimeType:
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
          buffer: readFileSync(fixtures.pptx),
        },
        {
          name: "回归诊断报告.docx",
          mimeType:
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          buffer: readFileSync(fixtures.docx),
        },
        {
          name: "边际替代率扫描件.pdf",
          mimeType: "application/pdf",
          buffer: readFileSync(fixtures.scanned_pdf),
        },
        {
          name: "旧版讲义.doc",
          mimeType: "application/msword",
          buffer: readFileSync(fixtures.legacy_doc),
        },
      ])

      const sourceList = page.getByRole("list", { name: "来源文件列表" })
      // PPTX, DOCX, and scanned PDF auto-index via durable queue to 可检索
      await expect(
        sourceList.getByRole("button", { name: /实验经费与优化\.pptx/ }),
      ).toContainText("可检索", { timeout: 25000 })
      await expect(
        sourceList.getByRole("button", { name: /回归诊断报告\.docx/ }),
      ).toContainText("可检索", { timeout: 25000 })
      await expect(
        sourceList.getByRole("button", { name: /边际替代率扫描件\.pdf/ }),
      ).toContainText("可检索", { timeout: 25000 })

      // The current indexer attempts legacy DOC conversion. This empty OLE fixture has no body.
      const legacyDocRow = sourceList.getByRole("button", { name: /旧版讲义\.doc/ })
      await expect(legacyDocRow).not.toContainText("索引中", { timeout: 30000 })
      await expect(legacyDocRow).toContainText("无文本")
      await expect(page.getByRole("group", { name: "旧版讲义.doc 索引操作" }).getByRole("button")).toBeEnabled()
      const sourcesUrl = `${origin}/api/v1/notebooks/${notebookId}/sources`
      const sources = await (await request.get(sourcesUrl)).json()
      const legacy = sources.find((s: { filename: string }) => s.filename === "旧版讲义.doc")
      expect(legacy.index_status).toBe("no_text")
      const original = await request.get(`${sourcesUrl}/${legacy.id}/file?download=1`)
      expect(original.status()).toBe(200)
      expect(await original.body()).toEqual(readFileSync(fixtures.legacy_doc))

      // 2. Open conversation -> test strict source scoping (select ONLY PPTX, ask DOCX question -> insufficient)
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conversationId}"]`).click()

      const thread = page.locator(`[data-conversation-id="${conversationId}"]`)
      const selectSources = thread.getByTestId("composer-sources-trigger")
      await selectSources.click()
      const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
      await picker.getByRole("radio", { name: "仅限资料" }).click()
      await expect(picker).not.toContainText("旧版讲义.doc")
      await picker.getByLabel(/实验经费与优化\.pptx/).check()

      await picker.getByLabel(/回归诊断报告\.docx/).uncheck()
      await picker.getByLabel(/边际替代率扫描件\.pdf/).uncheck()
      const closePicker = picker.getByRole("button", { name: "关闭资料选择菜单" })
      await closePicker.click()
      const input = thread.getByLabel("输入课程问题")
      const sendBtn = thread.getByRole("button", { name: "发送", exact: true })

      await input.fill("回归残差诊断图的样本容量和调整判定系数是多少？")
      await sendBtn.click()
      await expect(thread).toContainText("当前所选资料中没有找到足够依据")

      // 3. Now select all three ready multimodal sources
      for (const call of upstream.requests) {
        expect(citationForEvidence(call.body, "0.87")).toBeUndefined()
        expect(JSON.stringify(call.body.messages)).not.toContain("回归诊断报告.docx")
      }
      await selectSources.click()
      await expect(picker.getByRole("checkbox", { checked: true })).toHaveCount(1)
      await picker.getByLabel(/回归诊断报告\.docx/).check()
      await picker.getByLabel(/边际替代率扫描件\.pdf/).check()

      await closePicker.click()

      // 3a. Editable PPTX native chart value -> opens Slide 2 in PdfCanvasViewer
      await input.fill("2026年各季度实验经费统计中华东实验室Q4是多少万元？")
      await sendBtn.click()
      const chartCit = await citationButton(thread, /定位引用 S\d：实验经费与优化\.pptx 第 2 页幻灯片 · 图表/)
      await expect(chartCit).toBeVisible()
      await expect(thread).toContainText("214.8万元")
      await chartCit.click()
      await expect(page.getByLabel("实验经费与优化.pptx 第 2 页", { exact: true })).toBeVisible({
        timeout: 20000,
      })
      await expect(page.getByTestId("reader-citation-located")).toContainText(
        "第 2 页幻灯片 · 图表",
      )
      await expect(page.getByTestId("reader-citation-context")).toContainText("214.8万元")

      // 3b. PPTX embedded image OCR -> opens actual embedded PNG + can switch to slide 3
      await page.getByRole("tab", { name: "多模态证据问答", exact: true }).click()
      await input.fill("实验三截图的梯度下降学习率和总收敛轮次是多少？")
      await sendBtn.click()
      const pptImgCit = await citationButton(thread, /定位引用 S\d：实验经费与优化\.pptx 第 3 页幻灯片 · 图片/)
      await expect(pptImgCit).toBeVisible()
      await pptImgCit.click()
      const pptEvidenceImg = page.getByTestId("reader-evidence-image")
      await expect(pptEvidenceImg).toBeVisible()
      await expect
        .poll(() =>
          pptEvidenceImg.evaluate(
            (el) => (el as HTMLImageElement).complete && (el as HTMLImageElement).naturalWidth > 0,
          ),
        )
        .toBe(true)
      await expect(page.getByTestId("reader-evidence-context")).toContainText("实验三参数面板截图")
      await expect(page.getByTestId("reader-evidence-context")).toContainText("420")
      await page.getByRole("button", { name: "第 3 页幻灯片", exact: true }).click()
      await expect(page.getByLabel("实验经费与优化.pptx 第 3 页", { exact: true })).toBeVisible({
        timeout: 20000,
      })

      // 3c. DOCX embedded image OCR -> opens actual embedded PNG + honest no-guessed-page context
      await page.getByRole("tab", { name: "多模态证据问答", exact: true }).click()
      await input.fill("回归残差诊断图的样本容量和调整判定系数是多少？")
      await sendBtn.click()
      const docxImgCit = await citationButton(thread, /定位引用 S\d：回归诊断报告\.docx 文档第 \d+ 处 · 图片/)
      await expect(docxImgCit).toBeVisible()
      await docxImgCit.click()
      const docxEvidenceImg = page.getByTestId("reader-evidence-image")
      await expect(docxEvidenceImg).toBeVisible()
      await expect
        .poll(() =>
          docxEvidenceImg.evaluate(
            (el) => (el as HTMLImageElement).complete && (el as HTMLImageElement).naturalWidth > 0,
          ),
        )
        .toBe(true)
      await expect(page.getByTestId("reader-evidence-context")).toContainText("未猜测页码")
      await expect(page.getByTestId("reader-evidence-context")).toContainText("0.87")

      // Desktop screenshot showing DOCX embedded image evidence + context + source list statuses
      await page.screenshot({
        path: testInfo.outputPath("multimodal-desktop.png"),
        animations: "disabled",
      })

      // 3d. Actual scanned PDF page OCR -> opens physical page 2 in PdfCanvasViewer
      await page.getByRole("tab", { name: "多模态证据问答", exact: true }).click()
      await input.fill("边际替代率递减规律的实测临界比值是多少？")
      await sendBtn.click()
      const scanCit = await citationButton(thread, /定位引用 S\d：边际替代率扫描件\.pdf 第 2 页/)
      await expect(scanCit).toBeVisible()
      await scanCit.click()
      await expect(page.getByLabel("边际替代率扫描件.pdf 第 2 页", { exact: true })).toBeVisible({
        timeout: 20000,
      })
      await expect(page.getByTestId("reader-citation-located")).toContainText("引用第 2 页")

      // 4. Narrow layout (390x844) verification on DOCX embedded image evidence: no horizontal overflow
      await page.setViewportSize({ width: 390, height: 844 })
      await page.getByRole("tab", { name: "多模态证据问答", exact: true }).click()
      await docxImgCit.click()
      await expect(page.getByTestId("reader-evidence-image")).toBeVisible()
      const locatedPill = page.getByTestId("reader-citation-located")
      await expect(locatedPill).toBeVisible()
      await expect
        .poll(() =>
          page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
        )
        .toBe(true)
      await page.screenshot({
        path: testInfo.outputPath("multimodal-mobile.png"),
        animations: "disabled",
      })

      // 5. Delete DOCX -> clicking historical DOCX image citation falls back to retained snapshot excerpt
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.getByRole("tab", { name: /^来源/ }).click()
      await page.getByRole("button", { name: "删除 回归诊断报告.docx", exact: true }).click()
      const confirmDialog = page.getByRole("alertdialog", { name: "删除资料" })
      await expect(confirmDialog).toBeVisible()
      await confirmDialog.getByRole("button", { name: "确认删除", exact: true }).click()
      await expect(confirmDialog).toBeHidden()

      await page.getByRole("tab", { name: "多模态证据问答", exact: true }).click()
      await docxImgCit.click()
      const unavailable = page.getByTestId("reader-citation-unavailable")
      await expect(unavailable).toBeVisible()
      await expect(unavailable).toContainText("原文位置不可用")
      await expect(unavailable).toContainText("回归诊断报告.docx")
      await expect(unavailable).toContainText("0.87")

      for (const target of ["214.8", "420", "0.87", "2.75"]) {
        expect(upstream.requests.some(call => citationForEvidence(call.body, target))).toBe(true)
      }
      expect(pageErrors).toEqual([])
      expect(consoleErrors).toEqual([])
    } finally {
      rmSync(fixtureDir, { recursive: true, force: true, maxRetries: 2 })
    }
  })
})
