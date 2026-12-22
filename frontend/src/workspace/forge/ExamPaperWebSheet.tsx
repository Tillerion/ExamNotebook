import { documentPinch } from "../documentPinch"
import { Fragment, useEffect, useMemo, useState, type CSSProperties } from "react"
import { SafeMarkdownContent } from "../markdown"
import { fetchExamStudentContent, type ExamSmartWhitespace, type ForgeAsset } from "./forgeApi"
import { formatExamMarkdownForWeb, splitExamWebBlocks, type ExamWebBlock } from "./forgeTextFormat"
import type { ExamQuestionControls } from "./ExamQuestionSelector"
import type { ExamPdfQuestion } from "./forgeApi"

interface ExamPaperWebSheetProps {
  notebookId: string
  paper: ForgeAsset
  studentOnly: boolean
  smartWhitespace: ExamSmartWhitespace
  style?: CSSProperties
  controls?: ExamQuestionControls
}

function renderBlock(block: ExamWebBlock, key: number) {
  switch (block.kind) {
    case "writing_question":
      return (
        <div key={key} className="sn-exam-writing-question">
          {block.blocks.map(renderBlock)}
          <div className="sn-exam-writing-space" style={{ height: `${block.heightMm}mm` }} aria-hidden="true" />
        </div>
      )
    case "question_with_svg":
      return (
        <div key={key} className="sn-exam-q-with-fig">
          <div className="sn-exam-q-stem">
            <SafeMarkdownContent content={block.stemMarkdown} />
          </div>
          <div className="sn-exam-q-fig">
            <SafeMarkdownContent content={block.svgMarkdown} />
          </div>
        </div>
      )
    case "numbered_answer":
      return (
        <div key={key} className="sn-exam-answer-item">
          <div className="sn-exam-answer-num">{block.num}</div>
          <div className="sn-exam-answer-body">
            <SafeMarkdownContent content={block.bodyMarkdown} />
          </div>
        </div>
      )
    case "answer_key_break":
      return (
        <div
          key={key}
          className="sn-exam-answer-pagebreak"
          data-testid="exam-answer-pagebreak"
          role="separator"
          aria-label="参考答案与解析另起新页"
        >
          <span>参考答案与解析 · 另起新页</span>
        </div>
      )
    case "markdown":
      return <SafeMarkdownContent key={key} content={block.content} />
  }
}

export function ExamPaperWebSheet({
  notebookId,
  paper,
  studentOnly,
  smartWhitespace,
  style,
  controls,
}: ExamPaperWebSheetProps) {
  const [studentMarkdown, setStudentMarkdown] = useState<string | null>(null)
  const [studentError, setStudentError] = useState<string | null>(null)
  const paperId = paper.id
  const revision = paper.revision

  useEffect(() => {
    if (!studentOnly) return
    const controller = new AbortController()
    void fetchExamStudentContent(notebookId, paperId, revision, controller.signal)
      .then(({ content_markdown }) => {
        if (!controller.signal.aborted) setStudentMarkdown(content_markdown)
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setStudentError(err instanceof Error ? err.message : "加载空白答题卷失败")
        }
      })
    return () => controller.abort()
  }, [notebookId, paperId, revision, studentOnly])

  const markdown = studentOnly ? studentMarkdown : paper.content_markdown
  const questions = controls?.questions
  const fragments = useMemo(() => {
    const result: { question?: ExamPdfQuestion; blocks: ExamWebBlock[] }[] = []
    const text = markdown ?? ""
    let offset = 0
    const add = (chunk: string, question?: ExamPdfQuestion) => {
      if (chunk.trim()) {
        const section = question?.section
        result.push({ question, blocks: splitExamWebBlocks(formatExamMarkdownForWeb(chunk, section), smartWhitespace, section) })
      }
    }
    for (const question of questions ?? []) {
      const span = question.sheet_span
      if (!span || span.start < offset || span.end > text.length) continue
      add(text.slice(offset, span.start))
      add(text.slice(span.start, span.end), question)
      offset = span.end
    }
    add(text.slice(offset))
    return result
  }, [markdown, questions, smartWhitespace])
  if (markdown === null) {
    return <div className="sn-typst-pdf-status" role={studentError ? "alert" : "status"}>{studentError ?? "正在读取空白答题卷…"}</div>
  }

  return (
    <article
      className={`sn-forge-paper-sheet sn-forge-exam-sheet${paper.config.exam_style === "standard" ? " is-standard" : ""}`}
      ref={documentPinch} data-testid="exam-paper-sheet"
      style={style}
    >
      <div data-document-layer>{fragments.map(({ question, blocks }, index) => question && controls
        ? <div className="sn-exam-sheet-question" key={question.id} data-selected={controls.selected.includes(question.id)}>
          <label className="sn-exam-sheet-question-check">
            <input type="checkbox" aria-label={`卷面第 ${question.number} 题 ${question.section}`}
              checked={controls.selected.includes(question.id)} onChange={() => controls.toggle(question.id)} />
          </label>
          <div>{blocks.map(renderBlock)}</div>
        </div>
        : <Fragment key={`text-${index}`}>{blocks.map(renderBlock)}</Fragment>)}</div>
    </article>
  )
}
