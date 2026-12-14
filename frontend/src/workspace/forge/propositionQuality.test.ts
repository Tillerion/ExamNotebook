import { describe, expect, it } from "vitest"
import { FORGE_QUALITY_OPTIONS, type QualityMode } from "./forgeApi"
import { buildCriticSelectionPayload } from "./PropositionQualityPanel"
import type { CapabilitySlot } from "../settings/providerHubApi"

describe("V2-6c proposition quality & critic selection helpers", () => {
  it("exposes all three quality tiers in order", () => {
    const modes: QualityMode[] = FORGE_QUALITY_OPTIONS.map((o) => o.mode)
    expect(modes).toEqual(["fast", "standard", "deep"])
    for (const opt of FORGE_QUALITY_OPTIONS) {
      expect(opt.label.length).toBeGreaterThan(0)
      expect(opt.hint.length).toBeGreaterThan(0)
    }
  })

  it("omits critic override keys when empty and forwards explicit critic models", () => {
    expect(buildCriticSelectionPayload({})).toEqual({})
    expect(
      buildCriticSelectionPayload({
        critic_provider_kind: "hub",
        critic_provider_id: "prov_1",
        critic_model: "gpt-5.4",
      }),
    ).toEqual({
      critic_provider_kind: "hub",
      critic_provider_id: "prov_1",
      critic_model: "gpt-5.4",
    })
    expect(
      buildCriticSelectionPayload({
        critic_provider_kind: "codex_siwc",
        critic_model: "gpt-5.4",
      }),
    ).toEqual({
      critic_provider_kind: "codex_siwc",
      critic_provider_id: undefined,
      critic_model: "gpt-5.4",
    })
  })

  it("supports the critic capability slot type", () => {
    const slot: CapabilitySlot = "critic"
    expect(slot).toBe("critic")
  })
})
