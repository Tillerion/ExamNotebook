import { useEffect, useState } from "react"
import { Button } from "../../components/ui/button"
import type { ForgeJob } from "../forge/forgeApi"
import { StudioKindIcon } from "../icons"
import { fetchProvidersOverview, isModelEnabled, isProviderChatModel } from "../settings/providerHubApi"
import { SOURCES_UPDATED_EVENT } from "../sources/sourceCache"
import { listSources } from "../sources/sourcesApi"
import type { SourceItem } from "../sources/types"
import type { StudioNotebookSnapshot } from "./studioModel"

export function CourseCheckView({
  notebook, sourceVersion, jobs, onShowSources, onShowJobs, onShowProviders,
}: {
  notebook: StudioNotebookSnapshot
  sourceVersion?: number
  jobs?: readonly ForgeJob[]
  onShowSources?: (sourceId?: string) => void
  onShowJobs?: () => void
  onShowProviders?: () => void
}) {
  const [sources, setSources] = useState<SourceItem[] | null | undefined>()
  const [model, setModel] = useState("")
  const [checkedAt, setCheckedAt] = useState<Date>()
  const [request, setRequest] = useState(0)
  useEffect(() => {
    const refresh = (event: Event) => {
      const changed = (event as CustomEvent<{ notebookId?: string }>).detail?.notebookId
      if (!changed || changed === notebook.id) setRequest((value) => value + 1)
    }
    window.addEventListener(SOURCES_UPDATED_EVENT, refresh)
    return () => window.removeEventListener(SOURCES_UPDATED_EVENT, refresh)
  }, [notebook.id])
  useEffect(() => {
    const controller = new AbortController()
    const update = <T,>(set: (value: T) => void, value: T) => {
      if (!controller.signal.aborted) set(value)
    }
    setSources(undefined)
    setModel("")
    setCheckedAt(undefined)
    void Promise.allSettled([
      listSources(notebook.id, controller.signal).then((items) => update(setSources, items), () => update(setSources, null)),
      fetchProvidersOverview().then((result) => {
        const active = result.codex_siwc.available || result.providers.some((provider) =>
          provider.enabled && provider.models.some((entry) => isModelEnabled(entry) && isProviderChatModel(provider, entry)))
        const label = active ? "已配置对话模型" : result.codex_siwc.authorized ? "订阅授权暂不可用" : "尚未配置对话模型"
        update(setModel, label)
      }, () => update(setModel, "无法读取模型状态")),
    ]).then(() => update(setCheckedAt, new Date()))
    return () => controller.abort()
  }, [notebook.id, sourceVersion, request])

  const failed = sources?.filter((source) => source.index_status === "failed") ?? []
  const pending = sources?.filter((source) => source.index_status === "not_indexed" || source.index_status === "indexing") ?? []
  const withoutText = sources?.filter((source) => source.index_status === "no_text" || source.index_status === "unsupported") ?? []
  const ready = sources?.filter((source) => source.index_status === "ready").length ?? 0
  const unknown = (sources?.length ?? 0) - failed.length - pending.length - withoutText.length - ready
  const sourceMessage = sources === undefined ? "正在读取来源" : sources === null ? "无法读取来源状态" :
    sources.length === 0 ? "还没有课程来源" :
      failed.length || pending.length || withoutText.length || unknown ? [
        failed.length ? `${failed.length} 项索引失败` : "",
        pending.length ? `${pending.length} 项等待或正在索引` : "",
        withoutText.length ? `${withoutText.length} 项无可引用文本` : "",
        unknown ? `${unknown} 项状态未知` : "",
      ].filter(Boolean).join(" · ") : `${sources.length} 项来源可引用`
  const failures = jobs?.filter((job) => job.state === "failed").length ?? 0
  const cancellations = jobs?.filter((job) => job.state === "cancelled").length ?? 0
  const jobsMessage = jobs === undefined ? "制作进度暂不可查" :
    failures || cancellations ? `${failures} 项制作失败 · ${cancellations} 项已取消` :
      jobs.length ? "当前记录中没有失败或取消" : "暂无制作记录"

  return (
    <article className="sn-studio-view" aria-label="课程检查">
      <header className="sn-studio-view-head">
        <div className="sn-studio-view-title-row">
          <span className="sn-studio-view-icon"><StudioKindIcon kind="workspace-status" size={18} /></span>
          <div>
            <h2 className="sn-studio-view-title">课程检查</h2>
            <p className="sn-studio-view-meta">{notebook.title}{notebook.archived ? " · 已归档，只读" : ""}</p>
          </div>
        </div>
      </header>
      <section className="sn-studio-view-section">
        <ul className="sn-status-list">
          <li className="sn-status-item"><span>来源索引 · {sourceMessage}</span>
            <Button size="sm" variant="outline" onClick={() => onShowSources?.((failed[0] ?? pending[0] ?? withoutText[0])?.id)}>查看来源</Button>
          </li>
          <li className="sn-status-item"><span>Forge · {jobsMessage}</span>
            {!!jobs?.length && <Button size="sm" variant="outline" onClick={onShowJobs}>查看制作进度</Button>}
          </li>
          <li className="sn-status-item">
            <span>对话模型 · <span>{model || "正在读取模型配置"}</span></span>
            <Button size="sm" variant="outline" onClick={onShowProviders}>检查模型设置</Button>
          </li>
        </ul>
        <div className="sn-course-check-footer">
          <span>{checkedAt ? `最近检查 ${checkedAt.toLocaleTimeString()}` : "正在检查"}</span>
          <Button size="sm" variant="ghost" onClick={() => setRequest((value) => value + 1)}>刷新检查</Button>
        </div>
      </section>
    </article>
  )
}
