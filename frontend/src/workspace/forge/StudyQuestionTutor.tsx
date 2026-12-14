import { useState } from "react"
import { MessageSquare } from "lucide-react"
import { Button } from "../../components/ui/button"
import { SafeMarkdownContent } from "../markdown"
import { ForgeActionDialog } from "./ForgeActionDialog"
import type { ForgeTutorAttachment, StudyQuestionSelection } from "./forgeApi"

export function StudyQuestionTutor({
  selection, stem, options, answer, explanation, testId, onAsk,
}: {
  selection: Omit<StudyQuestionSelection, "include_answers" | "screenshots">
  stem: string
  options: readonly string[]
  answer?: string
  explanation?: string
  testId: string
  onAsk: (prompt: string, selection?: ForgeTutorAttachment) => void
}) {
  const [open, setOpen] = useState(false)
  const [includeAnswers, setIncludeAnswers] = useState(false)
  const [screenshots, setScreenshots] = useState(false)
  const canInclude = Boolean(answer || explanation)
  const original = [stem, ...options].join("\n\n")
  const preview = [original, ...(canInclude && includeAnswers ? [
    answer && `**参考答案**\n\n${answer}`,
    explanation && `**解析**\n\n${explanation}`,
  ].filter(Boolean) : [])].join("\n\n")

  return <>
    <Button type="button" size="sm" variant="secondary" data-testid={testId} onClick={() => {
      setOpen(true)
      setIncludeAnswers(false)
      setScreenshots(false)
    }}><MessageSquare size={13} /> 问 AI</Button>
    {open && <ForgeActionDialog title="带题问 AI" onClose={() => setOpen(false)}>
      <div className="sn-study-attachment-preview"><SafeMarkdownContent content={preview} /></div>
      <label className="sn-forge-action-choice">
        <input type="checkbox" checked={canInclude && includeAnswers} disabled={!canInclude}
          onChange={(event) => setIncludeAnswers(event.target.checked)} /> 附答案和解析
      </label>
      <label className="sn-forge-action-choice">
        <input type="checkbox" checked={screenshots} onChange={(event) => setScreenshots(event.target.checked)} />
        附题目截图
      </label>
      <div className="sn-forge-action-buttons">
        <Button type="button" variant="outline" onClick={() => setOpen(false)}>取消</Button>
        <Button type="button" onClick={() => {
          setOpen(false)
          onAsk("请讲解这道题的解题思路和易错点。", {
            ...selection, include_answers: canInclude && includeAnswers, screenshots, previewMarkdown: preview,
          })
        }}>带入对话</Button>
      </div>
    </ForgeActionDialog>}
  </>
}
