import { describe, expect, it } from "vitest"
import {
  audioOverviewDownloadUrl,
  BOOK_DEPTH_OPTIONS,
  PPT_DENSITY_OPTIONS,
  PPT_LENGTH_OPTIONS,
  PPT_PURPOSE_OPTIONS,
  PPT_THEME_OPTIONS,
  presentationExportUrl,
  studyBookExportUrl,
} from "./forgeApi"
import { forgeColorTone } from "./ForgeFeedList"

describe("V2-6d multimedia Forge helpers", () => {
  it("exposes native PPT themes, purposes, densities, auto length presets and triple export URLs", () => {
    expect(PPT_THEME_OPTIONS.map((t) => t.value)).toEqual([
      "academic_blue",
      "ink_minimal",
      "warm_editorial",
      "dark_tech",
    ])
    expect(PPT_PURPOSE_OPTIONS.map((p) => p.value)).toEqual([
      "lecture",
      "exam_sprint",
      "defense",
      "self_study",
    ])
    expect(PPT_DENSITY_OPTIONS.map((d) => d.value)).toEqual([
      "concise",
      "balanced",
      "detailed",
    ])
    expect(PPT_LENGTH_OPTIONS.map((l) => l.value)).toEqual([
      "auto",
      "brief",
      "standard",
      "custom",
    ])
    expect(PPT_LENGTH_OPTIONS.map((l) => l.rangeHint)).toEqual([
      "6–32 页",
      "6–10 页",
      "12–20 页",
      "4–40 页",
    ])
    expect(presentationExportUrl("nb-1", "p-1", "pptx")).toBe(
      "/api/v1/notebooks/nb-1/forge/presentations/p-1/export?format=pptx",
    )
    expect(presentationExportUrl("nb-1", "p-1", "pdf")).toBe(
      "/api/v1/notebooks/nb-1/forge/presentations/p-1/export?format=pdf",
    )
    expect(presentationExportUrl("nb-1", "p-1", "md")).toBe(
      "/api/v1/notebooks/nb-1/forge/presentations/p-1/export?format=md",
    )
  })

  it("builds audio download URL and maps feed tones cleanly", () => {
    expect(audioOverviewDownloadUrl("nb-1", "a-1")).toBe(
      "/api/v1/notebooks/nb-1/forge/audio-overviews/a-1/stream?download=1",
    )
    expect(forgeColorTone("presentation")).toBe("slides")
    expect(forgeColorTone("audio_overview")).toBe("audio")
    expect(forgeColorTone("study_book")).toBe("book")
    expect(forgeColorTone("study-book")).toBe("book")
  })

  it("exposes V2-6b study book depth presets and full/chapter export URLs", () => {
    expect(BOOK_DEPTH_OPTIONS.map((d) => d.value)).toEqual([
      "exam_sprint",
      "standard",
      "deep",
    ])
    expect(studyBookExportUrl("nb-1", "b-1", "md")).toBe(
      "/api/v1/notebooks/nb-1/forge/books/b-1/export?format=md",
    )
    expect(studyBookExportUrl("nb-1", "b-1", "pdf", "ch-2")).toBe(
      "/api/v1/notebooks/nb-1/forge/books/b-1/export?format=pdf&chapter_id=ch-2",
    )
  })
})
