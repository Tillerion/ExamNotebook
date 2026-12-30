// @vitest-environment jsdom
import { act } from "react"
import { createRoot } from "react-dom/client"
import { expect, it, vi } from "vitest"
import { DIRECTORY_READY, invalidateForgeModels, publishForgeModels } from "./forgeModelCatalog"
import { ForgeModelPicker } from "./ForgeModelPicker"
import { isCriticReady, useCriticCatalog } from "./PropositionQualityPanel"
import { FORGE_MODEL_PREF_KEY } from "../modelPreferences"

it("does not reauthorize a changed endpoint on directory refresh or preference replay", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  const root = createRoot(document.createElement("div"))
  const change = vi.fn()
  const key = "hub:fixture:custom"
  let criticReady = false
  function Critic() {
    criticReady = isCriticReady("deep", useCriticCatalog("deep"), {})
    return null
  }
  const publish = (revision: string) => publishForgeModels({
    available: true, default_key: key, notice: null, codex_status: "disabled", codex_notice: null,
    critic_slot_key: key, critic_slot_label: "Fixture",
    models: [{
      key, provider_kind: "hub", provider_id: "fixture", provider_name: "Fixture", model_id: "custom",
      supports_outline_routing: false, outline_routing_unsupported_reason: "本地命令行",
      recipient_revision: revision, display_name: "Custom", reasoning_efforts: [],
      default_reasoning_effort: null, is_default: true,
    }],
  })
  try {
    publish("original")
    await act(async () => root.render(<><ForgeModelPicker onChange={change} /><Critic /></>))
    expect(criticReady).toBe(true)
    expect(change).toHaveBeenLastCalledWith(expect.objectContaining({ recipient_revision: "original" }),
      expect.objectContaining({ available: true, supports_outline_routing: false, outline_routing_unsupported_reason: "本地命令行" }))
    publish("replacement")
    await act(async () => { window.dispatchEvent(new Event(DIRECTORY_READY)) })
    expect(criticReady).toBe(false)
    localStorage.setItem(FORGE_MODEL_PREF_KEY, JSON.stringify({ key }))
    await act(async () => { window.dispatchEvent(new CustomEvent("exam:model-restored", {detail: "forgeModel"})) })
    expect(change).toHaveBeenLastCalledWith({}, expect.objectContaining({ available: false }))
    expect(change.mock.calls.some(([selection]) => selection.recipient_revision === "replacement")).toBe(false)
  } finally {
    await act(async () => root.unmount())
    localStorage.removeItem(FORGE_MODEL_PREF_KEY)
    invalidateForgeModels()
    vi.unstubAllGlobals()
  }
})
