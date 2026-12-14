// Explicit online acceptance run. npm run probe:live uses the signed-in user's plan.
import { chromium, expect } from "@playwright/test"
import { mkdir } from "node:fs/promises"
import { fileURLToPath } from "node:url"

const url = "http://127.0.0.1:8146"
const evidence = new URL("../docs/evidence/", import.meta.url)
await mkdir(evidence, { recursive: true })
const browser = await chromium.launch()

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 920 } })
  const status = async () =>
    (await page.request.get(url + "/api/v1/health")).json()
  const saved = async () =>
    (await page.request.get(url + "/api/v1/messages/verified")).text()
  const screenshot = (name) =>
    page.screenshot({
      path: fileURLToPath(new URL(name, evidence)),
      fullPage: true,
    })
  if (!(await status()).subscription_ready)
    throw Error("请先完成本机 ExamNotebook 授权。")
  await page.goto(url + "/demo")
  const generate = page.getByRole("button", { name: "使用订阅生成讲解" })
  const previous = await saved()
  await generate.click()
  await expect.poll(async () => (await status()).generating).toBe(true)
  const cancel = page.waitForResponse((r) => r.url().endsWith("/cancel"))
  await page.getByRole("button", { name: "取消请求" }).click()
  expect((await (await cancel).json()).cancelled).toBe(true)
  await expect(page.getByText("已取消本次请求。")).toBeVisible()
  await expect.poll(async () => (await status()).generating).toBe(false)
  expect(await saved()).toBe(previous)
  console.log("Cancellation confirmed by server; previous message preserved")

  const incoming = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/subscription"),
    { timeout: 98000 },
  )
  await generate.click()
  const response = await incoming
  const reply = await response.json()
  if (!response.ok())
    throw Error("Subscription HTTP " + response.status() + " " + reply.detail)
  console.log(
    JSON.stringify({
      http: response.status(),
      model: reply.model,
      elapsed_ms: reply.elapsed_ms,
      input_tokens: reply.input_tokens,
      output_tokens: reply.output_tokens,
    }),
  )
  await expect(page.locator(".provider")).toHaveText("订阅回复 · 已保存")
  await page.locator(".katex").waitFor()
  await page.locator(".plot svg").waitFor()
  console.log(
    "Rendered formula:",
    await page.locator(".formula annotation").textContent(),
  )
  await page.evaluate(() => document.fonts.ready)
  await screenshot("desktop-subscription.png")

  await page.getByRole("combobox", { name: "消息来源" }).selectOption("demo")
  await page.locator(".prose table").waitFor()
  await page.locator(".katex").waitFor()
  await screenshot("desktop-demo.png")
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole("slider", { name: "需求截距" }).press("ArrowRight")
  await expect(
    page.getByRole("img", { name: "供需曲线相交于数量 60.5、价格 20.25" }),
  ).toBeVisible()
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBe(390)
  await screenshot("mobile-slider.png")
} finally {
  await browser.close()
}
