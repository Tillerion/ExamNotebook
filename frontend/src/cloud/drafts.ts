import { useEffect } from "react"
import { remote, storage } from "./client"

const unsaved = new Map<string,string>()
export function rememberPending(key: string, text: string) {
  // Retain a copy only while session storage is unable to save a chat draft.
  if (text) unsaved.set(key, text)
  else unsaved.delete(key)
}
export function recovered<T>(key: string): T | null {
  try { return JSON.parse(storage("sessionStorage").getItem("edit:"+key) ?? "null") }
  catch { return null }
}
// The existing key can still contain an older snapshot after a failed write.
// Verify the whole course (including parked notes), retrying only that key.
export function ensureNoteDraft(notebookId: string): boolean {
  const key = "edit:note:" + notebookId
  const latest = unsaved.get(key)
  if (latest === undefined) return false
  try {
    const store = storage("sessionStorage")
    if (store.getItem(key) === latest) return true
    store.setItem(key, latest)
    return store.getItem(key) === latest
  } catch { return false }
}
export function useRecovery(key: string, dirty: boolean, draft: unknown, ready: boolean) {
  useEffect(() => {
    if (!ready) return
    const id = "edit:"+key
    if (dirty) unsaved.set(id, JSON.stringify(draft))
    else unsaved.delete(id)
    try {
      if (!dirty) storage("sessionStorage").removeItem(id)
      else if (remote) storage("sessionStorage").setItem(id, unsaved.get(id)!)
    } catch { /* check storage again before leaving */ }
    return () => { unsaved.delete(id) }
  }, [key, dirty, draft, ready])
}
function keys() {
  const store = storage("sessionStorage")
  return Array.from({length: store.length}, (_, i) => store.key(i)!)
    .filter(k => /^(edit:|sn\.(draft|recipient|pending|turn):)/.test(k))
}
export function hasDrafts() {
  return unsaved.size > 0 || keys().some(k => !k.startsWith("sn.recipient:"))
}
export function settleDrafts(save: boolean) {
  const store = storage("sessionStorage")
  if (save) {
    for (const [key, value] of unsaved) store.setItem(key, value)
  } else {
    keys().forEach(key => store.removeItem(key))
    unsaved.clear()
  }
}
export function onResume(fn: () => void) {
  const resume = () => { if (!document.hidden) fn() }
  window.addEventListener("focus", resume)
  document.addEventListener("visibilitychange", resume)
  return () => {
    window.removeEventListener("focus", resume)
    document.removeEventListener("visibilitychange", resume)
  }
}
