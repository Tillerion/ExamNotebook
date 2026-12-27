import { useSwipePager } from "../useSwipePager"
import { useTabWork } from "../tabs/tabProtection"
import { ChatSheet } from "../journal/ChatSheet"
import { storage as scopedStorage } from "../../cloud/client"
import { useContext, useEffect, useRef, useState, type CSSProperties } from "react"
import {
  ArrowRight, BookmarkCheck, BookmarkPlus, CheckCircle2, ChevronLeft, HelpCircle, SlidersHorizontal,
  Square, SquareCheck, Trash2, XCircle,
} from "lucide-react"
import { Button } from "../../components/ui/button"
import { GradingContext } from "../StudyPreferences"
import { SafeMarkdownContent } from "../markdown"
import { QUIZ_QUESTION_TYPE_LABELS } from "../settings/learningPersonalizationApi"
import type { SourceItem } from "../sources/types"
import { forgeDifficultyLabel, type QuizQuestion, type QuizSession } from "./forgeApi"
import { stripExamEmphasisAsterisks, stripInlineCitationNoise } from "./forgeTextFormat"
import type { InteractiveQuizViewProps } from "./InteractiveQuizView"
import { resolveSourceIdFromCitation, SourceChip, StudySourceLink, useForgeShowSources } from "./SourceChip"
import { StudyHint } from "./StudyHint"
import { StudyQuestionTutor } from "./StudyQuestionTutor"
import { choiceOptions, restoreChoiceDraft } from "./choiceOptions"

type Drafts = Record<number, string | boolean | string[]>
type QuizReaderProps = Pick<InteractiveQuizViewProps, "onAskTutor" | "onOpenSource"> & {
  session: QuizSession
  sources: SourceItem[]
  zoom?: CSSProperties
  busy: boolean
  collecting: boolean
  onReference: (index: number, text: string) => void
  onGrade: (index: number, value: unknown, selfCorrect?: boolean, giveUp?: boolean) => void
  onCollect: (sessionId: string, index: number) => void
  onSubmit: (drafts: Drafts) => void
  onDelete: (id: string) => void
}

export function quizAccuracy(session: QuizSession) {
  if (session.status === "completed" && session.total_count > 0) {
    const correct = Math.max(0, Math.min(session.total_count, session.correct_count))
    return { correct, total: session.total_count, percent: Math.round(100 * correct / session.total_count) }
  }
  if (session.mode === "mock") return null
  const grades = session.questions.map((question) => session.answers[String(question.index)]?.is_correct)
    .filter((grade): grade is boolean => typeof grade === "boolean")
  if (!grades.length) return null
  const correct = grades.filter(Boolean).length
  return { correct, total: grades.length, percent: Math.round(100 * correct / grades.length) }
}

function loadProgress(key: string, session: QuizSession) {
  const drafts: Drafts = {}
  let position = 0
  try {
    const stored = JSON.parse(scopedStorage("sessionStorage").getItem(key) ?? "{}")
    if (session.questions[stored.position] && Number.isInteger(stored.position)) position = stored.position
    for (const q of session.questions) {
      if (session.answers[q.index] || session.status === "completed") continue
      const draft = stored.drafts?.[q.index]
      const value = draft != null && !stored.choiceLabels && (q.type === "multiple_choice" || q.type === "single_choice")
        ? restoreChoiceDraft(q.options.map(stripInlineCitationNoise), draft) : draft
      if (q.type === "multiple_choice" ? Array.isArray(value) && value.every(v => typeof v === "string")
        : typeof value === (q.type === "true_false" ? "boolean" : "string")) drafts[q.index] = value
    }
  } catch { /* Browser storage can be disabled. */ }
  return { position, drafts }
}

function hasAnswer(value: unknown) {
  return Array.isArray(value) ? value.length > 0 : typeof value === "boolean" || Boolean(String(value ?? "").trim())
}

function expected(q: QuizQuestion) {
  if (q.type === "true_false") return q.answer ? "正确" : "错误"
  return Array.isArray(q.answer) ? q.answer.join("、") : String(q.answer ?? "")
}

function pad(count: number) {
  return String(count).padStart(2, "0")
}

