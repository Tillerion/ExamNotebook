import { memo } from "react"
import PdfCanvasViewer from "../sources/PdfCanvasViewer"
import type { ExamQuestionControls } from "./ExamQuestionSelector"
import {
  getExamPaperPdfUrl, getExamPaperPreviewStreamUrl, type ExamPdfExportMode, type ExamSmartWhitespace,
} from "./forgeApi"

export interface TypstPdfPreviewProps {
  notebookId: string
  assetId: string
  revision: number
  mode: ExamPdfExportMode
  smartWhitespace?: ExamSmartWhitespace
  controls: ExamQuestionControls
}

export const TypstPdfPreview = memo(function TypstPdfPreview({
  notebookId, assetId, revision, mode, smartWhitespace, controls,
}: TypstPdfPreviewProps) {
  const { questions, selected, toggle } = controls
  return (
    <div className="sn-typst-pdf-preview" data-testid="exam-typst-pdf-preview">
      {controls.panel}
      <PdfCanvasViewer
        url={getExamPaperPreviewStreamUrl(notebookId, assetId, { mode, revision, smartWhitespace })}
        downloadUrl={getExamPaperPdfUrl(notebookId, assetId, { mode, smartWhitespace })}
        filename="试卷 PDF"
        initiallyFitWidth
        extraToolbarControls={controls.button}
        renderPageOverlay={questions ? (pageNumber) => questions.filter((q) => q.start?.page === pageNumber).map((q) => (
          <label key={q.id} className="sn-exam-pdf-question-mark" style={{ top: `${q.start!.y / (297 * 72 / 25.4) * 100}%` }}>
            <input type="checkbox" checked={selected.includes(q.id)} aria-label={`卷面第 ${q.number} 题 ${q.section}`} onChange={() => toggle(q.id)} />
          </label>
        )) : undefined}
      />
    </div>
  )
})
