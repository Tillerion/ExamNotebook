import { useCallback, useEffect, useRef, useState } from "react"
import {
  DEFAULT_PREFERENCES, loadPreferences, PREFERENCES_STORAGE_KEY, sanitizePreferences,
  savePreferences, type WorkspacePreferences,
} from "./preferences"

const endpoint = "/api/v1/settings/desktop-preferences"
const desktop = typeof window !== "undefined" && "__examNotebookDesktop" in window
const keys = [
  "themeMode", "accentColor", "customAccentHex", "readingWidth", "readingSize",
  "readingSpacing", "readingPaper", "instantGrade", "uiScale", "courseArt", "forgeNewTab",
  "leftWidth", "rightWidth", "leftCollapsed", "rightCollapsed",
] as const
type Choices = Pick<WorkspacePreferences, typeof keys[number]>
type RecordVersion = { scope: string; revision: number }
type Write = RecordVersion & { preferences: Choices }
type Status = "local" | "local-error" | "loading" | "saving" | "saved" | "error"
type Change = Partial<WorkspacePreferences> | ((prev: WorkspacePreferences) => WorkspacePreferences)

function choices(prefs: Choices): Choices {
  const clean = sanitizePreferences({ ...prefs, forgeNewTabV2: true })
  return Object.fromEntries(keys.map(key => [key, clean[key]])) as Choices
}

function cachedVersion(): (RecordVersion & { pending: boolean }) | undefined {
  try {
    return JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY) || "{}").desktopSync
  } catch { return undefined }
}

async function send(write: Write) {
  const response = await fetch(endpoint, {
    method: "PUT", keepalive: true,
    headers: { "Content-Type": "application/json", "X-ExamNotebook-Action": "workspace" },
    body: JSON.stringify(write),
  })
  if (!response.ok) throw new Error("Preference write failed")
}

export function useWorkspacePreferences() {
  const [prefs, setPrefs] = useState(loadPreferences)
  const legacyProfile = useRef(true)
  const [preferenceStatus, status] = useState<Status>(desktop ? "loading" : "local")
  const [generation, refresh] = useState(0)
  const current = useRef(prefs)
  const version = useRef<RecordVersion | null>(null)
  const edits = useRef<Partial<Choices>>({})
  const pending = useRef<Write | null>(null)
  const writing = useRef(false)

  // Coalesce slider events while a request is in flight. The version check in
  // SQLite also protects against late keepalive requests from a previous page.
  const flush = useCallback(async () => {
    if (writing.current) return
    writing.current = true
    while (pending.current) {
      const write: Write = pending.current
      try {
        await send(write)
        if (pending.current !== write) continue
        pending.current = null
        savePreferences(current.current, undefined, { scope: write.scope, revision: write.revision, pending: false })
        status("saved")
      } catch {
        if (pending.current !== write) continue
        status("error")
        break
      }
    }
    writing.current = false
  }, [])

  const persist = useCallback(() => {
    const saved = version.current
    if (!saved) return
    version.current = { scope: saved.scope, revision: saved.revision + 1 }
    pending.current = { ...version.current, preferences: choices(current.current) }
    savePreferences(current.current, undefined, { ...version.current, pending: true })
    status("saving")
    void flush()
  }, [flush])

  const updatePrefs = useCallback((change: Change) => {
    const prev = current.current
    const next = typeof change === "function" ? change(prev) : { ...prev, ...change }
    current.current = next
    setPrefs(next)
    if (!desktop) {
      status(savePreferences(next) ? "local" : "local-error")
      return
    }
    if (!version.current) {
      // A delayed GET must not undo the user's edits or initialize other fields
      // from defaults. Forge ordering is loaded independently.
      for (const key of keys) {
        if (typeof change === "function" ? next[key] !== prev[key] : key in change) {
          Object.assign(edits.current, { [key]: next[key] })
        }
      }
    } else if (keys.some(key => next[key] !== prev[key])) {
      persist()
    }
  }, [persist])

  const reloadPreferences = useCallback((workspaceChanged = false) => {
    if (!desktop) return
    if (workspaceChanged) {
      legacyProfile.current = false
      edits.current = {}
      pending.current = null
    }
    version.current = null
    status("loading")
    refresh(n => n + 1)
  }, [])

  useEffect(() => {
    if (!desktop) {
      if (!savePreferences(current.current)) status("local-error")
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    async function read() {
      try {
        const response = await fetch(endpoint, { signal, cache: "no-store" })
        if (!response.ok) throw new Error()
        const { scope, revision, preferences }: RecordVersion & { preferences: Choices | null } = await response.json()
        if (signal.aborted) return
        if (!scope || !Number.isSafeInteger(revision) || revision < 0 ||
            (revision === 0 ? preferences !== null : !preferences)) throw new Error("Invalid preference record")
        const cache = cachedVersion()
        const retry = pending.current?.scope === scope ? pending.current : null
        const replay = retry ?? (cache?.scope === scope && cache.pending && Number.isSafeInteger(cache.revision)
          ? { revision: cache.revision, preferences: choices(loadPreferences()) } : null)
        const unsaved = replay && replay.revision > revision ? replay : null
        // Only an unclaimed WebView profile may seed a legacy browser value.
        const legacy = legacyProfile.current && !preferences && !cache && !pending.current
        legacyProfile.current = false
        const base = unsaved?.preferences ?? preferences ?? (legacy ? loadPreferences() : DEFAULT_PREFERENCES)
        const next = { ...current.current, ...choices({ ...base, ...edits.current }) }
        const changed = Object.keys(edits.current).length > 0 ||
          (legacy && keys.some(key => next[key] !== DEFAULT_PREFERENCES[key]))
        current.current = next
        setPrefs(next)
        edits.current = {}
        pending.current = null
        version.current = { scope, revision: unsaved?.revision ?? revision }
        if (changed || unsaved) persist()
        else {
          savePreferences(next, undefined, { scope, revision, pending: false })
          status("saved")
        }
      } catch {
        if (!signal.aborted) status("error")
      }
    }
    const onHide = () => {
      if (pending.current) void send(pending.current).catch(() => {})
    }
    void read()
    window.addEventListener("pagehide", onHide)
    return () => {
      controller.abort()
      window.removeEventListener("pagehide", onHide)
    }
  }, [generation, persist])

  return { prefs, updatePrefs, preferenceStatus, reloadPreferences }
}
