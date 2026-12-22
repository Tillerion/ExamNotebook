import { fetchForgeModels, type ForgeCodexStatus, type ForgeModelsResponse } from "./forgeApi"

const FORGE_MODELS_CLIENT_TTL_MS = 180_000
let cached: { result: ForgeModelsResponse; expiresAt: number } | null = null
let inFlight: { request: Promise<ForgeModelsResponse>; refresh: boolean } | null = null

export const CODEX_CATALOG_STATUS_LABELS: Record<ForgeCodexStatus, string> = {
  ready: "目录可用",
  stale: "使用本地快照",
  unauthorized: "需要登录授权",
  disabled: "订阅通道未启用",
  error: "目录暂不可用",
}

export const DIRECTORY_READY = "exam-directory-ready"

export function publishForgeModels(result: ForgeModelsResponse) {
  inFlight = null
  cached = { result, expiresAt: Date.now() + FORGE_MODELS_CLIENT_TTL_MS }
}

export function invalidateForgeModels(): void {
  cached = null
  inFlight = null
}

export function getCachedForgeModels(): ForgeModelsResponse | null {
  return cached && Date.now() < cached.expiresAt ? cached.result : null
}

export function getSharedForgeModels(refresh = false): Promise<ForgeModelsResponse> {
  if (inFlight && (!refresh || inFlight.refresh)) return inFlight.request
  const fresh = getCachedForgeModels()
  if (!refresh && fresh) return Promise.resolve(fresh)

  cached = null
  const request = fetchForgeModels({ refresh })
    .then((result) => {
      if (
        inFlight?.request === request &&
        (result.codex_status === "ready" || result.codex_status === "disabled")
      ) {
        cached = { result, expiresAt: Date.now() + FORGE_MODELS_CLIENT_TTL_MS }
      }
      return result
    })
    .finally(() => {
      if (inFlight?.request === request) inFlight = null
    })
  inFlight = { request, refresh }
  return request
}
