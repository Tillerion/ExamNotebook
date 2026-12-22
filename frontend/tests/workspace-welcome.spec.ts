import { expect, test } from "@playwright/test"

test("C3.1 首次欢迎、设置返回、持久完成和 F1 重入", async ({ page, request }, info) => {
  const endpoint = "/api/v1/settings/welcome"
  const fresh = (await (await request.get(endpoint)).json()).status === "new"
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  const guide = page.getByRole("dialog",{name:"欢迎向导"})
  const reenter = async () => {
    await page.getByRole("button",{name:"设置",exact:true}).waitFor()
    await page.keyboard.press("F1")
    await page.getByRole("button",{name:"重新打开欢迎向导"}).click()
  }
  if (fresh) await page.getByRole("button",{name:"开始引导"}).click()
  else await reenter()
  await guide.getByText("使用已有数据").click()
  await expect(page.getByRole("button", { name:"复制为独立副本" })).toHaveAttribute("aria-pressed", "true")
  await expect(page.getByLabel("已有工作区目录")).toBeVisible()
  await page.getByText("返回向导").click()
  await guide.getByText("开始设置",{exact:true}).click()
  await expect(guide).toContainText("剩余")
  await guide.getByText("选择目录或迁移数据").click()
  await expect(page.getByTestId("storage-current-path")).toBeVisible()
  await page.getByText("返回向导").click()
  await guide.getByText("下一步",{exact:true}).click()
  const automaticCatalog: string[] = []
  page.on("request",request => {
    if (request.url().includes("/forge/models")) automaticCatalog.push(request.url())
  })
  await guide.getByRole("button",{name:"选择默认模型"}).click()
  await expect(page.getByTestId("settings-default-slots")).toBeVisible()
  expect(automaticCatalog).toEqual([])
  await expect(page.getByText("返回向导")).toBeVisible()
  await page.getByText("返回向导").click()
  await guide.getByText("下一步",{exact:true}).click()
  await expect(guide).toContainText("向量模型")
  await expect(guide.getByRole("button",{name:"稍后设置"})).toHaveCount(0)
  await page.setViewportSize({width:390,height:844})
  await expect(guide.locator(".sn-welcome-step-compact")).toContainText("第 4 / 5 步")
  await expect(guide.locator(".sn-welcome-step-compact")).toContainText("资料解析与检索")
  const detectBtn = guide.getByRole("button",{name:"检测解析器与识图能力"})
  const adjustBtn = guide.getByRole("button",{name:"调整解析与检索"})
  await expect(detectBtn).toBeInViewport()
  await expect(adjustBtn).toBeInViewport()
  await expect(guide.getByText("沿用当前配置")).toBeInViewport()
  const phoneLayout = await guide.evaluate(el => {
    const sec = el.querySelector("section")!
    const secRect = sec.getBoundingClientRect()
    const stepRect = el.querySelector(".sn-welcome-step-compact")!.getBoundingClientRect()
    const footerBtns = [...el.querySelectorAll("footer button")].map(b => b.getBoundingClientRect())
    const actionBtns = [...el.querySelectorAll(".sn-welcome-actions button")].map(b => b.getBoundingClientRect())
    return {
      scrollTop: sec.scrollTop,
      stepHeight: stepRect.height,
      footerCount: footerBtns.length,
      footerRows: new Set(footerBtns.map(r => Math.round(r.y))).size,
      actionsVisibleInSection: actionBtns.every(r => r.top >= secRect.top - 1 && r.bottom <= secRect.bottom + 1),
    }
  })
  expect(phoneLayout.scrollTop).toBe(0)
  expect(phoneLayout.stepHeight).toBeLessThan(48)
  expect(phoneLayout.footerCount).toBe(3)
  expect(phoneLayout.footerRows).toBe(1)
  expect(phoneLayout.actionsVisibleInSection).toBe(true)
  await page.screenshot({path:info.outputPath("welcome-phone.png")})
  await page.setViewportSize({width:1440,height:900})
  await detectBtn.click()
  await expect(guide).toContainText("Windows 本机 OCR",{timeout:12000})
  const desktopGaps = await guide.locator(".sn-welcome-row").evaluateAll(rows =>
    rows.map(row => {
      const cells = [...row.children]
      if (cells.length < 2) return null
      const left = cells[0].getBoundingClientRect()
      const right = cells[1].getBoundingClientRect()
      return { label: cells[0].textContent?.trim() ?? "", gap: right.left - left.right }
    }),
  )
  expect(desktopGaps.length).toBeGreaterThan(3)
  for (const item of desktopGaps) {
    expect(item).not.toBeNull()
    expect(item!.gap).toBeGreaterThanOrEqual(10)
  }
  await page.screenshot({path:info.outputPath("welcome.png")})
  await page.setViewportSize({width:390,height:844})
  await expect(detectBtn).toBeInViewport()
  await expect(adjustBtn).toBeInViewport()
  await expect(guide.getByText("沿用当前配置")).toBeInViewport()
  await guide.getByText("沿用当前配置").click()
  await guide.getByText("完成，稍后建课").click()
  await expect(guide).toHaveCount(0)
  await page.evaluate(() => localStorage.clear())
  await page.setViewportSize({width:1440,height:900})
  await page.reload()
  expect((await (await request.get(endpoint)).json()).status).toBe("completed")
  await reenter()
  await guide.getByText("跳过引导").click()
  await expect(guide).toHaveCount(0)
  expect((await (await request.get(endpoint)).json()).status).toBe("skipped")
  await expect(page.getByRole("button",{name:"开始引导"})).toHaveCount(0)
  await reenter()
  await guide.getByText("5 · 开始学习").click()
  await guide.getByRole("button",{name:"新建课程",exact:true}).click()
  const create = page.getByRole("dialog",{name:/新建课程/})
  await create.getByRole("textbox").first().fill("向导导入测试")
  await create.getByRole("button",{name:/^创建/}).click()
  await expect(create).toBeHidden()
  await expect(page.getByRole("heading", {name:"向导导入测试", exact:true})).toBeVisible()
  await expect(page.locator(".sn-sources-file-input")).toHaveCount(1)
  await reenter()
  await guide.getByText("5 · 开始学习").click()
  const chooser = page.waitForEvent("filechooser", {timeout:5000})
  await guide.getByRole("button",{name:/向「向导导入测试」导入资料/}).click()
  await (await chooser).setFiles({name:"导入.md",mimeType:"text/markdown",buffer:Buffer.from("# 离线导入")})
  await expect(page.locator("#sn-sources-pane")).toContainText("导入.md")
})
