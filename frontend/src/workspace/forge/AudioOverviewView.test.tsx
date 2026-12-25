// @vitest-environment jsdom
import { act, createElement, useEffect } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AudioOverviewView } from "./AudioOverviewView"

vi.mock("./ForgeModelPicker", () => ({
  ForgeModelPicker: ({
    onChange,
  }: {
    onChange: (
      sel: { provider_id: string; model: string; reasoning_effort?: string },
      meta: { available: boolean; label: string; isLocalFree: boolean },
    ) => void
  }) => {
    useEffect(() => {
      onChange(
        { provider_id: "prov-1", model: "gpt-test", reasoning_effort: "low" },
        { available: true, label: "GPT Test", isLocalFree: false },
      )
    }, [onChange])
    return createElement("div", { "data-testid": "mock-script-model-picker" }, "Mock Script Picker")
  },
}))

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    fetchForgeSources: vi.fn().mockResolvedValue([
      {
        id: "src-1",
        filename: "第1章.pdf",
        kind: "pdf",
        index_status: "ready",
        chunk_count: 12,
        char_count: 4200,
      },
    ]),
    listAudioOverviews: vi.fn().mockResolvedValue([]),
    listTtsOptions: vi.fn().mockResolvedValue({
      default_key: "edge_tts::zh-CN-XiaoxiaoNeural",
      models: [
        {
          key: "edge_tts::zh-CN-XiaoxiaoNeural",
          engine: "edge_tts",
          provider_id: null,
          provider_name: "Edge TTS",
          model_id: "edge-neural",
          display_name: "Edge Neural TTS（免费开箱即用）",
          is_free: true,
          is_default: true,
          speed_min: 0.7,
          speed_max: 1.4,
          voices: [
            { id: "zh-CN-XiaoxiaoNeural", label: "晓晓" },
            { id: "zh-CN-YunxiNeural", label: "云希" },
          ],
        },
      ],
    }),
  }
})

describe("AudioOverviewView mobile collapsed models regression (P1-2)", () => {
  let host: HTMLDivElement
  let root: ReturnType<typeof createRoot>
  let origInnerWidth: number

  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
    origInnerWidth = window.innerWidth
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 })
    host = document.createElement("div")
    document.body.appendChild(host)
    root = createRoot(host)
  })

  afterEach(() => {
    act(() => root.unmount())
    host.remove()
    Object.defineProperty(window, "innerWidth", { configurable: true, value: origInnerWidth })
    vi.unstubAllGlobals()
  })

  it("keeps ForgeModelPicker mounted when collapsed at 390px so audio-generate-btn is enabled initially", async () => {
    await act(async () => {
      root.render(
        createElement(AudioOverviewView, {
          notebookId: "nb-1",
          notebookTitle: "高等数学",
          focusMode: "create",
        }),
      )
    })

    const toggle = host.querySelector<HTMLButtonElement>('[data-testid="audio-models-toggle"]')
    expect(toggle?.getAttribute("aria-expanded")).toBe("false")

    const body = host.querySelector<HTMLDivElement>(".sn-audio-models-body")
    expect(body).not.toBeNull()
    expect(body?.hidden).toBe(true)

    // Picker MUST stay mounted even while visually collapsed!
    expect(host.querySelector('[data-testid="mock-script-model-picker"]')).not.toBeNull()

    // Main CTA button MUST be enabled on initial render without expanding the panel!
    const genBtn = host.querySelector<HTMLButtonElement>('[data-testid="audio-generate-btn"]')
    expect(genBtn).not.toBeNull()
    expect(genBtn?.disabled).toBe(false)
  })
})
