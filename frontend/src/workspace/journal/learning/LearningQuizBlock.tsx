import { useId, useState } from "react"
import type { QuizLearningBlock, QuizOptionId } from "./types"

export interface LearningQuizBlockProps {
  block: QuizLearningBlock
  citationsSlot?: React.ReactNode
}

export function LearningQuizBlock({
  block,
  citationsSlot,
}: LearningQuizBlockProps) {
  const groupName = useId()
  const [selectedId, setSelectedId] = useState<QuizOptionId | null>(null)
  const [submitted, setSubmitted] = useState(false)

  const isCorrect = submitted && selectedId === block.correct_option_id
  const isSourced = block.citation_ids.length > 0

  function handleSubmit() {
    if (!selectedId || submitted) return
    setSubmitted(true)
  }

  function handleReset() {
    setSelectedId(null)
    setSubmitted(false)
  }

  return (
    <section
      className="sn-learning-block sn-learning-quiz"
      data-learning-kind="quiz"
      data-sourced={isSourced ? "true" : "false"}
      aria-label={`随堂小测：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag ${
              isSourced ? "is-course" : "is-neutral"
            }`}
          >
            {isSourced ? "课程小测" : "随堂自测"}
          </span>
        </div>
      </div>

      <p className="sn-learning-quiz-prompt">{block.prompt}</p>

      <fieldset className="sn-learning-quiz-fieldset">
        <legend className="sn-sr-only">{block.title} 选项</legend>
        {block.options.map((opt) => {
          const checked = selectedId === opt.id
          const showCorrect = submitted && opt.id === block.correct_option_id
          const showWrong =
            submitted && checked && opt.id !== block.correct_option_id
          return (
            <label
              key={opt.id}
              className={`sn-learning-quiz-option${checked ? " is-selected" : ""}${
                showCorrect ? " is-correct" : ""
              }${showWrong ? " is-wrong" : ""}`}
            >
              <input
                type="radio"
                name={groupName}
                value={opt.id}
                checked={checked}
                disabled={submitted}
                onChange={() => setSelectedId(opt.id)}
              />
              <span className="sn-learning-quiz-opt-id sn-mono">{opt.id}.</span>
              <span className="sn-learning-quiz-opt-text">{opt.text}</span>
              {showCorrect && (
                <span className="sn-learning-quiz-mark is-correct" aria-hidden="true">
                  ✓
                </span>
              )}
              {showWrong && (
                <span className="sn-learning-quiz-mark is-wrong" aria-hidden="true">
                  ×
                </span>
              )}
            </label>
          )
        })}
      </fieldset>

      <div className="sn-learning-quiz-actions">
        {!submitted ? (
          <button
            type="button"
            className="sn-journal-btn sn-journal-btn-primary"
            disabled={!selectedId}
            onClick={handleSubmit}
          >
            提交作答
          </button>
        ) : (
          <button
            type="button"
            className="sn-journal-btn"
            onClick={handleReset}
          >
            重做
          </button>
        )}
      </div>

      {submitted && (
        <div
          className={`sn-learning-quiz-feedback ${
            isCorrect ? "is-correct" : "is-wrong"
          }`}
          role="status"
          data-quiz-result={isCorrect ? "correct" : "incorrect"}
        >
          <div className="sn-learning-quiz-verdict">
            {isCorrect
              ? "回答正确"
              : `回答有误，正确答案：${block.correct_option_id}`}
          </div>
          <p className="sn-learning-quiz-explanation">{block.explanation}</p>
        </div>
      )}

      {citationsSlot}
    </section>
  )
}
