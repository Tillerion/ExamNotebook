import { defineConfig } from "@playwright/test"
import { randomUUID } from "node:crypto"
import { mkdtempSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const RESERVED_DAILY_PORTS = new Set([18311, 8443])
const root = fileURLToPath(new URL("..", import.meta.url))
const rawPort = process.env.EXAMNOTEBOOK_TEST_PORT ?? "8147"
const port = Number(rawPort)
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error(`Invalid EXAMNOTEBOOK_TEST_PORT: ${rawPort}`)
}
if (RESERVED_DAILY_PORTS.has(port)) {
  throw new Error(
    `Refusing to run Playwright E2E on reserved daily ExamNotebook port ${port} (18311/8443 are reserved for live user instances).`
  )
}

const data = mkdtempSync(join(tmpdir(), "examnotebook-e2e-"))
const baseURL = `http://127.0.0.1:${port}`
const testNonce = process.env.EXAMNOTEBOOK_TEST_NONCE || randomUUID()
process.once("exit", () => {
  rmSync(data, { recursive: true, force: true, maxRetries: 2 })
})

export default defineConfig({
  testDir: "./tests",
  globalSetup: "./tests/global-setup.ts",
  metadata: { storageSandbox: data, baseURL, testNonce, testPort: port },
  workers: 1,
  timeout: 30000,
  use: { baseURL, headless: true },
  webServer: {
    command: `"${process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../.venv/Scripts/python.exe", import.meta.url))}" -m uvicorn backend.app:app --host 127.0.0.1 --port ${port} --no-access-log`,
    cwd: root,
    url: `${baseURL}/api/v1/health`,
    reuseExistingServer: false,
    env: {
      // Keep the installed browser executables accessible to the offline PDF
      // renderer when redirecting the server's profile to a clean directory.
      ...(process.platform === "win32" && process.env.LOCALAPPDATA && !process.env.PLAYWRIGHT_BROWSERS_PATH
        ? { PLAYWRIGHT_BROWSERS_PATH: join(process.env.LOCALAPPDATA, "ms-playwright") } : {}),
      LOCALAPPDATA: join(data, "app-data"),
      EXAMNOTEBOOK_CONFIG_DIR: join(data, "workspace-config"),
      EXAMNOTEBOOK_DATA_DIR: "",
      EXAMNOTEBOOK_MAX_UPLOAD_MIB: "",
      EXAMNOTEBOOK_DISABLE_EMBEDDINGS: "1",
      EXAMNOTEBOOK_TEST_MODE: "1",
      PLAYWRIGHT_TEST: "1",
      EXAMNOTEBOOK_TEST_NONCE: testNonce,
    },
  },
})
