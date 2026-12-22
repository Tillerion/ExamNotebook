import { expect, test } from "@playwright/test"

for (const uiScale of [1, 1.25, 1.5]) for (const themeMode of ["light", "dark"]) {
  test("设置搜索固定 " + themeMode + " " + uiScale, async ({page,baseURL},info) => {
    await page.setViewportSize({width:1440, height:650})
    await page.route("**/*", route => new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort())
    await page.addInitScript(prefs => localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify(prefs)),
      {themeMode,uiScale})
    await page.goto("/")
    await page.getByRole("button",{name:"设置",exact:true}).first().click()
    await expect(page.locator("html")).toHaveAttribute("data-theme",themeMode)
    await expect(page.locator(".sn-workspace").first()).toHaveAttribute("data-scale",String(uiScale))
    const nav = page.locator(".sn-settings-nav")
    const list = nav.getByRole("tablist")
    const search = nav.getByRole("searchbox")
    const tabs = list.getByRole("tab")
    await expect(search).toBeVisible()
    await page.evaluate(() => document.fonts.ready)
    const shot = (name:string) => page.screenshot({animations:"disabled",path:info.outputPath(name+".png")})
    const y = (await search.boundingBox())!.y
    const visible = async () => {
      expect((await search.boundingBox())!.y).toBeCloseTo(y, 0)
      expect(await list.evaluate(el => {
        const r = el.getBoundingClientRect()
        const b = document.activeElement!.getBoundingClientRect()
        return b.top >= r.top + 2 && b.bottom <= r.bottom - 2
      })).toBe(true)
    }
    const count = await tabs.count()
    expect(count).toBeGreaterThan(4)
    await list.evaluate(el => { el.scrollTop = el.scrollHeight })
    await tabs.last().focus()
    await visible()
    await shot("bottom")
    await page.keyboard.press("ArrowDown")
    await expect(tabs.first()).toBeFocused()
    await visible()
    await page.keyboard.press("ArrowUp")
    await expect(tabs.last()).toBeFocused()
    await visible()
    await shot("keyboard")
    for (let i = count - 2; i >= 0; i--) {
      await page.keyboard.press("ArrowUp")
      await expect(tabs.nth(i)).toBeFocused()
      await visible()
    }
    await search.fill("模型")
    await expect(tabs).not.toHaveCount(count)
    await expect(list.getByRole("tab",{name:"模型与厂商"})).toBeInViewport()
    await shot("search")
    await search.fill("")
    await expect(tabs).toHaveCount(count)
    await expect(search).toBeFocused()
    expect((await search.boundingBox())!.y).toBeCloseTo(y,0)
    await shot("clear")
  })
}