export function QuizReader({ session, sources, zoom, busy, collecting, onReference, onGrade, onCollect,
  onSubmit, onDelete, onOpenSource, onAskTutor }: QuizReaderProps) {
  const key = `examnotebook.quiz.v1:${session.notebook_id}:${session.id}`
  const [{ position, drafts }, setProgress] = useState(() => loadProgress(key, session))
  const { instant, setInstant } = useContext(GradingContext)
  const [sheet,setSheet]=useState(false)
  const [showSources] = useForgeShowSources()
  const scroll = useRef<HTMLDivElement>(null)
  const { questions, answers, total_count: total } = session
  const mock = session.mode === "mock"
  const pending = mock && session.status !== "completed"
  useTabWork(busy || pending || (session.status !== "completed" &&
    (Object.keys(answers).length > 0 || Object.values(drafts).some(hasAnswer) || position > 0)))
  const answered = questions.filter(q => answers[q.index] || (pending && hasAnswer(drafts[q.index]))).length
  const accuracy = quizAccuracy(session)
  const [byItem,setByItem]=useState(false)
  const [confirmSubmit,setConfirmSubmit]=useState(false)
  const [turnDir, setTurnDir] = useState<"next" | "prev" | null>(null)
  const continuous=mock && !pending && !byItem
  const shown = continuous ? questions : questions.slice(position, position + 1)

  useEffect(() => {
    try {
      const ungraded = Object.fromEntries(Object.entries(drafts).filter(([idx]) => !answers[idx] && !session.pending_short?.[idx]))
      scopedStorage("sessionStorage").setItem(key, JSON.stringify({ position, drafts: ungraded, choiceLabels: true }))
    } catch { /* Keep the live in-memory draft. */ }
  }, [key, drafts, position, answers, session.pending_short])

  function navigate(next: number, explicitDir?: 1 | -1) {
    if(busy)return
    const dir = explicitDir ?? (next > position ? 1 : next < position ? -1 : 0)
    if (dir === 1) setTurnDir("next")
    else if (dir === -1) setTurnDir("prev")
    else setTurnDir(null)
    if(continuous)setByItem(true)
    setSheet(false)
    setProgress(prev => ({ ...prev, position: next }))
    scroll.current?.scrollTo(0, 0)
    scroll.current?.focus({ preventScroll: true })
  }

  useSwipePager({
    containerRef: scroll,
    enabled: !busy && !continuous && !sheet && !confirmSubmit && questions.length > 1,
    canPrev: position > 0,
    canNext: position + 1 < questions.length,
    allowInteractiveSelector: ".sn-study-option",
    getDragTarget: (el) => el.querySelector<HTMLElement>(".sn-study-question"),
    maxDragOffset: 120,
    dragFade: 0.16,
    onTurn: (delta) => {
      const next = position + delta
      if (!busy && !continuous && next >= 0 && next < questions.length) navigate(next, delta)
    },
  })
  const numbers=<nav className="sn-study-nav" aria-label="测验题号">
          {questions.map((q, n) => {
            const result = pending ? undefined : answers[q.index]
            const state = result ? result.is_correct ? "correct" : "wrong" : ""
            return <button key={q.index} type="button" aria-current={position === n ? "step" : undefined}
              data-state={pending && hasAnswer(drafts[q.index]) ? "selected" : state} aria-label={`第 ${n + 1} 题${result ? result.is_correct ? "，回答正确" : "，回答错误" : ""}`}
              onClick={() => navigate(n)}>{n + 1}</button>
          })}
        </nav>
  return (
    <div className="sn-forge-body sn-study-body" ref={scroll} tabIndex={-1}>
      <div className="sn-study-doc" data-testid="quiz-content-zoom-layer" style={zoom}>
        <div className="sn-study-heading">
          <h3>{session.title}</h3>
          {!mock && <button type="button" className="sn-judge-mode" onClick={() => setInstant(!instant)}
            title="切换单选与判断题的判题方式"><SlidersHorizontal size={16}/>{instant ? "点选即判" : "确认后判题"}</button>}
        </div>
        {busy && <p role="status">正在保存…</p>}
        {mock && !pending && <div> {continuous?"连续回看 · 上下滚动":"逐题回看"} <button type="button" onClick={()=>{setByItem(continuous);scroll.current?.scrollTo(0,0)}}>{continuous?"逐题回看":"连续回看"}</button></div>}
        <progress className="sn-study-meter" aria-label="测验作答进度" value={answered} max={total} />
        {shown.map(q => {
          const i = q.index
          const grade = pending ? undefined : answers[i]
          const draft = drafts[i]
          const value = grade ? grade.user_answer : draft
          const multi = q.type === "multiple_choice"
          const truth = q.type === "true_false"
          const fill = q.type === "fill_blank"
          const short = q.type === "short_answer"
          const options = truth ? ["正确", "错误"] : q.options.map(stripInlineCitationNoise)
          const choices = choiceOptions(options)
          const reviewOnly = (multi || q.type === "single_choice") && (!choices.length || (!pending && q.answer == null))
          const submitted = session.pending_short?.[i]
          const canGiveUp = !reviewOnly && !mock && !grade && !(short && submitted)
          const giveUpBtn = canGiveUp ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="sn-study-giveup-btn"
              disabled={busy}
              onClick={() => onGrade(i, null, undefined, true)}
              data-testid={`quiz-give-up-${i}`}
            >
              <HelpCircle size={14} aria-hidden="true" /> 我不会
            </Button>
          ) : null
          const confirm = !reviewOnly && !short && !mock && !grade && (multi || fill || !instant)
          const saved = session.in_mistake_book_indices?.includes(i)
          const collected = grade?.is_correct ? session.collected_indices?.includes(i) : saved
          const change = (answer: Drafts[number]) => {
            if (busy || grade) return
            setProgress(prev => ({ ...prev, drafts: { ...prev.drafts, [i]: answer } }))
            if (!short && !mock && !confirm) onGrade(i, answer)
          }

          return <article key={i} className="sn-study-question" data-turn-dir={!continuous ? (turnDir ?? undefined) : undefined} data-testid={`quiz-question-${i}`}>
            <div className="sn-study-row sn-question-meta">
              <span><strong>{pad(i + 1)}</strong> / {pad(total)}　{QUIZ_QUESTION_TYPE_LABELS[q.type]}</span>
              {grade && (!grade.is_correct || session.mode === "instant") && (collected
                ? <span className="sn-study-saved"><BookmarkCheck size={17}/>{grade.is_correct ? "已收录" : "已入错题本"}</span>
                : <button type="button" disabled={collecting} onClick={() => onCollect(session.id, i)}>
                  <BookmarkPlus size={16}/>{grade.is_correct ? "收录好题" : "加入错题本"}
                </button>)}
            </div>
            <div className="sn-study-text sn-study-stem"><SafeMarkdownContent content={stripInlineCitationNoise(q.stem)} /></div>
            {short ? <section className="sn-essay">
              <label>我的答案
                <textarea className="sn-study-text" value={String(submitted ?? (grade?.give_up ? "未作答（我不会）" : value) ?? "")}
                  disabled={busy} readOnly={!!submitted || !!grade} maxLength={8000}
                  placeholder="写下思路，提交后对照参考答案自评。提交后不能修改。"
                  onChange={event => change(event.target.value)} />
              </label>
              {!grade && (submitted ? <>
                <strong>参考答案</strong>
                <div className="sn-study-text"><SafeMarkdownContent content={expected(q)} /></div>
                {q.explanation && <div className="sn-study-text"><SafeMarkdownContent content={q.explanation}/></div>}
                <div className="sn-study-row" role="group" aria-label="简答自评">
                  <span>等待自评 · 尚未计分</span>
                  <Button type="button" variant="outline" disabled={busy} onClick={() => onGrade(i, submitted, false)}>未答对</Button>
                  <Button type="button" disabled={busy} onClick={() => onGrade(i, submitted, true)}>我答对了</Button>
                </div>
              </> : <Button type="button" disabled={!hasAnswer(draft) || busy}
                onClick={() => onReference(i, String(draft))}>提交并查看参考答案</Button>)}
            </section> : fill ? <input type="text" className="sn-forge-input sn-study-fill" disabled={!!grade || busy}
              placeholder="输入填空答案…" value={String(value ?? "")} onChange={event => change(event.target.value)} />
              : reviewOnly ? <div className="sn-study-text">
                <p>标号或答案有歧义，仅供复习。</p>
                {options.map((opt, idx) => <SafeMarkdownContent key={idx} content={opt} />)}
              </div> : <div className="sn-study-options">
                {choices.map(({ letter, text }, idx) => {
                  const choice = truth ? idx === 0 : letter
                  const list = Array.isArray(value) ? value : []
                  const picked = multi ? list.includes(letter) : value === choice
                  const right = !!grade && (multi ? Array.isArray(q.answer) && q.answer.includes(letter)
                    : truth ? q.answer === choice : String(q.answer).toUpperCase() === choice)
                  const state = grade ? right ? "correct" : picked ? "wrong" : "" : picked ? "selected" : ""
                  const optionLocked = Boolean(grade || busy)
                  return <button key={idx} type="button" className="sn-study-option" data-state={state}
                    aria-disabled={optionLocked || undefined} aria-pressed={picked}
                    aria-label={grade ? undefined : truth ? text : letter + ". " + text}
                    onClick={() => { if (!optionLocked) change(multi ? picked ? list.filter(x => x !== letter) : [...list, letter] : choice) }}>
                    {!truth && <b>{letter}</b>}
                    <div className="sn-study-text"><SafeMarkdownContent content={text} /></div>
                    {grade && (right || picked) ? <span className="sn-study-verdict">
                      {right ? <><CheckCircle2 size={18}/>{multi && !picked ? "漏选" : "正确"}</>
                        : <><XCircle size={18}/>错选</>}
                    </span> : !grade && multi && (picked ? <SquareCheck size={18}/> : <Square size={18}/>)}
                  </button>
                })}
              </div>}
            {!grade && !short && q.hint && (!pending || draft === undefined) ? (
              <StudyHint hint={q.hint} extraAction={giveUpBtn} />
            ) : giveUpBtn ? (
              <div className="sn-study-hint">
                <div className="sn-study-hint-bar">{giveUpBtn}</div>
              </div>
            ) : null}
            {grade && <section className="sn-study-answer" data-testid={`quiz-explanation-${i}`}>
              <div className="sn-study-row" role="status">
                <strong data-state={grade.is_correct ? "correct" : "wrong"}>
                  {short && !grade.give_up && "自评 · "}
                  {grade.is_correct ? (
                    <><CheckCircle2 size={17}/>回答正确</>
                  ) : grade.give_up ? (
                    <><XCircle size={17}/>未作答（我不会）</>
                  ) : (
                    <><XCircle size={17}/>回答错误</>
                  )}
                </strong>
                <div className="sn-expected">{short ? "参考答案" : "正确答案"} <div className="sn-study-text"><SafeMarkdownContent content={expected(q)} /></div></div>
              </div>
              {q.explanation && <div className="sn-study-text sn-study-why">
                <SafeMarkdownContent content={stripExamEmphasisAsterisks(stripInlineCitationNoise(q.explanation))} />
              </div>}
              <StudySourceLink citation={q.source_citation} sources={sources} onOpenSource={onOpenSource} />
              {showSources && q.source_citation && <SourceChip label={q.source_citation}
                sourceId={resolveSourceIdFromCitation(q.source_citation, sources)} onOpenSource={onOpenSource} />}
            </section>}
            <div className="sn-study-row sn-study-actions">
              {!continuous && position > 0 && <button type="button" onClick={() => navigate(position - 1)}>
                <ChevronLeft size={16}/>上一题</button>}
              {onAskTutor && !pending && <StudyQuestionTutor selection={{ kind: "quiz", item_id: session.id, question_index: i }}
                stem={stripInlineCitationNoise(q.stem)} options={options}
                answer={grade ? expected(q) : undefined} explanation={grade ? q.explanation : undefined}
                testId={`quiz-ask-ai-${i}`} onAsk={onAskTutor} />}
              {confirm ? <Button type="button" disabled={!hasAnswer(draft) || busy} onClick={() => onGrade(i, draft)}>
                {multi ? "确认多选答案" : fill ? "提交判定" : "确认答案"}</Button>
                : !continuous && position + 1 < total && <Button type="button" disabled={busy} onClick={() => navigate(position + 1)}>
                  <ArrowRight size={16}/>下一题</Button>}
            </div>
          </article>
        })}
        {total > 1 && <>
          <button type="button" className="fusion-answers" onClick={()=>setSheet(true)}>答题卡 · {answered}/{total}</button>
          {sheet ? <ChatSheet dismiss={()=>setSheet(false)} className="fusion-create" aria-label="答题卡">
            <h3>答题卡</h3>{numbers}
            <button type="button" onClick={()=>setSheet(false)}>关闭</button>
          </ChatSheet> : <div className="fusion-inline-numbers">{numbers}</div>}
        </>}
        {pending && confirmSubmit && <ChatSheet className="fusion-create" aria-label="确认交卷" dismiss={()=>setConfirmSubmit(false)}>
          <p>还有 {total-answered} 题未作答，交卷后不能修改。</p>
          <button type="button" onClick={()=>setConfirmSubmit(false)}>继续检查</button>
          <button type="button" disabled={busy} onClick={()=>{setConfirmSubmit(false);onSubmit(drafts)}}>确认交卷</button>
        </ChatSheet>}
        {pending && <p className="sn-exam-caption">交卷前可改选，交卷后统一判分。还有 {total - answered} 题未作答。</p>}
        {pending && <Button type="button" disabled={busy} onClick={e => e.currentTarget.closest("[data-fusion=desktop]") ? onSubmit(drafts) : setConfirmSubmit(true)} data-testid="quiz-mock-submit-btn">
          {busy ? "正在统一判分…" : "提交模拟小测并查看解析"}</Button>}
        <footer className="sn-study-row sn-study-stats">
          <span>进度 {answered} / {total} · {forgeDifficultyLabel(session.difficulty)}</span>
          {accuracy && <span>{session.status === "completed" ? "正确率" : "当前正确率"} {accuracy.percent}%（{accuracy.correct}/{accuracy.total}）</span>}
          <button type="button" title="删除本次测验" disabled={busy} onClick={() => onDelete(session.id)}><Trash2 size={15}/></button>
        </footer>
      </div>
    </div>
  )
}
