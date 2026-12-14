import { expect, test } from "@playwright/test"

test.describe("Generative UI v4 Playground (/playground/genui)", () => {
  test("verifies all 13 scenarios, sandbox isolation, Mermaid, Three.js, ECharts, scroll lock, dark mode, and reload restore", async ({
    page,
  }) => {
    const pageErrors: string[] = []
    const cspOrSandboxErrors: string[] = []
    const externalRequests: string[] = []

    page.on("pageerror", (err) => pageErrors.push(err.message))
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        const text = msg.text()
        if (/Refused to|Content Security Policy/i.test(text) && !/local\.adguard\.org/i.test(text)) {
          cspOrSandboxErrors.push(text)
        }
      }
    })
    page.on("request", (req) => {
      const url = req.url()
      if (
        /^https?:\/\//i.test(url) &&
        !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//i.test(url) &&
        !/local\.adguard\.org/i.test(url)
      ) {
        externalRequests.push(url)
      }
    })

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/playground/genui", { waitUntil: "domcontentloaded" })
    await expect(page.getByTestId("genui-playground")).toBeVisible()

    // 1. Cycle through all 13 scenarios on desktop light mode and assert zero crashes
    const scenarioButtons = page.locator("[data-scenario-id]")
    const count = await scenarioButtons.count()
    expect(count).toBe(13)

    for (let i = 0; i < count; i += 1) {
      await scenarioButtons.nth(i).click()
      await expect(page.getByTestId("playground-message-card")).toBeVisible()
    }

    // 2. Scenario 03: CoordinatePlot + Slider live local calculation
    await page.locator('[data-scenario-id="03-supply-demand"]').click()
    await expect(page.getByTestId("playground-message-card")).toContainText("25 件")
    const slider03 = page.locator('input[type="range"]').first()
    await slider03.fill("140")
    await slider03.dispatchEvent("change")
    await expect(page.getByTestId("playground-message-card")).toContainText("30 件")

    // 3. Scenario 08: Dual-spec shared StateStore + ECharts
    await page.locator('[data-scenario-id="08-multi-spec-linked"]').click()
    await expect(page.getByTestId("playground-message-card")).toContainText("300 元")
    await expect(page.locator('[data-v4-component="Chart"] canvas')).toBeVisible()
    const slider08 = page.locator('input[type="range"]').first()
    await slider08.fill("160")
    await slider08.dispatchEvent("change")
    await expect(page.getByTestId("playground-message-card")).toContainText("360 元")

    // 4. Scenario 09: Level 3 KaTeX + ECharts offline injection inside strict sandbox
    await page.locator('[data-scenario-id="09-physics-oscilloscope"]').click()
    const frame09 = page.frameLocator('iframe.sn-v4-sandbox-iframe').first()
    await expect(frame09.locator("#eq .katex")).toBeVisible({ timeout: 10000 })
    await expect(frame09.locator("#plot canvas")).toBeVisible({ timeout: 10000 })

    // 5. Scenario 10: Resilience + Sandbox isolation + State persistence across reload
    await page.locator('[data-scenario-id="10-resilience-sandbox"]').click()
    await expect(page.getByTestId("playground-message-card")).toContainText("UnknownBrokenComponent")
    await expect(page.getByTestId("playground-message-card")).toContainText("局部隔离生效")
    const frame10 = page.frameLocator('iframe.sn-v4-sandbox-iframe').first()
    await expect(frame10.locator('[data-sandbox-isolated="true"]')).toBeVisible({ timeout: 10000 })
    await expect(frame10.locator("#sec")).toContainText("parent.document 拦截=true | localStorage 拦截=true")

    const toggleSwitch = page.locator('[data-v4-component="Toggle"] button[role="switch"]')
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "true")
    await toggleSwitch.click()
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "false")
    await page.reload({ waitUntil: "domcontentloaded" })
    await expect(page.locator('[data-v4-component="Toggle"] button[role="switch"]')).toHaveAttribute(
      "aria-checked",
      "false",
    )

    // 6. Scenario 11: Local offline Mermaid ER & Sequence diagrams
    await page.locator('[data-scenario-id="11-mermaid-db"]').click()
    const diagrams = page.locator('[data-v4-component="MermaidDiagram"]')
    await expect(diagrams).toHaveCount(2)
    for (const diagram of await diagrams.all()) {
      const chart = diagram.locator(".sn-v4-mermaid-svg-wrap > svg")
      await expect(chart).toHaveCount(1, { timeout: 10000 })
      await expect(chart).toBeVisible()
    }

    // 7. Scenario 12: Three.js + KaTeX offline injection
    await page.locator('[data-scenario-id="12-threejs-3d"]').click()
    const frame12 = page.frameLocator('iframe.sn-v4-sandbox-iframe').first()
    await expect(frame12.locator("#eq3d .katex")).toBeVisible({ timeout: 10000 })
    await expect(frame12.locator("#stage3d")).toBeVisible()

    // 8. Scenario 13: StepScaffold + BoundaryCard + ClarifyCard
    await page.locator('[data-scenario-id="13-pedagogy-suite"]').click()
    await expect(page.getByTestId("playground-message-card")).toContainText("已展开 1 / 3 步")
    await page.getByRole("button", { name: /展开下一步/ }).click()
    await expect(page.getByTestId("playground-message-card")).toContainText("已展开 2 / 3 步")
    await page.locator(".sn-v4-clarify-opt").first().click()
    await expect(page.locator(".sn-pg-followup-banner")).toContainText("已选择澄清项")

    // 9. High-frequency anti-flicker streaming & scroll-up lock check
    await page.locator('[data-scenario-id="02-math-currency"]').click()
    await page.getByRole("button", { name: "高频防屏闪压测" }).click()
    const scrollStage = page.getByTestId("playground-scroll-stage")
    await expect(page.getByTestId("playground-history-filler")).toBeVisible()
    await scrollStage.evaluate((el) => {
      el.scrollTop = 10
      el.dispatchEvent(new Event("scroll"))
    })
    await page.waitForTimeout(250)
    const scrollTopDuringStream = await scrollStage.evaluate((el) => el.scrollTop)
    expect(scrollTopDuringStream).toBeLessThan(80)
    await expect(page.getByRole("status").first()).toContainText("流式完成", { timeout: 15000 })

    // 10. Dark theme & 390px narrow mobile viewport zero horizontal overflow
    await page.getByRole("button", { name: /切换暗色主题/ }).click()
    await expect(page.getByTestId("genui-playground")).toHaveAttribute("data-theme", "dark")
    await page.setViewportSize({ width: 390, height: 844 })
    await page.locator('[data-scenario-id="13-pedagogy-suite"]').click()
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    )
    expect(hasOverflow).toBe(false)

    expect(externalRequests).toEqual([])
    expect(cspOrSandboxErrors).toEqual([])
    expect(pageErrors).toEqual([])
  })
})
