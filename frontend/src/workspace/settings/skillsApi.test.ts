import { afterEach, expect, it, vi } from "vitest"
import { importSkillUpload, importSkillUrl } from "./skillsApi"

afterEach(() => vi.unstubAllGlobals())

it("passes the preview fingerprint on URL confirmation and explains stale content", async () => {
  const fingerprint = "a".repeat(64)
  const message = "文件与已预览的内容不一致或尚未预览，请重新预览后确认导入。"
  const fetchMock = vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ detail: { code: "skill_preview_changed", message } }),
    { status: 409 },
  ))
  vi.stubGlobal("fetch", fetchMock)

  await expect(importSkillUrl("https://skills.example.test/SKILL.md", true, fingerprint))
    .rejects.toThrow(message)
  expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
    url: "https://skills.example.test/SKILL.md",
    confirm: true,
    expected_sha256: fingerprint,
  })
})

it("passes the preview fingerprint with a confirmed upload", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ saved: false }),
    { status: 200 },
  ))
  vi.stubGlobal("fetch", fetchMock)
  const fingerprint = "b".repeat(64)

  await importSkillUpload(new File(["# Synthetic content"], "synthetic.md"), true, fingerprint)

  const form = fetchMock.mock.calls[0][1].body as FormData
  expect(form.get("expected_sha256")).toBe(fingerprint)
  expect(form.get("confirm")).toBe("true")
})
