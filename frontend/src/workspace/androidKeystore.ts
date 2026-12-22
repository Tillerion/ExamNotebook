import { useSyncExternalStore } from "react"
import { remember } from "./offlineKeys"

export type AndroidKeystoreMode = "none" | "ready" | "no-lockscreen"

export type AndroidKeystoreState = {
  mode: AndroidKeystoreMode
  available: boolean
  bound: boolean
  reason: string
  owner: string | null
}

type HostBridge = {
  state: () => { available?: boolean; bound?: boolean; reason?: string; owner?: string | null }
  requestChallenge: () => Promise<string>
  unlockWithCode: (code: string, owner: string, mode: "ensure" | "unlock") => Promise<{ key: CryptoKey; owner: string }>
  destroy: () => void
  openOfflineReader: () => boolean
}

const DEFAULT_STATE: AndroidKeystoreState = {
  mode: "none",
  available: false,
  bound: false,
  reason: "none",
  owner: null,
}

let cachedSnapshot: AndroidKeystoreState = DEFAULT_STATE

function getBridge(): HostBridge | undefined {
  if (typeof window === "undefined" || window !== window.top) return undefined
  const bridge = Reflect.get(window, "__examAndroidKeystore") as HostBridge | undefined
  if (!bridge || typeof bridge.state !== "function") return undefined
  return bridge
}

export function androidKeystoreState(): AndroidKeystoreState {
  if (typeof document === "undefined" || typeof window === "undefined" || window !== window.top) {
    return DEFAULT_STATE
  }
  const attr = document.documentElement.getAttribute("data-android-keystore")
  const bridge = getBridge()
  const raw = bridge?.state?.()
  const mode: AndroidKeystoreMode =
    attr === "ready" || raw?.available
      ? "ready"
      : attr === "no-lockscreen" || raw?.reason === "no-lockscreen"
        ? "no-lockscreen"
        : "none"
  const available = mode === "ready"
  const bound = available && !!raw?.bound
  const reason = mode === "ready" ? "ok" : mode === "no-lockscreen" ? "no-lockscreen" : "none"
  const owner = available && typeof raw?.owner === "string" ? raw.owner : null
  if (
    cachedSnapshot.mode === mode &&
    cachedSnapshot.available === available &&
    cachedSnapshot.bound === bound &&
    cachedSnapshot.reason === reason &&
    cachedSnapshot.owner === owner
  ) {
    return cachedSnapshot
  }
  cachedSnapshot = { mode, available, bound, reason, owner }
  return cachedSnapshot
}

function subscribeKeystore(notify: () => void) {
  window.addEventListener("exam:android-keystore", notify)
  window.addEventListener("exam:android-bound", notify)
  return () => {
    window.removeEventListener("exam:android-keystore", notify)
    window.removeEventListener("exam:android-bound", notify)
  }
}

export function useAndroidKeystore(): AndroidKeystoreState {
  return useSyncExternalStore(subscribeKeystore, androidKeystoreState, () => DEFAULT_STATE)
}

export function destroyAndroidKeystore() {
  try {
    getBridge()?.destroy?.()
  } catch { /* Safe no-op outside Android APK host. */ }
}

export function openAndroidOfflineReader(): boolean {
  try {
    return !!getBridge()?.openOfflineReader?.()
  } catch {
    return false
  }
}

export async function unlockAndroidCourseKey(
  owner: string,
  mode: "ensure" | "unlock",
  signal: AbortSignal,
  issueBindCode: (challenge: string, signal: AbortSignal) => Promise<{ code: string; expires_in: number }>,
): Promise<CryptoKey> {
  signal.throwIfAborted()
  const bridge = getBridge()
  if (!bridge) throw Object.assign(new Error("NOT_ANDROID"), { code: "NOT_ANDROID" })
  const challenge = await bridge.requestChallenge()
  signal.throwIfAborted()
  const issued = await issueBindCode(challenge, signal)
  signal.throwIfAborted()
  const result = await bridge.unlockWithCode(issued.code, owner, mode)
  signal.throwIfAborted()
  if (!result?.key || result.key.extractable || result.owner !== owner) {
    throw Object.assign(new Error("OWNER_MISMATCH"), { code: "OWNER_MISMATCH" })
  }
  remember("course", owner, result.key, signal)
  return result.key
}

export function androidKeystoreErrorCode(error: unknown): string {
  if (error && typeof error === "object" && "code" in error && typeof (error as { code?: unknown }).code === "string") {
    return (error as { code: string }).code
  }
  return ""
}
