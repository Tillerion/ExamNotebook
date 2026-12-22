import { createContext, useContext, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { BookOpen, ClipboardList, FileText, GalleryHorizontal, Globe, Headphones, Layers, Network, Projector } from "lucide-react"

export const PlanHost = createContext<HTMLElement | null>(null)
const tools = {
  exam: [ClipboardList, "模拟试卷"],
  book: [BookOpen, "精讲教材"],
  quiz: [GalleryHorizontal, "随堂测验"],
  cards: [Layers, "记忆卡"],
  report: [FileText, "精选报告"],
  map: [Network, "思维导图"],
  slides: [Projector, "教学 PPT"],
  audio: [Headphones, "音频概览"],
  html: [Globe, "交互网页"],
} as const

export function CreationPlan({ kind, title, summary, children, warning, parameters }: {
  kind: keyof typeof tools; title: string; summary: string; children: ReactNode; warning?: string; parameters?: Record<string,string>
}) {
  const host = useContext(PlanHost)
  const [Icon, name] = tools[kind]
  const preview = <aside className="sn-plan" data-kind={kind} aria-label={name + "结构预览"}>
    <header><strong>{name}预览</strong><small>结构示意</small></header>
    <div className="sn-plan-paper">
      <h4>{title || name}</h4>
      {children}
    </div>
    {parameters ? <dl>{Object.entries(parameters).map(([key,value]) =>
      <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl> : <p>{summary}</p>}
    {warning && <p className="sn-plan-warning">{warning}</p>}
  </aside>
  return <>
    <header className="sn-creation-heading">
      <span className={"sn-forge-header-icon sn-forge-tone-" + (kind === "cards" ? "flashcards" : kind === "map" ? "mindmap" : kind)}><Icon size={23}/></span><div><h2>{name}</h2></div>
    </header>
    {host ? createPortal(preview, host) : <details className="sn-plan-inline"><summary>结构预览 · {summary}</summary>{preview}</details>}
  </>
}

export function PlanSummary({ count, children, available, free }: {
  count?: number; children: ReactNode; available: boolean; free?: boolean
}) {
  return <span className="sn-plan-summary" data-needs-source={count===0 && !free || undefined}>
    {count !== undefined && (count ? count + " 份资料 · " : free ? "自由生成 · " : "未选资料 · ")}
    {children}
    {!available && <strong>请检查模型配置</strong>}
  </span>
}
