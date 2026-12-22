import { useEffect, useState, type ReactNode } from "react"
import { ListChecks } from "lucide-react"
import { Button } from "../../components/ui"
import {
  importExamMistakes, listExamPdfQuestions, type ExamPdfExportMode, type ExamPdfQuestion,
  type ExamQuestionSelection, type ExamSmartWhitespace,
} from "./forgeApi"

export interface ExamQuestionControls {
  button: ReactNode
  panel: ReactNode
  questions: ExamPdfQuestion[] | null
  selected: string[]
  toggle: (id: string) => void
}

export function ExamQuestionSelector({
  notebookId, assetId, revision, mode, smartWhitespace, view, onAskTutor, onForgeDataChanged, children,
}: {
  notebookId: string
  assetId: string
  revision: number
  mode: ExamPdfExportMode
  smartWhitespace?: ExamSmartWhitespace
  view: "sheet" | "pdf"
  onAskTutor?: (prompt: string, selection?: ExamQuestionSelection) => void
  onForgeDataChanged?: () => void
  children: (controls: ExamQuestionControls) => ReactNode
}) {
  const [selecting, setSelecting] = useState(false)
  const [questions, setQuestions] = useState<ExamPdfQuestion[] | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [answers, setAnswers] = useState(false)
  const [screenshots, setScreenshots] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState("")
  const [error, setError] = useState("")
  useEffect(() => {
    if (!selecting) return
    const controller = new AbortController()
    setQuestions(null)
    setError("")
    void listExamPdfQuestions(notebookId, assetId, revision, mode, smartWhitespace, controller.signal, view === "sheet")
      .then((items) => { if (!controller.signal.aborted) setQuestions(items) })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "无法读取试题")
      })
    return () => controller.abort()
  }, [notebookId, assetId, revision, mode, smartWhitespace, selecting, view])

  function toggle(id: string) {
    setStatus("")
    setSelected((current) => current.includes(id) ? current.filter((item) => item !== id) : current.length < 20 ? [...current, id] : current)
  }

  const selection: ExamQuestionSelection = {
    asset_id: assetId, revision, question_ids: selected, mode, smart_whitespace: smartWhitespace,
    include_answers: answers, screenshots,
  }
  async function addToMistakes() {
    setBusy(true)
    setError("")
    try {
      const result = await importExamMistakes(notebookId, selection)
      setStatus(`已加入 ${result.added} 题${result.existing ? `，已有 ${result.existing} 题` : ""}。所选题中 ${result.retryable} 题可重做。`)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法加入错题本")
    } finally {
      setBusy(false)
    }
  }

  const button = (<Button size="sm" variant={selecting ? "default" : "outline"}
          className="sn-exam-pdf-select-button" data-testid={view === "pdf" ? "exam-pdf-select-questions" : "exam-sheet-select-questions"}
          aria-label={selecting ? `选择题目 · ${selected.length}` : "选择题目"} title="选择题目" aria-pressed={selecting} onClick={() => setSelecting(!selecting)}>
          <ListChecks size={17} /><span>选择题目{selecting && ` · ${selected.length}`}</span>
        </Button>)
  const panel = selecting ? (
    <section className="sn-exam-question-selection" aria-label={view === "pdf" ? "PDF 选题" : "卷面选题"}>
          <div className="sn-exam-question-actions">
            <strong>已选 {selected.length} 题</strong>
            <Button size="sm" variant="outline" disabled={!questions || !selected.length || busy} onClick={() => void addToMistakes()}>加入错题本</Button>
            {onAskTutor && <Button size="sm" variant="default" disabled={!questions || !selected.length || busy} onClick={() => {
              onAskTutor("请逐题讲解我选中的试题，指出关键步骤和易错点。", selection)
            }}>带题问 AI</Button>}
          </div>
          {onAskTutor && <div className="sn-exam-question-actions">
            <label><input type="checkbox" checked={answers} onChange={(e) => setAnswers(e.target.checked)} /> 同时带上参考答案及解析</label>
            <label><input type="checkbox" checked={screenshots} onChange={(e) => setScreenshots(e.target.checked)} /> 附题目截图</label>
          </div>}
          <details>
            <summary>按题号勾选</summary>
            <div className="sn-exam-question-list">
              {questions?.map((q) => <label key={q.id} title={[q.section, q.preview].filter(Boolean).join(" · ")}>
                <input type="checkbox" checked={selected.includes(q.id)} aria-label={`勾选第 ${q.number} 题 ${q.section}`} onChange={() => toggle(q.id)} />
                <span>第 {q.number} 题{q.start && ` · ${q.start.page} 页`} · {q.retryable ? "可重做" : q.has_answer ? "仅复习" : "待核对答案"}</span>
              </label>)}
            </div>
          </details>
          {selected.length === 20 && <span role="status">一次最多选 20 题。</span>}
          {!questions && !error && <span role="status">正在定位试题…</span>}
          {questions?.length === 0 && <span role="status">这份试卷没有可识别的编号题目。</span>}
          {status && <span role="status">{status}</span>}
          {error && <span role="alert">{error}</span>}
        </section>
  ) : null
  return children({ button, panel, questions: selecting ? questions : null, selected, toggle })
}
