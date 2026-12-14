import { useState } from "react"
import { CopyMorphButton } from "../../motion"
import { formatCitationLocator } from "../api"
import { AnswerCitations, CitationMarkers } from "../AnswerCitations"
import { LearningQuizBlock } from "../learning/LearningQuizBlock"
import { LearningSupplyDemandBlock } from "../learning/LearningSupplyDemandBlock"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import type { AnswerOrigin, CitationSnapshot } from "../types"
import { RichChartBlock } from "./RichChartBlock"
import { RichDataTableBlock } from "./RichDataTableBlock"
import { RichDiagramBlock } from "./RichDiagramBlock"
import { RichFlashcardsBlock } from "./RichFlashcardsBlock"
import { RichGlossaryBlock } from "./RichGlossaryBlock"
import { RichInteractiveLabBlock } from "./RichInteractiveLabBlock"
import { RichMetricCardsBlock } from "./RichMetricCardsBlock"
import { RichQuizSetBlock } from "./RichQuizSetBlock"
import { RichSourceImageBlock } from "./RichSourceImageBlock"
import type { AnswerContentV3, MarkdownBasisV3 } from "./types"
import "./rich.css"

function basisToLabel(
  origin: AnswerOrigin,
  basis?: MarkdownBasisV3 | null,
): string {
  if (basis === "course_excerpt") return "资料原文"
  if (basis === "course_derived") return "基于资料的计算"
  if (basis === "teaching_example") return "教学示例"
  switch (origin) {
    case "course":
      return "资料原文"
    case "general":
      return "模型常识"
    case "demo":
      return "演示说明"
    case "insufficient":
      return "依据不足"
  }
}

export function serializeV3ToMarkdown(answer: AnswerContentV3): string {
  const sections: string[] = []
  for (const block of answer.blocks) {
    if (block.kind === "markdown") {
      sections.push(block.markdown.trim())
    } else if (block.kind === "metric_cards") {
      const heading = block.title ? `### ${block.title}\n` : ""
      const rows = block.cards.map(
        (c) =>
          `- **${c.label}**：${c.value}${c.unit ? ` ${c.unit}` : ""}${c.delta ? `（${c.delta}）` : ""}${c.note ? ` — ${c.note}` : ""}`,
      )
      sections.push(`${heading}${rows.join("\n")}`)
    } else if (block.kind === "chart") {
      const header = `| ${block.x_label || "分类"} | ${block.series.map((s) => s.name).join(" | ")} |`
      const sep = `| --- | ${block.series.map(() => "---").join(" | ")} |`
      const rows = block.categories.map(
        (cat, idx) =>
          `| ${cat} | ${block.series.map((s) => String(s.values[idx] ?? "")).join(" | ")} |`,
      )
      sections.push(`### ${block.title}\n\n${header}\n${sep}\n${rows.join("\n")}`)
    } else if (block.kind === "diagram") {
      const desc =
        block.diagram_type === "flowchart"
          ? block.nodes.map((n) => `${n.label}${n.sublabel ? `（${n.sublabel}）` : ""}`).join(" → ")
          : block.curves.map((c) => c.name).join("、")
      sections.push(`### ${block.title}\n\n> 图解摘要：${desc}${block.caption ? `\n> ${block.caption}` : ""}`)
    } else if (block.kind === "quiz") {
      const opts = block.options.map((o) => `- ${o.id}. ${o.text}`).join("\n")
      sections.push(`### ${block.title}\n\n${block.prompt}\n\n${opts}\n\n**参考答案**：${block.correct_option_id}（${block.explanation}）`)
    } else if (block.kind === "source_image") {
      sections.push(`> 课程原图：${block.title || block.citation_id}${block.caption ? ` — ${block.caption}` : ""}`)
    } else if (block.kind === "interactive_lab") {
      const ctrls = block.controls.map((c) => `${c.label}（默认 ${c.default_value}${c.unit}）`).join("、")
      sections.push(`### ${block.title}\n\n> 动态参数模拟：${ctrls}${block.caption ? `\n> ${block.caption}` : ""}`)
    } else if (block.kind === "data_table") {
      const header = `| ${block.columns.map((c) => (c.unit ? `${c.label} (${c.unit})` : c.label)).join(" | ")} |`
      const sep = `| ${block.columns.map(() => "---").join(" | ")} |`
      const rows = block.rows.map((r) => `| ${r.join(" | ")} |`)
      sections.push(`### ${block.title}\n\n${header}\n${sep}\n${rows.join("\n")}`)
    } else if (block.kind === "glossary") {
      const items = block.terms.map((t) => `- **${t.term}**：${t.short_def}`)
      sections.push(`### ${block.title}\n\n${items.join("\n")}`)
    } else if (block.kind === "flashcards") {
      const items = block.cards.map((c, idx) => `${idx + 1}. **${c.front}**\n   - ${c.back}`)
      sections.push(`### ${block.title}\n\n${items.join("\n")}`)
    } else if (block.kind === "quiz_set") {
      const items = block.questions.map((q, idx) => {
        const ans =
          q.question_type === "numeric"
            ? `${q.numeric_answer ?? ""}${q.numeric_unit ? ` ${q.numeric_unit}` : ""}`
            : q.correct_option_id ?? ""
        return `${idx + 1}. ${q.prompt}\n   - **参考答案**：${ans}（${q.explanation}）`
      })
      sections.push(`### ${block.title}\n\n${items.join("\n")}`)
    }
  }
  if (answer.citations.length > 0) {
    const refs = answer.citations.map(
      (c) => `- [${c.citation_id}] ${c.filename}（${formatCitationLocator(c.locator)}）`,
    )
    sections.push(`#### 参考出处\n${refs.join("\n")}`)
  }
  return sections.filter(Boolean).join("\n\n")
}

