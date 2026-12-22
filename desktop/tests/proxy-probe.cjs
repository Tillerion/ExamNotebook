// Run after dotnet build desktop/tests/DesktopChecks.csproj (Debug).
const { createServer } = require("node:http")
const { execFile } = require("node:child_process")
const { promisify } = require("node:util")
const { join } = require("node:path")
const { tmpdir } = require("node:os")
const { mkdtempSync, rmSync } = require("node:fs")
const { chromium } = require("../../frontend/node_modules/playwright")
const assert = require("node:assert/strict")

const checks = join(__dirname, "bin/Debug/net10.0-windows/win-x64/DesktopChecks.exe")
const run = promisify(execFile)
const listen = name => new Promise((resolve, reject) => {
  const server = createServer((req, res) => res.end(name))
  server.on("connect", (_, socket) => socket.destroy())
  server.on("error", reject)
  server.listen(0, "127.0.0.1", () => resolve(server))
})

async function testRoutes(proxy, target, bypass) {
  const profile = mkdtempSync(join(tmpdir(), "exam-proxy-"))
  try {
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^WEBVIEW2_/i.test(key)))
    const result = await run(checks, ["--webview-probe", proxy, target, profile, String(bypass)], {
      timeout: 30000, windowsHide: true, env: { ...env, LOCALAPPDATA: profile },
    })
    console.log("WebView2", result.stdout.trim())
  } finally {
    rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 250 })
  }

  const flags = (await run(checks, ["--proxy-fixture", proxy])).stdout.trim().split(" ")
  const args = [...flags.slice(0, bypass ? 2 : 1), "--host-resolver-rules=MAP * 127.0.0.1"]
  const browser = await chromium.launch({ args, headless: true })
  try {
    const page = await browser.newPage()
    const excluded = ["node.demo.ts.net", "excluded.test", "100.64.1.1", "100.127.255.254"]
    const loopback = ["localhost", "127.0.0.1"]
    for (const host of [...excluded, "100.128.0.1", "node.ts.net.example.test", "cloud.example.test", ...loopback]) {
      const response = await page.goto("http://" + host + ":" + target + "/probe", { timeout: 4000 })
      const result = await response.text()
      console.log("Chromium", bypass ? "bypass" : "control", host, result)
      assert.equal(result, loopback.includes(host) || (bypass && excluded.includes(host)) ? "direct" : "proxy")
    }
  } finally {
    await browser.close()
  }
}

async function main() {
  const proxy = await listen("proxy")
  let target
  try {
    target = await listen("direct")
    for (const bypass of [false, true]) {
      await testRoutes(String(proxy.address().port), String(target.address().port), bypass)
    }
  } finally {
    proxy.close()
    target?.close()
  }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
