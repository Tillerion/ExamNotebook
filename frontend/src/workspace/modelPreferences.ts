import { storage } from "../cloud/client"
import type { WorkspacePreferences } from "./preferences"

export const GLOBAL_COMPOSER_PREF_KEY = "examnotebook.globalComposerPref.v1"
export const FORGE_MODEL_PREF_KEY = "examnotebook.forge.modelPref.v1"
const modelKeys = {
  composerModel: GLOBAL_COMPOSER_PREF_KEY,
  forgeModel: FORGE_MODEL_PREF_KEY,
}
type Models = Pick<WorkspacePreferences, keyof typeof modelKeys>
const effort = (v: unknown) => typeof v === "string" && /^[a-zA-Z0-9_-]{1,32}$/.test(v) ? v : undefined

// Rebuild only the fields used by the pickers. Never serialize provider objects.
export function cleanModels(raw: Record<string, unknown>): Models {
  const result: Models = {}
  const chat = raw.composerModel as Models["composerModel"]
  if (chat && ["hub","responses","offline"].includes(chat.provider) &&
      (chat.provider !== "hub" || (typeof chat.providerId === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(chat.providerId)))) {
    result.composerModel = {
      provider: chat.provider,
      providerId: chat.provider === "hub" ? chat.providerId : null,
      model: typeof chat.model === "string" && chat.model.length <= 256 ? chat.model : null,
      reasoningEffort: effort(chat.reasoningEffort) ?? null,
    }
  }
  const forge = raw.forgeModel as Models["forgeModel"]
  if (forge && typeof forge.key === "string" && forge.key.length <= 330 &&
      /^(hub:[A-Za-z0-9_-]+:|codex_siwc::).+$/.test(forge.key)) {
    result.forgeModel = {key: forge.key, reasoning_effort: effort(forge.reasoning_effort),
      fast_reasoning_effort: effort(forge.fast_reasoning_effort)}
  }
  return result
}

export function readModels(): Models {
  const raw: Record<string, unknown> = {}
  for (const [key, name] of Object.entries(modelKeys)) {
    try { raw[key] = JSON.parse(storage("localStorage").getItem(name) || "null") } catch { /* invalid cache */ }
  }
  return cleanModels(raw)
}

export function publishModels(models: Models) {
  const store = storage("localStorage")
  for (const key of Object.keys(modelKeys) as (keyof Models)[]) {
    try {
      const next = models[key] ? JSON.stringify(models[key]) : null
      if (store.getItem(modelKeys[key]) === next) continue
      if (next) store.setItem(modelKeys[key], next)
      else store.removeItem(modelKeys[key])
      window.dispatchEvent(new CustomEvent("exam:model-restored", {detail:key}))
    } catch { /* unavailable storage does not authorize a write */ }
  }
}
