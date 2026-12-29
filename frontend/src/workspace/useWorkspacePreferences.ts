import { isPersonalCloud, remote, apiFetch as fetch, storage as scopedStorage } from "../cloud/client"
import { createContext, useCallback, useEffect, useRef, useState } from "react"
import {
  DEFAULT_PREFERENCES,
  detectDeviceProfile,
  getPreferencesStorageKey,
  getProfileAppearanceDefaults,
  getProfileDefaults,
  loadPreferences,
  pickDeviceAppearance,
  sanitizePreferences,
  savePreferences,
  type DeviceProfile,
  type WorkspacePreferences,
} from "./preferences"

import { publishModels, readModels } from "./modelPreferences"

export interface PdfFlowPrefContextValue {
  flowSize: number
  setFlowSize: (next: number) => void
}

export const PdfFlowPrefContext = createContext<PdfFlowPrefContextValue | null>(null)

const endpoint = "/api/v1/settings/desktop-preferences"

function endpointForProfile(profile: DeviceProfile): string {
  return profile === "desktop" ? endpoint : `${endpoint}?device_profile=${profile}`
}

const keys = [
  "composerModel", "forgeModel", "themeMode", "accentColor", "customAccentHex", "readingWidth", "readingSize",
  "shortcuts", "readingSpacing", "readingPaper", "pdfFlowSize", "readingZhFont", "readingLatinFont", "readingWeight", "uiZhFont", "uiLatinFont",
  "instantGrade", "uiScale", "courseArt", "forgeNewTab",
  "leftWidth", "rightWidth", "leftCollapsed", "rightCollapsed",
] as const
type Choices = Pick<WorkspacePreferences, typeof keys[number]>
type RecordVersion = { scope: string; revision: number }
type Write = RecordVersion & { preferences: Choices; profile: DeviceProfile }
type Status = "local" | "local-error" | "loading" | "saving" | "saved" | "error"
type Change = Partial<WorkspacePreferences> | ((prev: WorkspacePreferences) => WorkspacePreferences)

function choices(prefs: Partial<Choices>, profile: DeviceProfile = "desktop"): Choices {
  const clean = sanitizePreferences({ ...getProfileDefaults(profile), ...prefs, forgeNewTabV2: true }, profile)
  return Object.fromEntries(keys.map(key => [key, clean[key]])) as Choices
}

function cachedVersion(profile: DeviceProfile): (RecordVersion & { pending: boolean; basedOnReceipt?: boolean; submitted?: Choices }) | undefined {
  try {
    return JSON.parse(scopedStorage("localStorage").getItem(getPreferencesStorageKey(profile)) || "{}").desktopSync
  } catch { return undefined }
}

async function send(write: Write) {
  const { scope, revision, preferences, profile } = write
  const payloadPrefs: Record<string, unknown> = {
    ...preferences,
    readingWeight: preferences.readingWeight ?? null,
  }
  const putOnce = (prefsBody: Record<string, unknown>) =>
    fetch(endpointForProfile(profile), {
      method: "PUT", keepalive: true,
      headers: { "Content-Type": "application/json", "X-ExamNotebook-Action": "workspace" },
      body: JSON.stringify({ scope, revision, preferences: prefsBody }),
    })

  let response = await putOnce(payloadPrefs)
  // Backward compatibility: if an older backend rejects unknown readingWeight with 422,
  // isolate & strip only readingWeight and retry once so other preferences still persist.
  if (response.status === 422 && "readingWeight" in payloadPrefs) {
    const legacyPrefs = { ...payloadPrefs }
    delete legacyPrefs.readingWeight
    response = await putOnce(legacyPrefs)
  }
  if (response.status === 409) return null
  if (!response.ok) throw new Error("Preference write failed")
  const receipt: RecordVersion = await response.json()
  if (receipt.scope !== write.scope || !Number.isSafeInteger(receipt.revision) || receipt.revision < 1) {
    throw new Error("Invalid preference receipt")
  }
  return { scope: receipt.scope, revision: receipt.revision }
}

