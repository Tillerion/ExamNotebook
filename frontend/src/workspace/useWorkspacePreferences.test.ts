// @vitest-environment jsdom
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { apiFetch } from "../cloud/client"
import { DEFAULT_PREFERENCES, PREFERENCES_STORAGE_KEY } from "./preferences"
import { useWorkspacePreferences } from "./useWorkspacePreferences"

const mode = vi.hoisted(() => ({remote:true, personal:false}))
vi.mock("../cloud/client", () => ({
  get remote() { return mode.remote },
  isPersonalCloud: () => mode.remote && mode.personal,
  supports: () => true,
  storage: () => localStorage,
  apiFetch: vi.fn(),
}))

const request = vi.mocked(apiFetch)
const server = (revision: number, accentColor = "green") =>
  Response.json({ scope: "course", revision, preferences: { ...DEFAULT_PREFERENCES, accentColor } })
const writes = () => request.mock.calls.flatMap(([, init]) =>
  init?.method === "PUT" ? [JSON.parse(String(init.body))] : [])
const cached = () => JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY)!).desktopSync
function deferred() {
  let resolve!: (value: Response) => void
  const promise = new Promise<Response>(accept => { resolve = accept })
  return { promise, resolve }
}
let root: ReturnType<typeof createRoot>
let state: ReturnType<typeof useWorkspacePreferences>
function Probe() {
  state = useWorkspacePreferences()
  return null
}
beforeEach(async () => {
  // Fusion disables the desktop sync endpoint in every browser profile.
  mode.remote=false
  mode.personal=false
  vi.stubGlobal("__examNotebookDesktop", {})
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  request.mockReset().mockResolvedValueOnce(server(2))
  root = createRoot(document.createElement("div"))
  await act(async () => root.render(createElement(Probe)))
})
afterEach(() => {
  act(() => root.unmount())
  mode.remote = true
  mode.personal = false
  localStorage.clear()
  vi.unstubAllGlobals()
})

it("drops queued stale edits on conflict and recovers even if the first refresh fails", async () => {
  const conflict = deferred(), reload = deferred()
  request.mockReturnValueOnce(conflict.promise).mockReturnValueOnce(reload.promise)
  await act(async () => {
    state.updatePrefs({ themeMode: "dark" })
    state.updatePrefs({ readingPaper: "warm" })
    conflict.resolve(new Response(null, { status: 409 }))
  })
  expect(request.mock.calls.at(-1)?.[1]?.method ?? "GET").toBe("GET")
  expect(cached().pending).toBe(false)
  await act(async () => {
    state.updatePrefs({ accentColor: "sea" })
    window.dispatchEvent(new Event("focus"))
    reload.resolve(new Response(null, { status: 503 }))
  })
  expect(state.preferenceStatus).toBe("error")
  request.mockResolvedValueOnce(server(3, "wine"))
  await act(async () => { document.dispatchEvent(new Event("visibilitychange")) })
  expect(state.prefs.accentColor).toBe("wine")
  expect(writes().length).toBe(1)
  request.mockResolvedValueOnce(server(4, "wine"))
  await act(async () => state.updatePrefs({ themeMode: "dark" }))
  expect(writes()[1]).toMatchObject({ revision: 4, preferences: { accentColor: "wine", themeMode: "dark" } })
})

it("serializes rapid changes and advances only from the acknowledged version", async () => {
  const first = deferred(), second = deferred()
  request.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
  await act(async () => {
    state.updatePrefs({ accentColor: "wine" })
    state.updatePrefs({ themeMode: "dark" })
    state.updatePrefs({ readingPaper: "warm" })
  })
  expect(writes().length).toBe(1)
  expect(cached()).toMatchObject({ revision: 2, pending: true })
  await act(async () => first.resolve(server(3, "wine")))
  expect(writes()[1]).toMatchObject({ revision: 4, preferences: {
    accentColor: "wine", themeMode: "dark", readingPaper: "warm",
  } })
  await act(async () => second.resolve(server(4, "wine")))
  expect(cached()).toMatchObject({ revision: 4, pending: false })
})

