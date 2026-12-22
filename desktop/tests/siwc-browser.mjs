// Invoked only by test_siwc_login with two isolated loopback servers.
import { createRequire } from "node:module"
import { join } from "node:path"
const { chromium, expect } = createRequire(new URL("../../frontend/package.json", import.meta.url))("@playwright/test")
const [port, issuer, out] = process.argv.slice(2)
const origin = "http://127.0.0.1:" + Number(port)
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(issuer)) throw Error("loopback required")
const browser = await chromium.launch({ args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] })
try {
  for (const width of [1440, 390]) for (const theme of ["light", "dark"]) {
    const context = await browser.newContext({viewport:{width, height:width === 390 ? 844 : 900}})
    await context.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
    const page = await context.newPage()
    const errors = []
    page.on("pageerror", () => errors.push(true))
    await page.addInitScript(theme => {
      localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({themeMode:theme}))
      window.open = url => {
        if (!url.startsWith("https://auth.openai.com/api/accounts/authorize?")) throw Error("unexpected endpoint")
        window.handoffs = (window.handoffs || 0) + 1
      }
      Object.defineProperty(navigator, "clipboard", {value: {writeText: async text => {
        window.copied = text.startsWith("https://auth.openai.com/api/accounts/authorize?")
      }}})
    }, theme)
    const button = name => page.getByRole("button", {name, exact:true})
    const shot = async name => {
      await page.locator(".sn-siwc").scrollIntoViewIfNeeded()
      await page.waitForTimeout(220)
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0)
      expect(await page.locator(".sn-siwc button").evaluateAll(items => items.every(el =>
        el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1))).toBe(true)
      await page.screenshot({path:join(out, width+"-"+theme+"-"+name+".png")})
    }
    page.setDefaultTimeout(6000)
    await page.goto(origin)
    await button("开始引导").click()
    await button("开始设置").click()
    await button("下一步").click()
    const login = button("使用 Codex / ChatGPT 订阅")
    await login.waitFor()
    expect(await page.locator("html").getAttribute("data-theme")).toBe(theme)
    await shot("welcome")
    await login.click()
    await button("重新打开授权页").click()
    await button("复制授权链接").click()
    await expect.poll(() => page.evaluate(() => window.copied && window.handoffs)).toBe(2)
    await shot("pending")
    await button("取消授权").click()
    await login.click()
    await button("重新打开授权页").waitFor()
    expect(await (await context.request.get(issuer+"/consent")).json()).toBe(200)
    await expect(page.locator(".sn-siwc")).toContainText("1 个订阅模型")
    await shot("success")
    await button("订阅与本机智能体").click()
    await button("刷新 Codex 模型目录").click()
    await expect(page.locator(".sn-siwc")).toContainText("1 个订阅模型")
    await shot("settings")
    await button("退出登录").click()
    await shot("logout")
    await button("确认退出").click()
    await login.waitFor()
    expect(errors.length).toBe(0)
    console.log(width, theme, "passed, no page errors")
    await context.close()
  }
} finally {
  await browser.close()
}
