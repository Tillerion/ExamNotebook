import { describe, expect, test } from "vitest"
import {
  formatFullDateTime,
  formatParserDisplayName,
  formatRetrievalStrategyLabel,
  formatSourceTypeLabel,
} from "./SourcePropertiesDialog"
import { sourcePropertiesUrl } from "./sourcesApi"

describe("SourcePropertiesDialog helpers", () => {
  test("builds encoded properties URL", () => {
    expect(sourcePropertiesUrl("nb-1", "src-2")).toBe(
      "/api/v1/notebooks/nb-1/sources/src-2/properties",
    )
  })

  test("formats human-friendly file types and timestamps", () => {
    expect(formatSourceTypeLabel("markdown", ".md")).toBe("Markdown 文档 (.md)")
    expect(formatSourceTypeLabel("pdf", ".pdf")).toBe("PDF 文档 (.pdf)")
    expect(formatFullDateTime(null)).toBe("—")
    expect(formatFullDateTime("2026-12-03T01:15:30Z")).toMatch(/2026年12月\d+日 \d{2}:\d{2}:\d{2}/)
  })

  test("formats indexing engine display names across parsers and image methods", () => {
    expect(
      formatParserDisplayName({
        kind: "pdf",
        index_status: "ready",
        index_parser: "mineru",
        index_image_method: null,
        index_pdf_progress: { processed_pages: 40, total_pages: 40 },
      }),
    ).toBe("MinerU 云端解析（分段 40/40 页）")

    expect(
      formatParserDisplayName({
        kind: "image",
        index_status: "ready",
        index_parser: "builtin",
        index_image_method: "vision_llm",
        index_pdf_progress: null,
      }),
    ).toBe("视觉大模型识图（Vision LLM）")

    expect(
      formatParserDisplayName({
        kind: "markdown",
        index_status: "ready",
        index_parser: "builtin",
        index_image_method: null,
        index_pdf_progress: null,
      }),
    ).toBe("内置解析器（纯文本 / Markdown 切块）")

    expect(
      formatParserDisplayName({
        kind: "document",
        index_status: "unsupported",
        index_parser: null,
        index_image_method: null,
        index_pdf_progress: null,
      }),
    ).toBe("当前格式不支持索引")
  })

  test("formats direct-read vs hybrid retrieval strategy label", () => {
    expect(
      formatRetrievalStrategyLabel({
        index_status: "ready",
        chunk_count: 8,
        total_chars: 12000,
        direct_read_eligible: true,
        direct_read_max_chars: 45000,
        embedding_count: 8,
        outline_node_count: 3,
      }),
    ).toContain("全文直读")

    const longLabel = formatRetrievalStrategyLabel({
      index_status: "ready",
      chunk_count: 140,
      total_chars: 98000,
      direct_read_eligible: false,
      direct_read_max_chars: 45000,
      embedding_count: 140,
      outline_node_count: 12,
    })
    expect(longLabel).toContain("混合检索")
    expect(longLabel).toContain("PageIndex")
  })
})
