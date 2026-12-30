// @vitest-environment jsdom
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { usePdfAnnotations } from "./PdfAnnotationLayer"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { deleteSource, deleteSourceFolder, deleteSourceAnnotations, describeError } from "./sourcesApi"
import { formatErrorMessage } from "../journal/api"
import { listObsidianVaults } from "../obsidian/obsidianApi"
import { fetchForgeModels } from "../forge/forgeApi"
import * as cloud from "../../cloud/client"

const send = vi.fn()
const lost = () => new TypeError("Failed to fetch")
const response = (detail: unknown, status = 200) => Response.json(detail, { status })
beforeEach(() => {
  vi.useFakeTimers()
  send.mockReset()
  vi.stubGlobal("fetch", send)
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

it("waits 300ms once and accepts the source-specific missing response", async () => {
  send.mockRejectedValueOnce(lost()).mockResolvedValueOnce(response({
    detail: { code: "not_found", message: "资料不存在或不属于当前课程。" },
  }, 404))
  const done = expect(deleteSource("nb", "a")).resolves.toBeUndefined()
  await vi.advanceTimersByTimeAsync(299)
  expect(send).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(1)
  await done
  expect(send).toHaveBeenCalledTimes(2)
})

it.each([401, 403, 404, 503])("does not replay or swallow HTTP %s", async status => {
  send.mockResolvedValue(response({ detail: { code: "not_found", message: "课程不可用" } }, status))
  await expect(deleteSource("nb", "a")).rejects.toThrow("课程不可用")
  expect(send).toHaveBeenCalledTimes(1)
})

it.each([
  ["sources", () => deleteSource("nb", "a"), []],
  ["source-folders", () => deleteSourceFolder("nb", "a"), []],
  ["sources/a/annotations", () => deleteSourceAnnotations("nb", "a", 2),
    { source_id: "a", source_version: 1, pages: { 3: [{ id: "x" }] } }],
] as const)("reconciles %s against its full list", async (path, remove, items) => {
  send.mockRejectedValueOnce(lost()).mockRejectedValueOnce(new TypeError("Load failed"))
    .mockResolvedValueOnce(response(items))
  const done = expect(remove()).resolves.toBeUndefined()
  await vi.advanceTimersByTimeAsync(301)
  await done
  expect(send).toHaveBeenCalledTimes(3)
  expect(send.mock.calls[2][0]).toBe("/api/v1/notebooks/nb/" + path)
})

it.each(["remaining", "wrong", "partial", "failed", "malformed"])("never assumes deletion on %s", async mode => {
  send.mockRejectedValueOnce(lost()).mockRejectedValueOnce(lost())
  if (mode === "failed") send.mockRejectedValueOnce(lost())
  else send.mockResolvedValueOnce(mode === "partial" ? response([], 206) : response(
    mode === "malformed" ? {} : [{ notebook_id: mode === "wrong" ? "else" : "nb", id: "a" }]))
  const done = expect(deleteSource("nb", "a")).rejects.toThrow(/刷新/)
  await vi.advanceTimersByTimeAsync(301)
  await done
  expect(send).toHaveBeenCalledTimes(3)
})

it.each(["cancel", "switch", "timeout"])("stops on %s even with an unresponsive fetch", async mode => {
  const controller = new AbortController()
  send.mockImplementation(() => mode === "timeout" ? new Promise(() => {}) : Promise.reject(lost()))
  const pending = deleteSource("nb", "a", controller.signal)
  const result = mode === "timeout" ? expect(pending).rejects.toThrow(/刷新/) :
    expect(pending).rejects.toMatchObject({ name: "AbortError" })
  await vi.advanceTimersByTimeAsync(100)
  if (mode === "switch") vi.spyOn(cloud, "account").mockReturnValue({ name: "other", allow_web_search: 0 })
  if (mode === "cancel") controller.abort()
  await vi.advanceTimersByTimeAsync(20000)
  await result
  expect(send).toHaveBeenCalledTimes(1)
})

it("maps browser failures at the four presentation boundaries", async () => {
  send.mockRejectedValue(lost())
  expect(describeError(lost())).toMatch(/刷新/)
  expect(formatErrorMessage(new TypeError("NetworkError when attempting to fetch resource."))).toMatch(/刷新/)
  await expect(fetchForgeModels()).rejects.toThrow(/刷新/)
  await expect(listObsidianVaults()).rejects.toThrow(/刷新/)
  const abort = new DOMException("取消", "AbortError")
  send.mockRejectedValue(abort)
  await expect(fetchForgeModels()).rejects.toBe(abort)
})

it.each([
  ["sources", () => deleteSource("nb","a"), Response.json([], {headers:{"X-Total-Count":"1"}})],
  ["folders", () => deleteSourceFolder("nb","a"), response([{id:"a",notebook_id:"nb"}])],
  ["wrong course", () => deleteSource("nb","a"), response([{id:"b",notebook_id:"other"}])],
  ["wrong annotation owner", () => deleteSourceAnnotations("nb","a"), response({source_id:"b",source_version:2,pages:{}})],
  ["filtered annotations", () => deleteSourceAnnotations("nb","a"), response({source_id:"a",source_version:2,pages:{},has_more:true})],
  ["wrong version", () => deleteSourceAnnotations("nb","a", undefined, undefined, 3), response({source_id:"a",source_version:2,pages:{}})],
  ["annotations", () => deleteSourceAnnotations("nb","a"), response({source_id:"a",source_version:2,pages:{2:[{}]}})],
] as const)("rejects incomplete or nonempty reconciliation for %s", async (_, remove, list) => {
  send.mockRejectedValueOnce(lost()).mockRejectedValueOnce(lost()).mockResolvedValueOnce(list)
  const done = expect(remove()).rejects.toThrow(/刷新/)
  await vi.advanceTimersByTimeAsync(301)
  await done
  expect(send).toHaveBeenCalledTimes(3)
})

it("does not replay a programming error", async () => {
  send.mockRejectedValue(new TypeError("invalid URL"))
  await expect(deleteSource("nb", "a")).rejects.toThrow("invalid URL")
  expect(send).toHaveBeenCalledTimes(1)
})

it("does not acknowledge a gateway login page as a deletion receipt", async () => {
  send.mockResolvedValue(new Response("<html></html>"))
  await expect(deleteSource("nb","a")).rejects.toThrow(/刷新/)
  expect(send).toHaveBeenCalledTimes(1)
})

it("recovers from one disconnect and honors abort before starting", async () => {
  send.mockRejectedValueOnce(lost()).mockResolvedValueOnce(new Response(null, {status:204}))
  const result = expect(deleteSourceFolder("nb","a")).resolves.toBeUndefined()
  await vi.advanceTimersByTimeAsync(300)
  await result
  await expect(deleteSourceFolder("nb","a",AbortSignal.abort())).rejects.toMatchObject({name:"AbortError"})
  expect(send).toHaveBeenCalledTimes(2)
})

it("keeps annotations while waiting and ignores a late clear after cancelling", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  const root = createRoot(document.createElement("div"))
  let current!: ReturnType<typeof usePdfAnnotations>
  function Demo() {
    current = usePdfAnnotations("nb", "a", 1, true)
    return null
  }
  let release!: (value: Response) => void
  send.mockResolvedValueOnce(response({source_id:"a", source_version:1, pages:{1:[{id:"one"}]}}))
    .mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
    .mockResolvedValueOnce(new Response(null, {status:204}))
  try {
    await act(async () => root.render(createElement(Demo)))
    await act(async () => { current.clearAll(); current.clearAll() })
    expect(current.totalCount).toBe(1)
    expect(send).toHaveBeenCalledTimes(2)
    await act(async () => current.cancelClear?.())
    await act(async () => release(new Response(null, {status:204})))
    expect(current.totalCount).toBe(1)
    expect(current.clearNotice).toMatch(/刷新/)
    await act(async () => current.clearAll())
    expect(current.totalCount).toBe(0)
    expect(send).toHaveBeenCalledTimes(3)
  } finally {
    await act(async () => root.unmount())
  }
})
