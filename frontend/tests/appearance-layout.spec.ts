import { expect, test } from "@playwright/test"

for (const width of [390, 412]) for (const uiScale of [1, 1.2]) for (const themeMode of ["light", "dark"]) {
  test(`appearance ${width} ${uiScale} ${themeMode}`, async ({ page, request, baseURL }, info) => {
    await page.route("**/*", route => new URL(route.request().url()).origin === baseURL
      ? route.continue() : route.abort())
    const title = info.title
    const response = await request.post("/api/v1/notebooks", {
      headers: { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }, data: { title }
    })
    expect(response.ok()).toBeTruthy()
    await page.setViewportSize({ width, height: 844 })
    await page.addInitScript(prefs => localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify(prefs)),
      { themeMode, uiScale })
    const button = (name: string) => page.getByRole("button", { name, exact: true }).first()
    await page.goto("/?preview=fusion")
    await button("切换课程").click()
    await button(title).click()
    await button("设置").click()
    await page.getByRole("tab", { name: /外观/ }).first().click()
    await expect(page.locator("html")).toHaveAttribute("data-theme", themeMode)
    await expect(page.locator(".sn-workspace").first()).toHaveCSS("--sn-scale", String(uiScale))
    await page.evaluate(() => document.fonts.ready)
    for (const [name, choice, count] of [
      ["主题模式", themeMode === "light" ? "浅色" : "深色", 3],
      ["阅读背景", "羊皮纸", 4],
      ["内容阅读宽度", "舒展宽栏", 3],
    ] as const) {
      const group = page.getByRole("group", { name, exact: true })
      const options = group.getByRole("button")
      await expect(options).toHaveCount(count)
      const active = group.getByRole("button", { name: choice, exact: true })
      await active.click()
      await expect(active).toHaveAttribute("aria-pressed", "true")
      await group.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }))
      await page.waitForTimeout(350)
      const metrics = await options.evaluateAll(elements => elements.map(el => {
        const label = el.querySelector("span:not([aria-hidden])")!
        const range = new Range()
        range.selectNodeContents(label)
        const r = el.getBoundingClientRect(), t = range.getBoundingClientRect()
        const check = el.querySelector("span[aria-hidden]")!
        const mark = check.getBoundingClientRect()
        const icon = el.querySelector("svg")?.getBoundingClientRect()
        const box = el.parentElement!.getBoundingClientRect()
        const exposed = (rect: DOMRect) => el.contains(document.elementFromPoint(
          (rect.left + rect.right) / 2, (rect.top + rect.bottom) / 2))
        const selected = el.getAttribute("aria-pressed") === "true"
        return {
          label: label.textContent, selected, font: getComputedStyle(label).fontSize,
          lines: range.getClientRects().length,
          offset: Math.abs((t.left + t.right - r.left - r.right) / 2),
          clear: t.left >= (icon?.right ?? r.left) && t.right <= mark.left && mark.right <= r.right &&
            t.top >= r.top && t.bottom <= r.bottom && el.scrollWidth <= el.clientWidth + 1 &&
            r.left >= box.left && r.right <= box.right && box.left >= 0 && box.right <= innerWidth &&
            exposed(t) && (!selected || (check.textContent === "✓" && exposed(mark))),
        }
      }))
      console.log(name, JSON.stringify(metrics))
      if (uiScale === 1.2) await page.screenshot({ path: info.outputPath(name + ".png") })
      expect(metrics.filter(m => m.selected)).toHaveLength(1)
      for (const m of metrics) {
        expect.soft(m.lines, m.label!).toBe(1)
        expect.soft(m.offset, m.label!).toBeLessThanOrEqual(1)
        expect.soft(m.clear, m.label!).toBeTruthy()
      }
    }
  })
}