export interface RichReplyV3ViewProps {
  notebookId: string
  messageId: string
  answer: AnswerContentV3
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  unavailableCitationKeys?: ReadonlySet<string>
  onSaveToNote?: (markdown: string, suggestedTitle?: string) => void
  onFollowUp?: (prefill: string) => void
  onBranchFromMessage?: (messageId: string) => void
}

export function RichReplyV3View({
  notebookId,
  messageId,
  answer,
  onOpenCitation,
  unavailableCitationKeys,
  onSaveToNote,
  onFollowUp,
  onBranchFromMessage,
}: RichReplyV3ViewProps) {
  const [copiedAll, setCopiedAll] = useState(false)

  const citationsById = new Map<string, CitationSnapshot>(
    answer.citations.map((c) => [c.citation_id, c]),
  )

  async function handleCopyMarkdown() {
    try {
      await navigator.clipboard.writeText(serializeV3ToMarkdown(answer))
      setCopiedAll(true)
      window.setTimeout(() => setCopiedAll(false), 1800)
    } catch {
      // Ignore clipboard failures
    }
  }

  return (
    <div className="sn-journal-answer-v3" data-rich-reply="v3">
      {answer.blocks.map((block, idx) => {
        const blockKey = `${block.kind}-${idx}`

        if (block.kind === "degraded") {
          return (
            <div
              key={`${messageId}-${blockKey}`}
              className="sn-rich-degraded"
              data-rich-kind="degraded"
              role="note"
            >
              <span className="sn-rich-degraded-tag">组件降级</span>
              <span>{block.reason}</span>
            </div>
          )
        }

        if (block.kind === "markdown") {
          return (
            <div
              key={`${messageId}-${blockKey}`}
              className="sn-journal-answer-part"
              data-origin={block.origin}
              data-basis={block.basis ?? undefined}
            >
              <div className="sn-journal-part-origin">
                <span>{basisToLabel(block.origin, block.basis)}</span>
                {onFollowUp && block.origin !== "insufficient" && (
                  <button
                    type="button"
                    className="sn-rich-action-btn"
                    onClick={() => {
                      const snippet = block.markdown.replace(/\s+/g, " ").trim().slice(0, 72)
                      onFollowUp(`> ${snippet}${block.markdown.length > 72 ? "…" : ""}\n\n请进一步解释：`)
                    }}
                  >
                    追问此段
                  </button>
                )}
              </div>
              <SafeMarkdownContent content={block.markdown} />
              <CitationMarkers messageId={messageId} ids={block.citation_ids} citations={citationsById} />
            </div>
          )
        }

        if (block.kind === "source_image") {
          return (
            <RichSourceImageBlock
              key={`${messageId}-${blockKey}`}
              notebookId={notebookId}
              block={block}
              citation={citationsById.get(block.citation_id)}
              onOpenCitation={onOpenCitation}
              onFollowUp={onFollowUp}
            />
          )
        }

        const citationsSlot =
          block.citation_ids.length > 0 ? (
            <CitationMarkers messageId={messageId} ids={block.citation_ids} citations={citationsById} />
          ) : null

        if (block.kind === "diagram") {
          return (
            <RichDiagramBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
              onFollowUp={onFollowUp}
            />
          )
        }

        if (block.kind === "chart") {
          return (
            <RichChartBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
              onFollowUp={onFollowUp}
            />
          )
        }

        if (block.kind === "metric_cards") {
          return (
            <RichMetricCardsBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
              onFollowUp={onFollowUp}
            />
          )
        }

        const renderCustomCitations = (
          cids: readonly string[],
          _keySuffix: string,
        ) =>
          cids.length > 0 ? (
            <CitationMarkers messageId={messageId} ids={cids} citations={citationsById} />
          ) : null

        if (block.kind === "interactive_lab") {
          return (
            <RichInteractiveLabBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
              onFollowUp={onFollowUp}
            />
          )
        }

        if (block.kind === "data_table") {
          return (
            <RichDataTableBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
            />
          )
        }

        if (block.kind === "glossary") {
          return (
            <RichGlossaryBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              renderCitations={renderCustomCitations}
            />
          )
        }

        if (block.kind === "flashcards") {
          return (
            <RichFlashcardsBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              renderCitations={renderCustomCitations}
            />
          )
        }

        if (block.kind === "quiz_set") {
          return (
            <RichQuizSetBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              renderCitations={renderCustomCitations}
              onSaveToNote={onSaveToNote}
            />
          )
        }

        if (block.kind === "quiz") {
          return (
            <LearningQuizBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
            />
          )
        }

        return (
          <LearningSupplyDemandBlock
            key={`${messageId}-${blockKey}`}
            block={{
              ...block,
              data_origin: block.data_origin === "example" ? "example" : "course",
            }}
            citationsSlot={citationsSlot}
          />
        )
      })}

      <AnswerCitations messageId={messageId} citations={citationsById}
        onOpenCitation={onOpenCitation} unavailable={unavailableCitationKeys} />
      <div className="sn-rich-msg-actions" role="group" aria-label="回复操作">
        <CopyMorphButton
          className="sn-rich-action-btn"
          label="复制 Markdown"
          copiedLabel="已复制 Markdown"
          copied={copiedAll}
          onCopy={handleCopyMarkdown}
        />
        {onSaveToNote && (
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() => onSaveToNote(serializeV3ToMarkdown(answer))}
          >
            保存到笔记
          </button>
        )}
        {onBranchFromMessage && (
          <button
            type="button"
            className="sn-rich-action-btn"
            data-testid={`branch-msg-${messageId}`}
            onClick={() => onBranchFromMessage(messageId)}
          >
            创建分支
          </button>
        )}
      </div>
    </div>
  )
}
