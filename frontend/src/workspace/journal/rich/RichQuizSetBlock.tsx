import { useMemo, useState } from "react"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import type { QuizSetQuestion, QuizSetRichBlock } from "./types"

function originLabel(origin: QuizSetRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

function gradeQuestion(q: QuizSetQuestion, rawAnswer: string | undefined): boolean {
  const ans = (rawAnswer ?? "").trim()
  if (!ans) return false
  if (q.question_type === "numeric") {
    if (typeof q.numeric_answer !== "number" || !Number.isFinite(q.numeric_answer)) {
      return false
    }
    const numberText = q.numeric_unit && ans.endsWith(q.numeric_unit)
      ? ans.slice(0, -q.numeric_unit.length).trim()
      : ans
    const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i
    const grouped = /^[+-]?\d{1,3}(?:[,，]\d{3})+(?:\.\d+)?$/
    if (!decimal.test(numberText) && !grouped.test(numberText)) return false
    const val = Number(numberText.replace(/[,，]/g, ""))
    if (!Number.isFinite(val)) return false
    return Math.abs(val - q.numeric_answer) <= Math.max(0, q.numeric_tolerance) + 1e-9
  }
  return ans === q.correct_option_id
}

export interface RichQuizSetBlockProps {
  block: QuizSetRichBlock
  renderCitations?: (citationIds: readonly string[], keySuffix: string) => React.ReactNode
  onSaveToNote?: (markdown: string, suggestedTitle: string) => void
}

export function RichQuizSetBlock({
  block,
  renderCitations,
  onSaveToNote,
}: RichQuizSetBlockProps) {
  const [answers, setAnswers] = useState(() => new Map<string, string>())
  const [submitted, setSubmitted] = useState(false)

  const answeredCount = useMemo(
    () =>
      block.questions.filter((q) => Boolean(answers.get(q.id)?.trim())).length,
    [answers, block.questions],
  )

  const summary = useMemo(() => {
    if (!submitted) return null
    let correct = 0
    const wrongTags: string[] = []
    const wrongItems: QuizSetQuestion[] = []
    for (const q of block.questions) {
      if (gradeQuestion(q, answers.get(q.id))) {
        correct += 1
      } else {
        wrongItems.push(q)
        if (q.knowledge_tag && !wrongTags.includes(q.knowledge_tag)) {
          wrongTags.push(q.knowledge_tag)
        }
      }
    }
    return {
      correct,
      total: block.questions.length,
      rate: Math.round((correct / Math.max(1, block.questions.length)) * 100),
      wrongItems,
      wrongTags,
    }
  }, [answers, block.questions, submitted])

  const handleRetry = () => {
    setAnswers(new Map())
    setSubmitted(false)
  }

  const handleSaveMistakesToNote = () => {
    if (!onSaveToNote || !summary || summary.wrongItems.length === 0) return
    const md = [
      `## ${block.title} · 错题复盘（得分 ${summary.correct}/${summary.total}）`,
      ...summary.wrongItems.map((q, idx) => {
        const stdAns =
          q.question_type === "numeric"
            ? `${q.numeric_answer ?? ""}${q.numeric_unit ? ` ${q.numeric_unit}` : ""}`
            : q.correct_option_id ?? ""
        return `### ${idx + 1}. ${q.prompt}\n- **你的作答**：${answers.get(q.id) || "未作答"}\n- **参考答案**：${stdAns}\n- **解析**：${q.explanation}${q.knowledge_tag ? `\n- **知识点**：${q.knowledge_tag}` : ""}`
      }),
    ].join("\n\n")
    onSaveToNote(md, `${block.title} 错题复盘`)
  }

  return (
    <section
      className="sn-learning-block sn-rich-quiz-set"
      data-rich-kind="quiz_set"
      aria-label={`随堂测验：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${
              block.data_origin === "example" ? "example" : "course"
            }`}
          >
            {originLabel(block.data_origin)}
          </span>
          <span className="sn-learning-type-tag">
            在线测验 · {block.questions.length} 题
          </span>
        </div>
        {submitted && (
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={handleRetry}
          >
            重新作答
          </button>
        )}
      </div>

      <ol className="sn-quizset-list">
        {block.questions.map((q, qIdx) => {
          const userAns = answers.get(q.id) ?? ""
          const isCorrect = submitted ? gradeQuestion(q, userAns) : null
          return (
            <li
              key={q.id}
              className={`sn-quizset-item${
                submitted ? (isCorrect ? " is-correct" : " is-wrong") : ""
              }`}
            >
              <div className="sn-quizset-qhead">
                <span className="sn-quizset-qnum">第 {qIdx + 1} 题</span>
                <span className="sn-quizset-qtype">
                  {q.question_type === "numeric"
                    ? "数值题"
                    : q.question_type === "true_false"
                      ? "判断题"
                      : "单选题"}
                </span>
                {q.knowledge_tag && (
                  <span className="sn-quizset-ktag">{q.knowledge_tag}</span>
                )}
              </div>

              <div className="sn-quizset-prompt">
                <SafeMarkdownContent content={q.prompt} />
              </div>

              {q.question_type === "numeric" ? (
                <div className="sn-quizset-numeric-row">
                  <input
                    type="text"
                    inputMode="decimal"
                    className="sn-quizset-numeric-input"
                    disabled={submitted}
                    value={userAns}
                    placeholder={`输入数值${q.numeric_unit ? `（${q.numeric_unit}）` : ""}`}
                    aria-label={`第 ${qIdx + 1} 题数值作答`}
                    onChange={(e) =>
                      setAnswers((prev) => new Map(prev).set(q.id, e.target.value))
                    }
                  />
                  {q.numeric_unit && (
                    <span className="sn-quizset-numeric-unit">{q.numeric_unit}</span>
                  )}
                </div>
              ) : (
                <div className="sn-quizset-options" role="radiogroup">
                  {q.options.map((opt) => {
                    const selected = userAns === opt.id
                    const isStd = submitted && opt.id === q.correct_option_id
                    const isWrongPick = submitted && selected && !isStd
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        disabled={submitted}
                        className={`sn-quizset-opt${selected ? " is-selected" : ""}${
                          isStd ? " is-correct" : ""
                        }${isWrongPick ? " is-wrong" : ""}`}
                        onClick={() =>
                          setAnswers((prev) => new Map(prev).set(q.id, opt.id))
                        }
                      >
                        <span className="sn-quizset-opt-id sn-mono">{opt.id}</span>
                        <span className="sn-quizset-opt-text">
                          <SafeMarkdownContent content={opt.text} />
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}

              {submitted && (
                <div className={`sn-quizset-feedback ${isCorrect ? "is-correct" : "is-wrong"}`}>
                  <div className="sn-quizset-verdict">
                    {isCorrect ? "✓ 回答正确" : "✗ 回答有误"}
                    {!isCorrect && (
                      <span className="sn-quizset-std-ans">
                        {" · "}参考答案：
                        {q.question_type === "numeric"
                          ? `${q.numeric_answer ?? ""}${q.numeric_unit ? ` ${q.numeric_unit}` : ""}${
                              q.numeric_tolerance > 0 ? `（±${q.numeric_tolerance}）` : ""
                            }`
                          : q.correct_option_id}
                      </span>
                    )}
                  </div>
                  <div className="sn-quizset-explanation">
                    <SafeMarkdownContent content={q.explanation} />
                  </div>
                  {renderCitations &&
                    q.citation_ids.length > 0 &&
                    renderCitations(q.citation_ids, `qs-${q.id}`)}
                </div>
              )}
            </li>
          )
        })}
      </ol>

      {!submitted ? (
        <div className="sn-quizset-submit-bar">
          <span className="sn-quizset-progress">
            已作答 {answeredCount} / {block.questions.length} 题
          </span>
          <button
            type="button"
            className="sn-btn sn-btn-primary sn-quizset-submit-btn"
            disabled={answeredCount === 0}
            onClick={() => setSubmitted(true)}
          >
            提交并自动判分
          </button>
        </div>
      ) : (
        summary && (
          <div className="sn-quizset-summary" role="status">
            <div className="sn-quizset-score-row">
              <strong>
                本次得分：{summary.correct} / {summary.total}（{summary.rate}%）
              </strong>
              {summary.wrongItems.length === 0 ? (
                <span className="sn-quizset-all-ok">全部答对，当前考点已掌握！</span>
              ) : (
                <span className="sn-quizset-weak-tags">
                  待巩固：
                  {summary.wrongTags.length > 0
                    ? summary.wrongTags.join("、")
                    : `${summary.wrongItems.length} 道错题`}
                </span>
              )}
            </div>
            <div className="sn-quizset-summary-actions">
              {onSaveToNote && summary.wrongItems.length > 0 && (
                <button
                  type="button"
                  className="sn-rich-action-btn"
                  onClick={handleSaveMistakesToNote}
                >
                  保存错题到笔记
                </button>
              )}
              <button
                type="button"
                className="sn-rich-action-btn"
                onClick={handleRetry}
              >
                再做一次
              </button>
            </div>
          </div>
        )
      )}

      {renderCitations &&
        block.citation_ids.length > 0 &&
        renderCitations(block.citation_ids, "qs-block")}
      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
    </section>
  )
}
