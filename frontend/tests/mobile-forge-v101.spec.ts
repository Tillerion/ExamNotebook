import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { expect, test, type Page } from "@playwright/test"

test.use({ hasTouch: true })

async function setTheme(page: Page, theme: "light" | "dark") {
  await page.evaluate((nextTheme) => {
    document.documentElement.setAttribute("data-theme", nextTheme)
    const ws = document.querySelector(".sn-workspace")
    if (ws) ws.setAttribute("data-theme", nextTheme)
  }, theme)
  await page.waitForTimeout(80)
}

async function seedCourseAndOpenForge(
  page: Page,
  request: Parameters<Parameters<typeof test>[1]>[0]["request"],
  baseURL: string,
  title: string,
) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(created.ok()).toBeTruthy()
  const nb = await created.json()

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto("/")
  const root = page.locator(".sn-workspace")
  await expect(root).toHaveAttribute("data-fusion", "phone")

  // Switch to the created course if needed
  const switcher = page.getByRole("button", { name: "切换课程" })
  if (await switcher.isVisible()) {
    await switcher.tap()
    const item = page.getByRole("button", { name: title, exact: true })
    if (await item.isVisible()) {
      await item.tap()
    } else {
      await page.keyboard.press("Escape")
    }
  }

  const nav = page.getByRole("navigation", { name: "主导航" })
  await nav.getByRole("button", { name: "Forge", exact: true }).tap()
  await expect(page.locator(".sn-forge-two-zone .fusion-title")).toBeVisible()
  return nb.id as string
}

