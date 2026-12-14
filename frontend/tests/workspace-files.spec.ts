import { confirmMigration } from "./storage-migration-check"
import { expect, test } from "@playwright/test"
import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"

test("导入资料、阅读并迁移工作区", async ({ page, request, browser }, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const setup = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "课程资料验收" },
  })
  expect(setup.status()).toBe(201)
  const course = await setup.json()
  const sources = `/api/v1/notebooks/${course.id}/sources`
  expect((await request.get(sources)).ok()).toBeTruthy()

  const fixture = await browser.newPage({ viewport: { width: 480, height: 320 } })
  await fixture.setContent(`
    <h1>ExamNotebook synthetic fixture</h1>
    <p>First page of the test document.</p>
    <section style="break-before: page"><h2>Second page</h2></section>
  `)
  const pdf = readFileSync(new URL("../../docs/fixtures/phase1-reading-sample.pdf", import.meta.url))
  const image = await fixture.screenshot()
  await fixture.close()

  await page.goto("/")
  const upload = page.getByLabel("选择要导入的资料文件")
  const markdown = Buffer.from("# 市场均衡复习\n\n需求量等于供给量。\n")
  await upload.setInputFiles({ name: "市场均衡.md", mimeType: "text/markdown", buffer: markdown })
  await expect(page.getByRole("heading", { name: "市场均衡复习" })).toBeVisible()

  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  const handoutRow = sourceList.getByRole("button", { name: /handout\.pdf/ })
  const photoRow = sourceList.getByRole("button", { name: /photo\.png/ })
  await upload.setInputFiles([
    { name: "handout.pdf", mimeType: "application/pdf", buffer: pdf },
    { name: "photo.png", mimeType: "image/png", buffer: image },
  ])
  await expect(handoutRow).toBeVisible()
  await expect(photoRow).toBeVisible()
  await expect(page.getByRole("heading", { name: "市场均衡复习" })).toBeVisible()
  const filter = page.getByLabel("按文件名筛选来源")
  await filter.fill("HANDOUT")
  await expect(sourceList.getByRole("button")).toHaveCount(1)
  await handoutRow.click()
  await filter.fill("")
  const nextPage = page.getByRole("button", { name: "下一页", exact: true })
  await expect(nextPage).toBeEnabled()
  await nextPage.click()
  await nextPage.click()
  await nextPage.click()
  await expect(page.getByLabel("当前页码")).toHaveValue("4")
  await expect(page.getByLabel("handout.pdf 第 4 页")).toBeVisible()
  await page.getByRole("button", { name: "放大", exact: true }).click()
  await expect(page.getByRole("button", { name: "重置缩放" })).toBeVisible()

  await photoRow.click()
  const photo = page.getByRole("img", { name: "photo.png" })
  await expect.poll(() => photo.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBeGreaterThan(0)
  await page.getByRole("button", { name: "放大图片", exact: true }).click()

  const csv = Array.from({ length: 103 }, (_, i) => `项目 ${i},${i * 2}`).join("\n")
  await upload.setInputFiles({ name: "example.csv", mimeType: "text/csv", buffer: Buffer.from(csv) })
  await expect(page.getByRole("cell", { name: "项目 0", exact: true })).toBeVisible()
  await page.getByRole("button", { name: "下一页行", exact: true }).click()
  await expect(page.getByRole("cell", { name: "项目 100", exact: true })).toBeVisible()

  await upload.setInputFiles({ name: "review.txt", mimeType: "text/plain", buffer: Buffer.from("本地原件阅读") })
  await expect(page.getByText("本地原件阅读", { exact: true })).toBeVisible()

  const details = await request.get(sources)
  expect(details.ok()).toBeTruthy()
  const registered = await details.json()
  const original = registered.find((item: { filename: string }) => item.filename === "市场均衡.md")
  expect(original).toBeTruthy()

  const storage = await request.get("/api/v1/settings/storage")
  expect(storage.ok()).toBeTruthy()
  const current = (await storage.json()).path as string
  expect(current).toContain("examnotebook-e2e-")
  const target = join(dirname(dirname(current)), "relocated")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "存储", exact: true }).click()
  await page.getByLabel("目标数据目录").fill(target)
  await confirmMigration(page, target, sources)
  await expect(page.getByTestId("storage-current-path")).toHaveText(target)

  const persisted = await request.get(`${sources}/${original.id}/file?download=1`)
  expect(persisted.status()).toBe(200)
  expect(await persisted.body()).toEqual(markdown)

  const handout = registered.find((item: { filename: string }) => item.filename === "handout.pdf")
  expect(handout).toBeTruthy()
  const persistedPdf = await request.get(`${sources}/${handout.id}/file?download=1`)
  expect(persistedPdf.status()).toBe(200)
  expect(await persistedPdf.body()).toEqual(pdf)

  await page.reload()
  await handoutRow.click()
  await expect(page.getByLabel("当前页码")).toHaveValue("4")
  await expect(page.getByLabel("handout.pdf 第 4 页")).toBeVisible()
})

test("迁移遇到占用保留原目录与目标，用户重试后再切换", async ({page, request, baseURL}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const nb = await (await request.post("/api/v1/notebooks", {headers, data:{title:"迁移重试"}})).json()
  const sources = "/api/v1/notebooks/" + nb.id + "/sources"
  const target = join(info.config.metadata.storageSandbox as string, "busy-retry")
  await page.goto("/")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", {name:"存储", exact:true}).click()
  await page.getByLabel("目标数据目录").fill(target)
  let refused = false
  await page.route("**/api/v1/settings/storage", async route => {
    if (route.request().method() !== "PUT" || refused) return route.continue()
    refused = true
    await route.fulfill({ status: 409, json: {
      detail: {code:"workspace_busy", message:"工作区正被其他请求占用，请稍后再试迁移。"},
    }})
  })
  await confirmMigration(page, target, sources)
  expect(refused).toBe(true)
  expect((await (await request.get("/api/v1/settings/storage")).json()).path).toBe(target)
  expect((await request.get(sources)).ok()).toBe(true)
})