it("uses the returned revision on redundant writes and reconciles a missing receipt", async () => {
  request.mockResolvedValueOnce(server(2))
  await act(async () => state.updatePrefs({ themeMode: "dark" }))
  expect(cached().revision).toBe(2)
  request.mockRejectedValueOnce(new Error("lost receipt"))
  await act(async () => state.updatePrefs({ accentColor: "wine" }))
  expect(state.preferenceStatus).toBe("error")
  request.mockResolvedValueOnce(server(3, "wine"))
  await act(async () => state.reloadPreferences())
  expect(state.preferenceStatus).toBe("saved")
  expect(writes().map(w => w.revision)).toEqual([3, 3])
})

it("ignores a late receipt from a previous workspace and preserves edits during a new read", async () => {
  const old = deferred(), latest = deferred()
  request.mockReturnValueOnce(old.promise).mockReturnValueOnce(latest.promise)
  await act(async () => state.updatePrefs({ readingPaper: "warm" }))
  await act(async () => state.reloadPreferences(true))
  request.mockResolvedValueOnce(Response.json({ scope: "new", revision: 8 }))
  await act(async () => {
    state.updatePrefs({ themeMode: "dark" })
    latest.resolve(Response.json({
      scope: "new", revision: 7, preferences: { ...DEFAULT_PREFERENCES, accentColor: "wine" },
    }))
  })
  await act(async () => old.resolve(server(3)))
  expect(cached()).toMatchObject({ scope: "new", revision: 8, pending: false })
  expect(state.prefs).toMatchObject({ readingPaper: "white", themeMode: "dark", accentColor: "wine" })
  expect(writes().map(w => w.revision)).toEqual([3, 8])
})

it("replays coalesced edits after reload only if the exact earlier write reached the server", async () => {
  const first = deferred()
  request.mockReturnValueOnce(first.promise)
  await act(async () => {
    state.updatePrefs({ accentColor: "wine" })
    state.updatePrefs({ themeMode: "dark" })
  })
  act(() => root.unmount())
  root = createRoot(document.createElement("div"))
  const sent = writes()[0]
  request.mockResolvedValueOnce(Response.json(sent)).mockResolvedValueOnce(server(4, "wine"))
  await act(async () => root.render(createElement(Probe)))
  await act(async () => first.resolve(Response.json(sent)))
  expect(writes()[1]).toMatchObject({ revision: 4, preferences: { accentColor: "wine", themeMode: "dark" } })
  expect(cached()).toMatchObject({ revision: 4, pending: false })
})

it("does not trust legacy pending snapshots with speculative revisions on reload", async () => {
  act(() => root.unmount())
  localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({
    ...DEFAULT_PREFERENCES, desktopSync: { scope: "course", revision: 4, pending: true },
  }))
  request.mockResolvedValueOnce(server(3, "wine"))
  root = createRoot(document.createElement("div"))
  await act(async () => root.render(createElement(Probe)))
  expect(state.prefs.accentColor).toBe("wine")
  expect(cached()).toMatchObject({ revision: 3, pending: false })
  expect(writes()).toEqual([])
})

it("never treats a different tab's cached receipt as proof that our failed snapshot won", async () => {
  request.mockRejectedValueOnce(new Error("lost receipt"))
  await act(async () => state.updatePrefs({ themeMode: "dark" }))
  const other = { ...DEFAULT_PREFERENCES, accentColor: "wine" }
  localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({
    ...other, desktopSync: {
      scope: "course", revision: 2, pending: true, basedOnReceipt: true, submitted: other,
    },
  }))
  request.mockResolvedValueOnce(server(3, "wine"))
  await act(async () => state.reloadPreferences())
  expect(writes().length).toBe(1)
  expect(state.prefs).toMatchObject({ themeMode: "light", accentColor: "wine" })
})

