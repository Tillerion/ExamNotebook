import http from "node:http"
import type { FullConfig } from "@playwright/test"

function fetchLocalHealth(url: string): Promise<{ statusCode: number; body: string }> {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { timeout: 5000 }, (res) => {
      const chunks: Buffer[] = []
      res.on("data", (chunk: Buffer) => chunks.push(chunk))
      res.on("end", () => {
        resolve({
          statusCode: res.statusCode ?? 0,
          body: Buffer.concat(chunks).toString("utf8"),
        })
      })
    })
    req.on("error", reject)
    req.on("timeout", () => {
      req.destroy(new Error(`Timed out verifying test backend health at ${url}`))
    })
  })
}

export default async function globalSetup(config: FullConfig): Promise<void> {
  const metadata = (config.metadata ?? {}) as {
    baseURL?: string
    testNonce?: string
    testPort?: number
  }
  const baseURL = metadata.baseURL || config.projects[0]?.use?.baseURL
  const expectedNonce = metadata.testNonce || process.env.EXAMNOTEBOOK_TEST_NONCE || ""
  if (!baseURL || !expectedNonce) {
    throw new Error(
      "Playwright isolation guard misconfigured: missing baseURL or EXAMNOTEBOOK_TEST_NONCE."
    )
  }

  const healthUrl = `${baseURL.replace(/\/$/, "")}/api/v1/health`
  const { statusCode, body } = await fetchLocalHealth(healthUrl)
  if (statusCode !== 200) {
    throw new Error(
      `Playwright isolation guard failed: ${healthUrl} returned HTTP ${statusCode}.`
    )
  }

  let parsed: Record<string, unknown>
  try {
    parsed = JSON.parse(body) as Record<string, unknown>
  } catch (err) {
    throw new Error(
      `Playwright isolation guard failed: invalid JSON from ${healthUrl}: ${String(err)}`
    )
  }

  if (parsed.status !== "ready" || parsed.test_mode !== true || parsed.test_nonce !== expectedNonce) {
    throw new Error(
      `Playwright isolation guard refused target backend at ${healthUrl}: ` +
        `expected test_mode=true and matching test_nonce, got status=${String(parsed.status)}, ` +
        `test_mode=${String(parsed.test_mode)}, test_nonce_match=${String(parsed.test_nonce === expectedNonce)}.`
    )
  }
}
