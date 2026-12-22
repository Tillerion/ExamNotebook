import { defineConfig } from "@playwright/test"
import { mkdtempSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const root = fileURLToPath(new URL("..", import.meta.url))
const data = mkdtempSync(join(tmpdir(), "examnotebook-e2e-"))
const port = Number(process.env.EXAMNOTEBOOK_TEST_PORT ?? 8147)
const baseURL = `http://127.0.0.1:${port}`
process.once("exit", () => {
  rmSync(data, { recursive: true, force: true, maxRetries: 2 })
})

export default defineConfig({
  testDir: "./tests",
  metadata: { storageSandbox: data },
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
    },
  },
})