it("recovers both model choices together on conflict without publishing unrelated credentials", async () => {
  const key = "examnotebook.globalComposerPref.v1"
  const forge = "examnotebook.forge.modelPref.v1"
  const choice = { provider:"hub", providerId:"p1", model:"model-2", reasoningEffort:null }
  const serverChoice = { ...choice, model:"model-3" }
  const select = (name:string, value:object, field:string) => {
    localStorage.setItem(name, JSON.stringify(value))
    window.dispatchEvent(new CustomEvent("exam:model-choice",{detail:field}))
  }
  const conflict = deferred(), reload = deferred()
  request.mockReturnValueOnce(conflict.promise).mockReturnValueOnce(reload.promise)
  await act(async () => {
    select(key,{...choice,api_key:"must-not-sync"},"composerModel")
    conflict.resolve(new Response(null,{status:409}))
  })
  expect(writes()).toHaveLength(1)
  expect(writes()[0].preferences.composerModel).toEqual(choice)
  await act(async () => {
    select(forge,{key:"hub:p1:stale"},"forgeModel")
    reload.resolve(Response.json({scope:"course",revision:3,preferences:{
      ...DEFAULT_PREFERENCES,composerModel:serverChoice,forgeModel:{key:"hub:p1:remote"},
    }}))
  })
  expect(writes()).toHaveLength(1)
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(serverChoice)
  expect(JSON.parse(localStorage.getItem(forge)!)).toEqual({key:"hub:p1:remote"})
  request.mockResolvedValueOnce(server(4))
  await act(async () => select(forge,{key:"hub:p1:next",secret:"must-not-sync"},"forgeModel"))
  expect(writes()[1]).toMatchObject({revision:4,preferences:{composerModel:serverChoice,forgeModel:{key:"hub:p1:next"}}})
  expect(JSON.stringify(writes())).not.toContain("must-not-sync")
})

it.each([
  {remote:false,scope:"course",expected:1},
  {remote:true,scope:"course",expected:0},
  {remote:false,scope:"other",expected:0},
])("migrates only desktop choices belonging to this scope ($remote/$scope)", async ({remote,scope,expected}) => {
  act(()=>root.unmount())
  mode.remote=remote
  vi.stubGlobal("__examNotebookDesktop", {})
  localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({desktopSync:{scope,revision:2,pending:false}}))
  const legacy={provider:"hub",providerId:"p1",model:"model-1",reasoningEffort:null}
  localStorage.setItem("examnotebook.globalComposerPref.v1", JSON.stringify({...legacy, secret:"private"}))
  localStorage.setItem("examnotebook.forge.modelPref.v1", JSON.stringify({key:"hub:p1:m2"}))
  request.mockReset().mockResolvedValueOnce(server(2,"wine")).mockResolvedValueOnce(server(3,"wine"))
  root=createRoot(document.createElement("div"))
  await act(async()=>root.render(createElement(Probe)))
  expect(writes()).toHaveLength(expected)
  if(expected) {
    expect(writes()[0]).toMatchObject({revision:3,preferences:{accentColor:"wine",composerModel:legacy,forgeModel:{key:"hub:p1:m2"}}})
    expect(JSON.stringify(writes())).not.toContain("private")
  }
})

it("keeps strict gateway preferences local and syncs personal gateway preferences",async()=>{
  act(()=>root.unmount())
  mode.remote=true
  mode.personal=false
  request.mockReset()
  root=createRoot(document.createElement("div"))
  await act(async()=>root.render(createElement(Probe)))
  await act(async()=>state.updatePrefs({themeMode:"dark"}))
  expect(request).not.toHaveBeenCalled()
  expect(state.prefs.themeMode).toBe("dark")

  // Personal cloud mode syncs reads and writes back to the workspace DB
  act(()=>root.unmount())
  mode.remote=true
  mode.personal=true
  request.mockReset().mockResolvedValueOnce(server(5, "green")).mockResolvedValueOnce(server(6, "wine"))
  root=createRoot(document.createElement("div"))
  await act(async()=>root.render(createElement(Probe)))
  await act(async()=>state.updatePrefs({accentColor:"wine"}))
  expect(writes()).toHaveLength(1)
  expect(writes()[0]).toMatchObject({revision:6, preferences:{accentColor:"wine"}})
})
