import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  describePreviewSubdirectory,
  fetchStorageSettings,
  formatByteLimit,
  migrateStorageDirectory,
  pickStorageDirectory,
  previewStorageMigration,
  StorageApiError,
} from "./storageApi"
import { StorageSettings } from "./StorageSettings"

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("storage settings HTTP API helpers", () => {
  test("calls pick-directory, preview, and PUT storage endpoints with workspace action header", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          path: "C:\\Data\\workspace",
          default_path: "C:\\Data\\workspace",
          max_upload_bytes: 256 * 1024 * 1024,
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ path: "D:\\MyFolder" }))
      .mockResolvedValueOnce(jsonResponse({ path: null }))
      .mockResolvedValueOnce(
        jsonResponse({
          path: "D:\\MyFolder\\ExamNotebook",
          use_subdirectory: true,
          current_path: "C:\\Data\\workspace",
          requested_path: "D:\\MyFolder",
          reason: "parent_non_empty",
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          path: "D:\\MyFolder\\ExamNotebook",
          default_path: "C:\\Data\\workspace",
          max_upload_bytes: 256 * 1024 * 1024,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          path: "D:\\DirectFolder",
          default_path: "C:\\Data\\workspace",
          max_upload_bytes: 256 * 1024 * 1024,
        }),
      )

    vi.stubGlobal("fetch", fetchMock)

    const current = await fetchStorageSettings()
    expect(current.path).toBe("C:\\Data\\workspace")
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/settings/storage",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    )

    expect(await pickStorageDirectory()).toEqual({ path: "D:\\MyFolder" })
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/settings/storage/pick-directory",
      expect.objectContaining({
        method: "POST",
        headers: { "X-ExamNotebook-Action": "workspace" },
      }),
    )

    expect(await pickStorageDirectory()).toEqual({ path: null })

    const preview = await previewStorageMigration({
      path: "D:\\MyFolder",
      use_subdirectory: true,
    })
    expect(preview.use_subdirectory).toBe(true)
    expect(preview.path).toBe("D:\\MyFolder\\ExamNotebook")
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/settings/storage/preview",
      expect.objectContaining({
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-ExamNotebook-Action": "workspace",
        },
        body: JSON.stringify({ path: "D:\\MyFolder", use_subdirectory: true }),
      }),
    )

    const migrated = await migrateStorageDirectory(
      preview.path,
      preview.current_path,
    )
    expect(migrated.path).toBe("D:\\MyFolder\\ExamNotebook")
    expect(fetchMock).toHaveBeenNthCalledWith(
      5,
      "/api/v1/settings/storage",
      expect.objectContaining({
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-ExamNotebook-Action": "workspace",
        },
        body: JSON.stringify({
          path: "D:\\MyFolder\\ExamNotebook",
          expected_current_path: "C:\\Data\\workspace",
        }),
      }),
    )

    const legacyMigrated = await migrateStorageDirectory("D:\\DirectFolder")
    expect(legacyMigrated.path).toBe("D:\\DirectFolder")
    expect(fetchMock).toHaveBeenNthCalledWith(
      6,
      "/api/v1/settings/storage",
      expect.objectContaining({
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-ExamNotebook-Action": "workspace",
        },
        body: JSON.stringify({ path: "D:\\DirectFolder" }),
      }),
    )
  })

  test("parses structured workspace error responses", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonResponse(
        {
          detail: {
            code: "directory_picker_unavailable",
            message: "当前环境无法打开本机文件夹选择器，请手动输入目标路径。",
          },
        },
        503,
      ),
    )
    vi.stubGlobal("fetch", fetchMock)

    await expect(pickStorageDirectory()).rejects.toEqual(
      new StorageApiError(
        503,
        "directory_picker_unavailable",
        "当前环境无法打开本机文件夹选择器，请手动输入目标路径。",
      ),
    )
  })

  test("formats byte limits and subdirectory preview notes cleanly", () => {
    expect(formatByteLimit(null)).toBe("无固定上限")
    expect(formatByteLimit(256 * 1024 * 1024)).toBe("256 MiB")
    expect(formatByteLimit(2 * 1024 ** 3)).toBe("2 GiB")

    expect(
      describePreviewSubdirectory({
        use_subdirectory: false,
        reason: "direct_new",
      }),
    ).toBeNull()
    expect(
      describePreviewSubdirectory({
        use_subdirectory: true,
        reason: "parent_non_empty",
      }),
    ).toContain("ExamNotebook")
    expect(
      describePreviewSubdirectory({
        use_subdirectory: true,
        reason: "drive_root",
      }),
    ).toContain("磁盘根目录")
  })
})

describe("StorageSettings component baseline markup", () => {
  test("exports StorageSettings with preserved accessible section label", () => {
    const html = renderToStaticMarkup(createElement(StorageSettings, {}))
    expect(html).toContain('aria-label="存储设置"')
    expect(html).toContain("正在读取存储设置")
  })
})
