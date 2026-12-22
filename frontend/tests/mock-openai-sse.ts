import http from "node:http"
import { expect, test, type APIRequestContext } from "@playwright/test"

export function startMockOpenAISseServer(
  replyChunks: string[],
  responseForAttempt?: (attempt: number, body: Record<string, unknown>) => { chunks: string[]; finishReason?: string; sendDone?: boolean },
): Promise<{
  port: number
  requests: Array<{ headers: http.IncomingHttpHeaders; body: Record<string, unknown> }>
  close: () => Promise<void>
}> {
  const requests: Array<{ headers: http.IncomingHttpHeaders; body: Record<string, unknown> }> = []
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on("data", (buf: Buffer) => chunks.push(buf))
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf-8")
      if (req.url?.endsWith("/models")) {
        res.writeHead(200, { "Content-Type": "application/json" })
        res.end(JSON.stringify({ data: [{ id: "mock-v4-chat" }] }))
        return
      }
      try {
        requests.push({
          headers: req.headers,
          body: raw ? (JSON.parse(raw) as Record<string, unknown>) : {},
        })
      } catch {
        requests.push({ headers: req.headers, body: {} })
      }
      if (req.url?.endsWith("/audio/speech") && requests.at(-1)?.body.model==="fixture-tts") {
        // Same synthetic silent MP3 frames as test_v2_6d_multimedia.py.
        const frame=Buffer.alloc(417)
        frame.set([255,251,144,0])
        res.writeHead(200, {"Content-Type":"audio/mpeg"})
        res.end(Buffer.concat(Array(30).fill(frame)))
        return
      }
      res.writeHead(200, {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache",
      })
      const settings = responseForAttempt?.(requests.length, requests.at(-1)?.body ?? {})
      const chunksToSend = settings?.chunks ?? replyChunks
      let i = 0
      const timer = setInterval(() => {
        if (i < chunksToSend.length) {
          const payload = {
            choices: [{
              index: 0,
              delta: { content: chunksToSend[i] },
              ...(i === chunksToSend.length - 1 && settings?.finishReason
                ? { finish_reason: settings.finishReason }
                : {}),
            }],
            ...(i === chunksToSend.length - 1
              ? { usage: { prompt_tokens: 45, completion_tokens: 120 } }
              : {}),
          }
          res.write(`data: ${JSON.stringify(payload)}\n\n`)
          i += 1
        } else {
          clearInterval(timer)
          if (settings?.sendDone !== false) res.write("data: [DONE]\n\n")
          res.end()
        }
      }, 25)
      res.once("close", () => clearInterval(timer))
    })
  })
  return new Promise((resolve, reject) => {
    server.once("error", reject)
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address()
      if (!addr || typeof addr === "string") {
        reject(new Error("Mock SSE server failed to bind"))
        return
      }
      resolve({
        port: addr.port,
        requests,
        close: () =>
          new Promise<void>((resClose) => {
            server.close(() => resClose())
          }),
      })
    })
  })
}


export function testWithMockChat(
  name: string,
  ...stream: Parameters<typeof startMockOpenAISseServer>
) {
  return test.extend<{ upstream: Awaited<ReturnType<typeof startMockOpenAISseServer>> }>({
    upstream: async ({ request, baseURL }, use) => {
      if (!baseURL) throw new Error("Playwright workspace server URL is required")
      const headers = { Origin: new URL(baseURL).origin, "X-ExamNotebook-Action": "workspace" }
      const upstream = await startMockOpenAISseServer(...stream)
      let providerId: string | undefined
      try {
        providerId = await configureMockChat(request, headers, name, upstream.port)
        await use(upstream)
      } finally {
        try {
          if (providerId) await request.delete(`/api/v1/providers/${providerId}`, { headers })
        } finally {
          await upstream.close()
        }
      }
    },
  })
}

export async function configureMockChat(
  request: APIRequestContext,
  headers: Record<string, string>,
  name: string,
  port: number,
  vision?: boolean,
) {
  const provider = await request.post("/api/v1/providers", {
    headers,
    data: {
      preset_id: "vllm",
      name,
      protocol: "openai_compat",
      base_url: `http://127.0.0.1:${port}/v1`,
      api_key: "synthetic-fixture",
      enabled: true,
      models: [{ id: "mock-v4-chat", display_name: name, supports_vision: vision }],
    },
  })
  expect(provider.status()).toBe(201)
  const providerId: string = (await provider.json()).id
  try {
    const slots = await request.put("/api/v1/providers/slots", {
      headers,
      data: { slots: [{ slot: "chat", provider_id: providerId, model_id: "mock-v4-chat" }] },
    })
    expect(slots.ok()).toBeTruthy()
    return providerId
  } catch (error) {
    await request.delete(`/api/v1/providers/${providerId}`, { headers })
    throw error
  }
}