export function useWorkspacePreferences() {
  const [deviceProfile, setDeviceProfile] = useState<DeviceProfile>(detectDeviceProfile)
  const profileRef = useRef<DeviceProfile>(deviceProfile)
  profileRef.current = deviceProfile
  const lastLoadedProfileRef = useRef<DeviceProfile>(deviceProfile)

  const [prefs, setPrefs] = useState<WorkspacePreferences>(() => loadPreferences(undefined, deviceProfile))
  const desktop = remote ? isPersonalCloud() : typeof window !== "undefined" && "__examNotebookDesktop" in window
  const legacyProfile = useRef(!remote && deviceProfile === "desktop")
  const [preferenceStatus, status] = useState<Status>(desktop ? "loading" : "local")
  const [generation, refresh] = useState(0)
  const current = useRef(prefs)
  const version = useRef<RecordVersion | null>(null)
  const edits = useRef<Partial<Choices>>({})
  const pending = useRef<Write | null>(null)
  const writing = useRef<Write | null>(null)
  const submittedBeforePending = useRef<Choices | undefined>(undefined)
  const recovering = useRef(false)
  const reading = useRef(false)
  const epoch = useRef(0)

  // Re-evaluate deviceProfile ONLY when window.innerWidth actually changes (never on
  // virtual-keyboard height changes) and never inside the desktop WebView shell.
  useEffect(() => {
    if (typeof window === "undefined" || "__examNotebookDesktop" in window) return
    let lastWidth = window.innerWidth
    const onResize = () => {
      const nextWidth = window.innerWidth
      if (nextWidth === lastWidth) return
      lastWidth = nextWidth
      const nextProfile = detectDeviceProfile()
      setDeviceProfile(prev => (prev === nextProfile ? prev : nextProfile))
    }
    window.addEventListener("resize", onResize)
    return () => window.removeEventListener("resize", onResize)
  }, [])

  const reloadPreferences = useCallback((workspaceChanged = false) => {
    if (!desktop) return
    if (workspaceChanged) {
      legacyProfile.current = false
      recovering.current = false
      edits.current = {}
      pending.current = null
    }
    epoch.current++
    writing.current = null
    version.current = null
    reading.current = true
    status("loading")
    refresh(n => n + 1)
  }, [desktop])

  const queue = useCallback((base: RecordVersion) => {
    const profile = profileRef.current
    const { scope, revision } = base
    pending.current = {
      scope,
      revision: revision + 1,
      preferences: choices(current.current, profile),
      profile,
    }
    // Keep a receipt candidate for reloads during a burst. Only replay the
    // newer edits if the server still has our base or this exact first write.
    submittedBeforePending.current = writing.current?.preferences
    savePreferences(current.current, undefined, {
      scope, revision, pending: true, submitted: submittedBeforePending.current, basedOnReceipt: true,
    }, profile)
    status("saving")
  }, [])

  const flush = useCallback(async () => {
    if (writing.current) return
    while (pending.current) {
      const write: Write = pending.current
      writing.current = write
      try {
        const receipt = await send(write)
        if (writing.current !== write) return
        writing.current = null
        if (!receipt) {
          // Every queued snapshot was derived from the same stale version.
          pending.current = null
          submittedBeforePending.current = undefined
          recovering.current = true
          edits.current = {}
          savePreferences(current.current, undefined, { ...version.current!, pending: false }, write.profile)
          reloadPreferences()
          return
        }
        version.current = receipt
        if (pending.current !== write) {
          queue(receipt)
          continue
        }
        pending.current = null
        savePreferences(current.current, undefined, { ...receipt, pending: false }, write.profile)
        status("saved")
      } catch {
        if (writing.current !== write) return
        writing.current = null
        status("error")
        return
      }
    }
  }, [queue, reloadPreferences])

  const persist = useCallback(() => {
    if (!version.current) return
    queue(version.current)
    void flush()
  }, [flush, queue])

  const updatePrefs = useCallback((change: Change) => {
    // While resolving a conflict even a second click may carry the old full snapshot.
    if (recovering.current) return
    const profile = profileRef.current
    const prev = current.current
    const next = typeof change === "function" ? change(prev) : { ...prev, ...change }
    current.current = next
    setPrefs(next)
    if (!desktop) {
      status(savePreferences(next, undefined, undefined, profile) ? "local" : "local-error")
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
  }, [desktop, persist])

  const copyDesktopAppearance = useCallback(async (): Promise<boolean> => {
    if (recovering.current) return false
    const startedProfile = profileRef.current
    const startedEpoch = epoch.current
    if (!desktop) {
      const desktopLocal = loadPreferences(undefined, "desktop")
      updatePrefs(pickDeviceAppearance(desktopLocal, "desktop"))
      return true
    }
    try {
      const response = await fetch(`${endpoint}?device_profile=desktop`, { cache: "no-store" })
      if (!response.ok) return false
      const payload: { preferences: Partial<WorkspacePreferences> | null } = await response.json()
      if (
        recovering.current ||
        profileRef.current !== startedProfile ||
        epoch.current !== startedEpoch
      ) {
        return false
      }
      const source = payload.preferences ?? getProfileDefaults("desktop")
      updatePrefs(pickDeviceAppearance(source, "desktop"))
      return true
    } catch {
      return false
    }
  }, [desktop, updatePrefs])

  const resetDeviceAppearance = useCallback(() => {
    updatePrefs(getProfileAppearanceDefaults(profileRef.current))
  }, [updatePrefs])

  useEffect(() => {
    if (!desktop) return
    const changed = (event: Event) => {
      const key: unknown = (event as CustomEvent).detail
      if (key !== "composerModel" && key !== "forgeModel") return
      if (recovering.current) {
        publishModels(current.current)
        return
      }
      const model = readModels()[key]
      if (model) updatePrefs({[key]: model})
    }
    window.addEventListener("exam:model-choice", changed)
    return () => window.removeEventListener("exam:model-choice", changed)
  }, [desktop, updatePrefs])

  useEffect(() => {
    const activeProfile = deviceProfile
    const profileSwitched = lastLoadedProfileRef.current !== activeProfile
    if (profileSwitched) {
      lastLoadedProfileRef.current = activeProfile
      // Clear uncommitted edits/pending writes from the previous device profile so
      // crossing the 640px boundary never bleeds old-bucket edits into the new bucket.
      edits.current = {}
      pending.current = null
      submittedBeforePending.current = undefined
      recovering.current = false
    }
    if (!desktop) {
      const loaded = loadPreferences(undefined, activeProfile)
      current.current = loaded
      setPrefs(loaded)
      if (!savePreferences(loaded, undefined, undefined, activeProfile)) status("local-error")
      else status("local")
      return
    }
    const started = ++epoch.current
    reading.current = true
    writing.current = null
    version.current = null
    const controller = new AbortController()
    const { signal } = controller
    async function read() {
      try {
        const response = await fetch(endpointForProfile(activeProfile), { signal, cache: "no-store" })
        if (!response.ok) throw new Error()
        const { scope, revision, preferences }: RecordVersion & { preferences: Choices | null } = await response.json()
        if (signal.aborted || started !== epoch.current) return
        if (!scope || !Number.isSafeInteger(revision) || revision < 0 ||
            (revision === 0 ? preferences !== null : !preferences)) throw new Error("Invalid preference record")
        const cache = cachedVersion(activeProfile)
        const retry = pending.current?.scope === scope && pending.current.profile === activeProfile
          ? pending.current : null
        // Previous builds cached speculative revision numbers. They are not
        // safe replay bases, even if one happens to be the next revision.
        const cached = cache?.scope === scope && cache.pending && cache.basedOnReceipt && Number.isSafeInteger(cache.revision)
          ? { revision: cache.revision + 1, preferences: choices(loadPreferences(undefined, activeProfile), activeProfile) } : null
        const replay = recovering.current ? null : retry ?? cached
        // Another tab may have replaced localStorage while this tab was offline.
        const submitted = retry ? submittedBeforePending.current : cache?.submitted
        const receivedFirst = replay?.revision === revision && submitted && preferences &&
          keys.every(key => JSON.stringify(submitted[key] ?? null) === JSON.stringify(preferences[key] ?? null))
        const unsaved = replay && (replay.revision === revision + 1 || receivedFirst) ? replay : null
        // Only an unclaimed WebView desktop profile may seed a legacy browser value.
        const legacy = legacyProfile.current && activeProfile === "desktop" && !preferences && !cache && !pending.current
        const seed = legacyProfile.current && (!cache || cache.scope === scope) ? readModels() : {}
        legacyProfile.current = false
        const profileDefaults = getProfileDefaults(activeProfile)
        const base = unsaved?.preferences ?? preferences ?? (legacy ? loadPreferences(undefined, "desktop") : profileDefaults)
        const migrated = {
          ...(!base.composerModel && seed.composerModel ? {composerModel: seed.composerModel} : {}),
          ...(!base.forgeModel && seed.forgeModel ? {forgeModel: seed.forgeModel} : {}),
        }
        const next = { ...current.current, ...choices({ ...base, ...migrated, ...edits.current }, activeProfile) }
        publishModels(next)
        const changed = Object.keys(edits.current).length > 0 || Object.keys(migrated).length > 0 ||
          (legacy && keys.some(key => next[key] !== DEFAULT_PREFERENCES[key]))
        current.current = next
        setPrefs(next)
        edits.current = {}
        pending.current = null
        submittedBeforePending.current = undefined
        recovering.current = false
        version.current = { scope, revision }
        if (changed || unsaved) persist()
        else {
          savePreferences(next, undefined, { scope, revision, pending: false }, activeProfile)
          status("saved")
        }
      } catch {
        if (!signal.aborted && started === epoch.current) status("error")
      } finally {
        if (!signal.aborted && started === epoch.current) reading.current = false
      }
    }
    const onHide = () => {
      if (pending.current) void send(pending.current).catch(() => {})
    }
    void read()
    window.addEventListener("pagehide", onHide)
    return () => {
      controller.abort()
      writing.current = null
      window.removeEventListener("pagehide", onHide)
    }
  }, [desktop, deviceProfile, generation, persist])

  useEffect(() => {
    if (!desktop) return
    const resume = () => {
      if ((remote || recovering.current) && !document.hidden && !reading.current && !writing.current && !pending.current) reloadPreferences()
    }
    window.addEventListener("focus", resume)
    document.addEventListener("visibilitychange", resume)
    return () => {
      window.removeEventListener("focus", resume)
      document.removeEventListener("visibilitychange", resume)
    }
  }, [desktop, reloadPreferences])

  return {
    prefs,
    updatePrefs,
    preferenceStatus,
    reloadPreferences,
    deviceProfile,
    copyDesktopAppearance,
    resetDeviceAppearance,
  }
}
