import { apiFetch } from "../cloud/client"

export const networkMessage = "网络连接中断，请检查连接并刷新页面核对结果。"

export function isTransportFailure(error: unknown): boolean {
  if (!(error instanceof Error) || error.name === "AbortError" || "status" in error) return false
  return error.name === "NetworkError" ||
    /^(?:failed to fetch|load failed|networkerror\b.*|network request failed|fetch failed)$/i.test(error.message.trim())
}

export const fetchWithMessage: typeof apiFetch = async (url, init) => {
  try {
    return await apiFetch(url, init)
  } catch (error) {
    if (isTransportFailure(error)) throw new TypeError(networkMessage)
    throw error
  }
}
