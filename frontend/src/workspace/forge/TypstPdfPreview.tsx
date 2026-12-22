import { memo, useEffect, useState } from "react"
import type { PDFDocumentProxy } from "pdfjs-dist"
import { useTouchWorkspace } from "../ReaderBar"
import { dispatchSourcesUpdated, upsertCachedSource } from "../sources/sourceCache"
import { uploadSource } from "../sources/sourcesApi"
import { ForgeActionDialog } from "./ForgeActionDialog"
import PdfCanvasViewer from "../sources/PdfCanvasViewer"
import type { ExamQuestionControls } from "./ExamQuestionSelector"
import {
  getExamPaperPdfUrl, getExamPaperPreviewStreamUrl, type ExamPdfExportMode, type ExamSmartWhitespace,
} from "./forgeApi"

export interface TypstPdfPreviewProps {
  title: string
  onOpenSource?: (id:string)=>void
  notebookId: string
  assetId: string
  revision: number
  mode: ExamPdfExportMode
  smartWhitespace?: ExamSmartWhitespace
  controls: ExamQuestionControls
}

export const TypstPdfPreview = memo(function TypstPdfPreview({
  title, onOpenSource, notebookId, assetId, revision, mode, smartWhitespace, controls,
}: TypstPdfPreviewProps) {
  const { questions, selected, toggle } = controls
  const touch=useTouchWorkspace()
  const url=getExamPaperPreviewStreamUrl(notebookId, assetId, { mode, revision, smartWhitespace })
  return (
    <div className="sn-typst-pdf-preview" data-testid="exam-typst-pdf-preview">
      {controls.panel}
      <PdfCanvasViewer
        url={url}
        downloadUrl={getExamPaperPdfUrl(notebookId, assetId, { mode, smartWhitespace })}
        filename="试卷 PDF"
        initiallyFitWidth
        extraToolbarControls={doc=><>{controls.button}
          {touch && onOpenSource && <AnnotateCopy key={url} doc={doc} notebookId={notebookId} title={title} open={onOpenSource}/>}
        </>}
        renderPageOverlay={questions ? (pageNumber) => questions.filter((q) => q.start?.page === pageNumber).map((q) => (
          <label key={q.id} className="sn-exam-pdf-question-mark" style={{ top: `${q.start!.y / (297 * 72 / 25.4) * 100}%` }}>
            <input type="checkbox" checked={selected.includes(q.id)} aria-label={`卷面第 ${q.number} 题 ${q.section}`} onChange={() => toggle(q.id)} />
          </label>
        )) : undefined}
      />
    </div>
  )
})

// Annotations belong to a fixed source version. Pin the exact layout, including
// the chosen answer mode, only after confirmation. Never overwrite the asset.
function AnnotateCopy({doc,notebookId,title,open}:{
  doc:PDFDocumentProxy|null; notebookId:string; title:string; open:(id:string)=>void
}){
  const [confirm,setConfirm]=useState(false)
  const [pending,setPending]=useState<AbortController|null>(null)
  const [error,setError]=useState("")
  useEffect(()=>()=>pending?.abort(),[pending])
  async function save(){
    if(pending)return
    const task=new AbortController()
    setPending(task)
    setError("")
    try{
      if(!doc)throw new Error("请先等待 PDF 加载完成")
      const data=new Uint8Array(await doc.getData())
      if(task.signal.aborted)return
      const file=new File([data],title.replace(/[\\/:*?"<>|]/g,"_").slice(0,80)+" · 批注.pdf",{type:"application/pdf"})
      const item=await uploadSource(notebookId,file,task.signal,null,{dedupeReuse:true})
      if(task.signal.aborted)return
      upsertCachedSource(notebookId,item)
      dispatchSourcesUpdated(notebookId)
      setConfirm(false)
      open(item.id)
    }catch(e){
      if(!task.signal.aborted)setError(e instanceof Error?e.message:"保存失败，请重试")
    }finally{setPending(null)}
  }
  return <>
    <button className="sn-reader-btn" disabled={!doc} onClick={()=>setConfirm(true)}>批注</button>
    {confirm && <ForgeActionDialog title="批注当前卷面" onClose={()=>{if(!pending)setConfirm(false)}}>
      <p>将当前 PDF 保存到本课程来源，保留此版答案和留白。以后可从来源继续批注，原试卷不变。</p>
      {error && <p role="alert">{error}</p>}
      <button className="sn-btn" disabled={!!pending} onClick={()=>setConfirm(false)}>取消</button>
      <button className="sn-btn" disabled={!!pending} onClick={()=>void save()}>{pending?"正在保存…":"存入来源并打开"}</button>
    </ForgeActionDialog>}
  </>
}