test("手机端 Forge 常用工具单行横滑与新建成果 3×3 严格居中（390px/412px、亮暗主题、120%缩放）", async ({
  page,
  request,
  baseURL,
}, info) => {
  const shotDir = process.env.V101_SCREENSHOT_DIR || ""
  if (shotDir) mkdirSync(shotDir, { recursive: true })
  const saveShot = async (filename: string) => {
    const outPath = shotDir ? join(shotDir, filename) : info.outputPath(filename)
    await page.screenshot({ path: outPath, animations: "disabled" })
  }

  await seedCourseAndOpenForge(page, request, baseURL!, "算法分析 · Mobile Forge")

  const grid = page.locator(".sn-forge-zone-tools .sn-forge-tool-grid").first()
  const tiles = grid.locator(".sn-forge-tool-tile")
  const feedHeader = page.locator(".sn-forge-zone-feed > div").first()

  // 1. Default 3 tools: exact 3-column single row without horizontal scroll
  await expect(tiles).toHaveCount(3)
  const baseline = await page.evaluate(() => {
    const g = document.querySelector(".sn-forge-zone-tools .sn-forge-tool-grid") as HTMLElement
    const f = document.querySelector(".sn-forge-zone-feed > div") as HTMLElement
    const gRect = g.getBoundingClientRect()
    const fRect = f.getBoundingClientRect()
    const tileRects = Array.from(g.querySelectorAll(".sn-forge-tool-tile")).map((el) =>
      el.getBoundingClientRect(),
    )
    return {
      gridHeight: gRect.height,
      scrollWidth: g.scrollWidth,
      clientWidth: g.clientWidth,
      feedTop: fRect.top,
      feedGap: fRect.top - gRect.bottom,
      tileTops: tileRects.map((r) => Math.round(r.top)),
    }
  })
  expect(baseline.scrollWidth).toBeLessThanOrEqual(baseline.clientWidth + 1)
  expect(new Set(baseline.tileTops).size).toBe(1)

  // 2. Customize to 5 tools via real UI drawer
  await page.locator('button[title="自定义常用工具"]').tap()
  const editor = page.getByRole("dialog", { name: "常用生成工具" })
  await expect(editor).toBeVisible()
  // Ensure exactly 5 tools checked: click "全部收起" then check 5 tools
  await editor.getByRole("button", { name: "全部收起" }).tap()
  const checkboxes = editor.locator('input[type="checkbox"]')
  await expect(checkboxes).toHaveCount(9)
  for (let i = 0; i < 5; i += 1) {
    await checkboxes.nth(i).check()
  }
  await editor.getByRole("button", { name: "完成" }).tap()
  await expect(editor).toBeHidden()
  await expect(tiles).toHaveCount(5)

  // Verify single-row horizontal scroll & zero downward push of 学习成果 on 390px and 412px (light & dark)
  for (const [width, height] of [
    [390, 844],
    [412, 915],
  ] as const) {
    await page.setViewportSize({ width, height })
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion", "phone")

    for (const theme of ["light", "dark"] as const) {
      await setTheme(page, theme)
      const metrics = await page.evaluate(() => {
        const g = document.querySelector(".sn-forge-zone-tools .sn-forge-tool-grid") as HTMLElement
        const f = document.querySelector(".sn-forge-zone-feed > div") as HTMLElement
        const gRect = g.getBoundingClientRect()
        const fRect = f.getBoundingClientRect()
        const cs = getComputedStyle(g)
        const tileRects = Array.from(g.querySelectorAll(".sn-forge-tool-tile")).map((el) =>
          el.getBoundingClientRect(),
        )
        const docOverflowX =
          document.documentElement.scrollWidth - document.documentElement.clientWidth
        return {
          gridHeight: gRect.height,
          gridRight: gRect.right,
          scrollWidth: g.scrollWidth,
          clientWidth: g.clientWidth,
          overflowX: cs.overflowX,
          scrollSnapType: cs.scrollSnapType,
          feedTop: fRect.top,
          feedGap: fRect.top - gRect.bottom,
          tileTops: tileRects.map((r) => Math.round(r.top)),
          tile4Left: tileRects[3]?.left ?? 0,
          tile4Right: tileRects[3]?.right ?? 0,
          docOverflowX,
        }
      })

      // Single row only (all 5 tiles share the exact same top Y)
      expect(new Set(metrics.tileTops).size).toBe(1)
      expect(metrics.gridHeight).toBeLessThanOrEqual(105)
      if (width === 390) {
        expect(Math.abs(metrics.gridHeight - baseline.gridHeight)).toBeLessThanOrEqual(2)
        expect(Math.abs(metrics.feedGap - baseline.feedGap)).toBeLessThanOrEqual(2)
      }
      // Horizontal scroll enabled, 4th card peeks at right edge, outer document has no horizontal overflow
      expect(metrics.overflowX).toBe("auto")
      expect(metrics.scrollSnapType).toContain("x")
      expect(metrics.scrollWidth).toBeGreaterThan(metrics.clientWidth + 40)
      expect(metrics.tile4Left).toBeLessThan(metrics.gridRight - 8)
      expect(metrics.tile4Right).toBeGreaterThan(metrics.gridRight)
      expect(metrics.docOverflowX).toBeLessThanOrEqual(1)

      // Verify horizontal scroll actually moves smoothly to reveal 5th tile
      const scrolledLeft = await grid.evaluate((el) => {
        el.scrollTo({ left: el.scrollWidth, behavior: "instant" as ScrollBehavior })
        return el.scrollLeft
      })
      expect(scrolledLeft).toBeGreaterThan(40)
      await grid.evaluate((el) => el.scrollTo({ left: 0, behavior: "instant" as ScrollBehavior }))

      if (width === 390) {
        await saveShot(`01-forge-home-5tools-390-${theme}.png`)
      } else {
        await saveShot(`05-forge-home-5tools-412-${theme}.png`)
      }
    }
  }

  // 3. Open "新建成果" 3×3 sheet and verify strict geometric vertical & horizontal centering
  for (const [width, height] of [
    [390, 844],
    [412, 915],
  ] as const) {
    await page.setViewportSize({ width, height })
    for (const theme of ["light", "dark"] as const) {
      await setTheme(page, theme)
      await page.getByRole("button", { name: "＋ 新建", exact: true }).tap()
      const dialog = page.getByRole("dialog", { name: "新建 Forge" })
      await expect(dialog).toBeVisible()
      const cells = dialog.locator("> div > button")
      await expect(cells).toHaveCount(9)

      const checkCentering = async () => {
        return dialog.evaluate((dlg) => {
          const btns = Array.from(dlg.querySelectorAll(":scope > div > button")) as HTMLElement[]
          return btns.map((btn) => {
            const bRect = btn.getBoundingClientRect()
            const icon = btn.querySelector("svg") as SVGElement | null
            const label = btn.querySelector("span") as HTMLElement | null
            if (!icon || !label) {
              return { ok: false, reason: "missing icon or span", text: btn.textContent || "" }
            }
            const iRect = icon.getBoundingClientRect()
            const lRect = label.getBoundingClientRect()
            const contentTop = Math.min(iRect.top, lRect.top)
            const contentBottom = Math.max(iRect.bottom, lRect.bottom)
            const contentLeft = Math.min(iRect.left, lRect.left)
            const contentRight = Math.max(iRect.right, lRect.right)
            const contentCenterY = (contentTop + contentBottom) / 2
            const cellCenterY = (bRect.top + bRect.bottom) / 2
            const contentCenterX = (contentLeft + contentRight) / 2
            const cellCenterX = (bRect.left + bRect.right) / 2
            const iconCenterX = (iRect.left + iRect.right) / 2
            const labelCenterX = (lRect.left + lRect.right) / 2
            return {
              ok: true,
              text: (label.textContent || "").trim(),
              deltaY: Math.abs(contentCenterY - cellCenterY),
              deltaX: Math.abs(contentCenterX - cellCenterX),
              iconDeltaX: Math.abs(iconCenterX - cellCenterX),
              labelDeltaX: Math.abs(labelCenterX - cellCenterX),
              labelOverflow: label.scrollWidth > label.clientWidth + 1,
              labelHeight: lRect.height,
            }
          })
        })
      }

      const geom = await checkCentering()
      expect(geom.length).toBe(9)
      for (const cell of geom) {
        expect(cell.ok).toBe(true)
        if (cell.ok) {
          expect(cell.deltaY, `${cell.text} deltaY`).toBeLessThanOrEqual(2)
          expect(cell.deltaX, `${cell.text} deltaX`).toBeLessThanOrEqual(2)
          expect(cell.iconDeltaX, `${cell.text} iconDeltaX`).toBeLessThanOrEqual(2)
          expect(cell.labelDeltaX, `${cell.text} labelDeltaX`).toBeLessThanOrEqual(2)
          expect(cell.labelOverflow, `${cell.text} overflow`).toBe(false)
          expect(cell.labelHeight, `${cell.text} single-line`).toBeLessThanOrEqual(26)
        }
      }

      if (width === 390) {
        await saveShot(`02-forge-new-sheet-390-${theme}.png`)
      } else {
        await saveShot(`06-forge-new-sheet-412-${theme}.png`)
      }

      // Also verify 120% scale on 390px light does not truncate or break centering
      if (width === 390 && theme === "light") {
        await page.evaluate(() => {
          document.documentElement.style.setProperty("--sn-scale", "1.2")
          const dlg = document.querySelector('dialog.fusion-create[aria-label="新建 Forge"]') as HTMLElement | null
          if (dlg) dlg.style.fontSize = "120%"
        })
        await page.waitForTimeout(50)
        const scaledGeom = await checkCentering()
        for (const cell of scaledGeom) {
          expect(cell.ok).toBe(true)
          if (cell.ok) {
            expect(cell.deltaY, `120% ${cell.text} deltaY`).toBeLessThanOrEqual(2)
            expect(cell.labelOverflow, `120% ${cell.text} overflow`).toBe(false)
          }
        }
        await page.evaluate(() => {
          document.documentElement.style.removeProperty("--sn-scale")
          const dlg = document.querySelector('dialog.fusion-create[aria-label="新建 Forge"]') as HTMLElement | null
          if (dlg) dlg.style.removeProperty("font-size")
        })
      }

      await dialog.getByRole("button", { name: "取消" }).tap()
      await expect(dialog).toBeHidden()
    }
  }
  expect(await feedHeader.isVisible()).toBe(true)
})
