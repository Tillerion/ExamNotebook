import { expect, test } from "@playwright/test"

test.describe("Item 114: desktop global Ctrl+wheel/hotkey uiScale sync & mobile 4-layer anti-pinch", () => {
  test("desktop 1440x900: outer Ctrl+wheel & Ctrl++/Ctrl+-/Ctrl+0 sync Settings + HUD, center TabZoomBoundary stays local", async ({
    page,
    request,
    baseURL,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const courseResp = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "缩放同步验收课程" },
    })
    expect(courseResp.ok()).toBeTruthy()
    const { id } = await courseResp.json()

    const sourceResp = await request.post(`/api/v1/notebooks/${id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "lecture-notes.txt",
          mimeType: "text/plain",
          buffer: Buffer.from("第一章 概率与统计基础\n".repeat(40), "utf-8"),
        },
      },
    })
    expect(sourceResp.ok()).toBeTruthy()

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")

    const workspace = page.locator(".sn-workspace")
    await expect(workspace).toHaveAttribute("data-scale", "1")

    const sourcesPane = page.locator(".sn-pane-sources")
    await expect(sourcesPane).toBeVisible()

    // 1. Ctrl+wheel up twice on Sources pane -> 100% -> 105% -> 110%
    const wheelResult = await sourcesPane.evaluate((el) => {
      const results: boolean[] = []
      for (let i = 0; i < 2; i += 1) {
        const ev = new WheelEvent("wheel", {
          deltaY: -120,
          ctrlKey: true,
          bubbles: true,
          cancelable: true,
        })
        el.dispatchEvent(ev)
        results.push(ev.defaultPrevented)
      }
      return results
    })
    expect(wheelResult).toEqual([true, true])
    await expect(workspace).toHaveAttribute("data-scale", "1.1")

    const hud = page.getByTestId("ui-scale-hud")
    await expect(hud).toHaveAttribute("data-visible", "true")
    await expect(hud).toContainText("界面缩放")
    await expect(hud).toContainText("110%")

    // 2. Open Settings -> verify WorkspaceScaleControl matches 110% immediately
    await page.getByRole("button", { name: "设置", exact: true }).click()
    const slider = page.getByRole("slider", { name: "界面缩放", exact: true })
    const spin = page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true })
    await expect(slider).toHaveValue("110")
    await expect(spin).toHaveValue("110")

    // 3. Even while spinbutton holds focus, Ctrl+=, Ctrl+-, Ctrl+0 live-sync Settings & HUD
    await spin.focus()
    await page.keyboard.press("Control+Equal")
    await expect(workspace).toHaveAttribute("data-scale", "1.2")
    await expect(slider).toHaveValue("120")
    await expect(spin).toHaveValue("120")
    await expect(hud).toContainText("120%")

    await page.keyboard.press("Control+Minus")
    await expect(workspace).toHaveAttribute("data-scale", "1.1")
    await expect(spin).toHaveValue("110")

    await page.keyboard.press("Control+Digit0")
    await expect(workspace).toHaveAttribute("data-scale", "1")
    await expect(slider).toHaveValue("100")
    await expect(spin).toHaveValue("100")
    await expect(hud).toContainText("100%")

    await page.getByRole("button", { name: "关闭设置" }).click()

    // 4. Open a center source tab inside TabZoomBoundary -> Ctrl+wheel zooms ONLY the tab
    await page.locator(".sn-sources-row").filter({ hasText: "lecture-notes.txt" }).click()
    const boundary = page.locator('[data-tab-zoom-boundary="true"][data-tab-zoom-enabled="true"]').first()
    await expect(boundary).toBeVisible()

    const beforeLocalZoom = await boundary.getAttribute("data-tab-zoom")
    const centerWheelPrevented = await boundary.evaluate((el) => {
      const target = el.querySelector(".sn-tab-zoom-surface") ?? el
      const ev = new WheelEvent("wheel", {
        deltaY: -120,
        ctrlKey: true,
        bubbles: true,
        cancelable: true,
      })
      target.dispatchEvent(ev)
      return ev.defaultPrevented
    })
    expect(centerWheelPrevented).toBe(true)

    const afterLocalZoom = await boundary.getAttribute("data-tab-zoom")
    expect(Number(afterLocalZoom)).not.toBe(Number(beforeLocalZoom))
    // Global uiScale must stay untouched at 100%
    await expect(workspace).toHaveAttribute("data-scale", "1")

    await page.getByRole("button", { name: "设置", exact: true }).click()
    await expect(page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true })).toHaveValue("100")
  })

  test("mobile 390x844: viewport lock, pan-x pan-y touchAction on outer views, single-finger scroll ok, 2-finger pinch blocked", async ({
    browser,
    request,
    baseURL,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const courseResp = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "移动端防捏合验收" },
    })
    expect(courseResp.ok()).toBeTruthy()
    const { id } = await courseResp.json()

    // Seed enough sources to ensure real vertical scrolling on 390x844
    for (let i = 1; i <= 14; i += 1) {
      const res = await request.post(`/api/v1/notebooks/${id}/sources`, {
        headers,
        multipart: {
          file: {
            name: `note-${String(i).padStart(2, "0")}.txt`,
            mimeType: "text/plain",
            buffer: Buffer.from(`第 ${i} 讲 重点梳理\n`, "utf-8"),
          },
        },
      })
      expect(res.ok()).toBeTruthy()
    }

    const context = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      baseURL,
    })
    const page = await context.newPage()
    try {
      await page.goto("/")

      // 1. Check HTML viewport meta
      const viewportContent = await page.locator('meta[name="viewport"]').getAttribute("content")
      expect(viewportContent).toContain("maximum-scale=1")
      expect(viewportContent).toContain("user-scalable=no")

      const nav = page.getByRole("navigation", { name: "主导航" })
      await expect(nav).toBeVisible()

      // 2. Check Sources view (来源页)
      await nav.getByRole("button", { name: "来源", exact: true }).tap()
      const sourcesPanel = page.locator(".sn-sources-panel")
      await expect(sourcesPanel).toBeVisible()

      const sourcesCheck = await page.evaluate(() => {
        const htmlTa = getComputedStyle(document.documentElement).touchAction
        const bodyTa = getComputedStyle(document.body).touchAction
        const wsEl = document.querySelector(".sn-workspace")!
        const wsTa = getComputedStyle(wsEl).touchAction
        const paneEl = document.querySelector(".sn-pane-sources")!
        const paneTa = getComputedStyle(paneEl).touchAction
        const panelEl = document.querySelector(".sn-sources-panel")!
        const panelTa = getComputedStyle(panelEl).touchAction

        // Two-finger touchmove on SourcesPanel -> must be prevented
        const twoFinger = new Event("touchmove", { bubbles: true, cancelable: true })
        Object.defineProperty(twoFinger, "touches", {
          value: [
            { identifier: 1, clientX: 80, clientY: 220, target: panelEl },
            { identifier: 2, clientX: 220, clientY: 220, target: panelEl },
          ],
        })
        panelEl.dispatchEvent(twoFinger)

        // Single-finger touchmove on SourcesPanel -> must NOT be prevented
        const oneFinger = new Event("touchmove", { bubbles: true, cancelable: true })
        Object.defineProperty(oneFinger, "touches", {
          value: [{ identifier: 1, clientX: 120, clientY: 260, target: panelEl }],
        })
        panelEl.dispatchEvent(oneFinger)

        // Safari gesturestart -> must be prevented
        const gesture = new Event("gesturestart", { bubbles: true, cancelable: true })
        panelEl.dispatchEvent(gesture)

        return {
          htmlTa,
          bodyTa,
          wsTa,
          paneTa,
          panelTa,
          twoFingerPrevented: twoFinger.defaultPrevented,
          oneFingerPrevented: oneFinger.defaultPrevented,
          gesturePrevented: gesture.defaultPrevented,
        }
      })

      expect(sourcesCheck.htmlTa).toBe("pan-x pan-y")
      expect(sourcesCheck.bodyTa).toBe("pan-x pan-y")
      expect(sourcesCheck.wsTa).toBe("pan-x pan-y")
      expect(sourcesCheck.paneTa).toBe("pan-x pan-y")
      expect(sourcesCheck.panelTa).toBe("pan-x pan-y")
      expect(sourcesCheck.twoFingerPrevented).toBe(true)
      expect(sourcesCheck.oneFingerPrevented).toBe(false)
      expect(sourcesCheck.gesturePrevented).toBe(true)

      // Verify single-finger vertical scrolling works on Sources list
      const scrollCheck = await page.evaluate(() => {
        const scroller = document.querySelector<HTMLElement>(".sn-sources-list-scroll")
        if (!scroller) return { scrollable: false, before: 0, after: 0 }
        const before = scroller.scrollTop
        scroller.scrollTop = 120
        return {
          scrollable: scroller.scrollHeight > scroller.clientHeight,
          before,
          after: scroller.scrollTop,
        }
      })
      if (scrollCheck.scrollable) {
        expect(scrollCheck.after).toBeGreaterThan(scrollCheck.before)
      }

      // 3. Check Chat / Main pane (对话)
      await nav.getByRole("button", { name: "对话", exact: true }).tap()
      const mainTa = await page.locator(".sn-pane-main").evaluate((el) => getComputedStyle(el).touchAction)
      expect(mainTa).toBe("pan-x pan-y")
      expect(mainTa).not.toContain("pinch-zoom")

      // 4. Check Forge pane (Forge)
      await nav.getByRole("button", { name: "Forge", exact: true }).tap()
      const studioPane = page.locator("#sn-studio-pane")
      await expect(studioPane).toBeVisible()
      const studioCheck = await studioPane.evaluate((el) => {
        const ta = getComputedStyle(el).touchAction
        const ev = new Event("touchmove", { bubbles: true, cancelable: true })
        Object.defineProperty(ev, "touches", {
          value: [
            { identifier: 1, clientX: 90, clientY: 200, target: el },
            { identifier: 2, clientX: 240, clientY: 200, target: el },
          ],
        })
        el.dispatchEvent(ev)
        return { ta, prevented: ev.defaultPrevented }
      })
      expect(studioCheck.ta).toBe("pan-x pan-y")
      expect(studioCheck.prevented).toBe(true)

      // 5. Check Settings center (设置页)
      await page.getByRole("button", { name: "设置", exact: true }).tap()
      const settingsDrawer = page.locator(".sn-settings-center")
      await expect(settingsDrawer).toBeVisible()
      const settingsCheck = await settingsDrawer.evaluate((el) => {
        const ta = getComputedStyle(el).touchAction
        const ev = new Event("touchmove", { bubbles: true, cancelable: true })
        Object.defineProperty(ev, "touches", {
          value: [
            { identifier: 1, clientX: 90, clientY: 220, target: el },
            { identifier: 2, clientX: 250, clientY: 220, target: el },
          ],
        })
        el.dispatchEvent(ev)
        return { ta, prevented: ev.defaultPrevented }
      })
      expect(settingsCheck.ta).toBe("pan-x pan-y")
      expect(settingsCheck.prevented).toBe(true)
    } finally {
      await context.close()
    }
  })
})
