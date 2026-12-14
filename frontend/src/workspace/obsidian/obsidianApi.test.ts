// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { WORKSPACE_ACTION_HEADER } from "../settings/storageApi"
import {
  createObsidianVault,
  listObsidianVaults,
  previewCourseObsidianSync,
  runCourseObsidianSync,
  scanCourseObsidianMount,
  upsertCourseObsidianBinding,
} from "./obsidianApi"

describe("obsidianApi client headers & payloads", () => {
  const fetchSpy = vi.fn()

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchSpy)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.clearAllMocks()
  })

  it("keeps the server message and code for a failed mount scan", async () => {
    fetchSpy.mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({ detail: { code: "source_save_failed", message: "暂时无法保存课程资料。" } }),
    })

    await expect(scanCourseObsidianMount("nb-1")).rejects.toMatchObject({
      status: 503,
      code: "source_save_failed",
      message: "暂时无法保存课程资料。",
    })
  })

  it("sends same-origin credentials and X-ExamNotebook-Action on all write calls", async () => {
    fetchSpy.mockResolvedValue({
      ok: true,
      json: async () => ({ vaults: [], default_sync_modules: {}, sync_module_labels: {} }),
    })

    await listObsidianVaults()
    expect(fetchSpy).toHaveBeenLastCalledWith("/api/v1/obsidian/vaults", {
      credentials: "same-origin",
    })

    await createObsidianVault({ name: "MyVault", root_path: "D:\\Vault" })
    const [, createInit] = fetchSpy.mock.calls[1]
    expect(createInit.method).toBe("POST")
    expect(createInit.credentials).toBe("same-origin")
    expect(createInit.headers["X-ExamNotebook-Action"]).toBe(WORKSPACE_ACTION_HEADER)

    await upsertCourseObsidianBinding("nb-1", {
      vault_id: "v-1",
      mount_mode: "folder",
      mount_value: "数据库",
      mount_enabled: true,
      sync_target_subdir: "",
      auto_sync: false,
      copy_originals: false,
      mistake_granularity: "per_item",
      sync_modules: { study_books: true },
      scan_now: true,
    })
    const [bindUrl, bindInit] = fetchSpy.mock.calls[2]
    expect(bindUrl).toBe("/api/v1/notebooks/nb-1/obsidian/binding")
    expect(bindInit.method).toBe("PUT")
    expect(bindInit.headers["X-ExamNotebook-Action"]).toBe(WORKSPACE_ACTION_HEADER)

    await previewCourseObsidianSync("nb-1", { copy_originals: false })
    expect(fetchSpy.mock.calls[3][0]).toBe("/api/v1/notebooks/nb-1/obsidian/sync/preview")

    await runCourseObsidianSync("nb-1", { mistake_granularity: "by_topic" })
    expect(fetchSpy.mock.calls[4][0]).toBe("/api/v1/notebooks/nb-1/obsidian/sync/run")
  })
})
