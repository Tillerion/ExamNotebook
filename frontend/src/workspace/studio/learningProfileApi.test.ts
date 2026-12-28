import { afterEach, describe, expect, test, vi } from "vitest"
import { FORGE_STUDY_TOOLS } from "../forge/forgeLaunchIntent"
import {
  enrichCourseConceptNodes,
  extractCourseLearningProfile,
  previewMemoryExtraction,
  fetchCourseLearningProfile,
  generateCourseConceptGraph,
  patchConceptNode,
  updateCourseStudyPath,
} from "./learningProfileApi"

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("learningProfileApi CSRF/workspace action header regression", () => {
  test("sends exact X-ExamNotebook-Action: workspace header on all write requests and omits it on GET", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(
      async () =>
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    )
    vi.stubGlobal("fetch", fetchMock)

    await fetchCourseLearningProfile("nb-1")
    await generateCourseConceptGraph("nb-1", {
      replace_existing: false,
      max_nodes: 16,
      user_prompt: "老师划重点：第 3 章必考",
      model: "glm-5",
      reasoning_effort: "high",
    })
    await enrichCourseConceptNodes("nb-1", {
      titles: ["伊藤引理", "Delta 对冲"],
      priority_tier: "red",
      model: "glm-5",
    })
    await patchConceptNode("nb-1", "node-1", { priority_tier: "yellow", chapter_label: "第 3 章" })
    await previewMemoryExtraction("nb-1")
    await extractCourseLearningProfile("nb-1", "a".repeat(64))
    await updateCourseStudyPath("nb-1", { mode: "chapter", view_layout: "quadrant" })

    expect(fetchMock).toHaveBeenCalledTimes(7)
    expect(fetchMock.mock.calls[4][0]).toMatch(/extract\/preview$/)
    expect(JSON.parse(String(fetchMock.mock.calls[5][1]?.body))).toEqual({ revision: "a".repeat(64) })

    // GET omits write header
    const getHeaders = fetchMock.mock.calls[0]?.[1]?.headers as Record<string, string>
    expect(getHeaders["X-ExamNotebook-Action"]).toBeUndefined()

    // POST / PATCH / PUT include exact X-ExamNotebook-Action: workspace
    for (const idx of [1, 2, 3, 4, 5, 6]) {
      const init = fetchMock.mock.calls[idx]?.[1]
      const headers = init?.headers as Record<string, string>
      expect(headers["X-ExamNotebook-Action"]).toBe("workspace")
      expect(headers["workspace"]).toBeUndefined()
      expect(init?.credentials).toBe("same-origin")
    }

    // Verify V2-5.1 enrich-nodes payload & endpoint
    expect(String(fetchMock.mock.calls[2]?.[0])).toContain("/concept-graph/enrich-nodes")
    const enrichBody = JSON.parse(String(fetchMock.mock.calls[2]?.[1]?.body))
    expect(enrichBody.titles).toEqual(["伊藤引理", "Delta 对冲"])
    expect(enrichBody.priority_tier).toBe("red")
  })

  test("FORGE_STUDY_TOOLS registry builds contextual prompts for all linked Forge modules", () => {
    expect(FORGE_STUDY_TOOLS.map((t) => t.target)).toEqual([
      "quiz",
      "exam-paper",
      "flashcards",
      "report",
      "mindmap",
      "interactive-html",
      "mistakes",
    ])
    for (const tool of FORGE_STUDY_TOOLS) {
      const prompt = tool.buildPrompt("伊藤引理", "侧重推导步骤", "第 4 章")
      expect(prompt).toContain("伊藤引理")
      if (tool.target !== "mistakes") {
        expect(prompt).toContain("侧重推导步骤")
      }
    }
  })
})
