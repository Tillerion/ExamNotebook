import { afterEach, describe, expect, it, vi } from "vitest"
import { fetchForgeModels, type ForgeCodexStatus } from "./forgeApi"
import { getSharedForgeModels, invalidateForgeModels } from "./forgeModelCatalog"

const reply = (status: ForgeCodexStatus) => ({
  ok: true,
  json: async () => ({
    available: true,
    models: [{ provider_kind: "hub" }],
    codex_status: status,
  }),
})

describe("Forge model directory refresh", () => {
  afterEach(() => vi.unstubAllGlobals())

  it("discards a late catalog from before a platform change and shares the fresh request", async () => {
    let finish!: (result: ReturnType<typeof reply>) => void
    const waiting = new Promise<ReturnType<typeof reply>>(resolve => { finish = resolve })
    const fetch = vi.fn().mockReturnValueOnce(waiting).mockResolvedValueOnce(reply("disabled"))
    vi.stubGlobal("fetch", fetch)
    const old = getSharedForgeModels(true)
    invalidateForgeModels()
    const fresh = getSharedForgeModels()
    expect(getSharedForgeModels()).toBe(fresh)
    expect((await fresh).codex_status).toBe("disabled")
    finish(reply("ready"))
    await old
    expect((await getSharedForgeModels()).codex_status).toBe("disabled")
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(fetch).toHaveBeenLastCalledWith("/api/v1/forge/models", expect.anything())
    invalidateForgeModels()
  })

  it("bypasses the server catalog cache on manual refresh", async () => {
    const fetch = vi.fn().mockResolvedValue(reply("ready"))
    vi.stubGlobal("fetch", fetch)
    await fetchForgeModels({ refresh: true })
    expect(fetch).toHaveBeenCalledWith("/api/v1/forge/models?refresh=true", expect.anything())
  })

  it("keeps an API-only partial result out of cache until Codex recovers", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(reply("error"))
      .mockResolvedValueOnce(reply("stale"))
      .mockResolvedValueOnce(reply("ready"))
    vi.stubGlobal("fetch", fetch)

    expect((await getSharedForgeModels(true)).codex_status).toBe("error")
    expect((await getSharedForgeModels()).codex_status).toBe("stale")
    expect((await getSharedForgeModels()).codex_status).toBe("ready")
    expect((await getSharedForgeModels()).codex_status).toBe("ready")
    expect(fetch).toHaveBeenCalledTimes(3)
  })
})
