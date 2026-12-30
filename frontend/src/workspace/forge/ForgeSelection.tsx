import { useEffect, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react"
import { account, subscribe } from "../../cloud/client"
import { Button } from "../../components/ui/button"
import { SelectDropdown, SettingSwitch } from "../components"
import { usePaneActive } from "./paneActive"
import { EvidenceCoverageNotice } from "./EvidenceCoverageNotice"
import type { ForgeModelPickerMeta } from "./ForgeModelPicker"
import {
  previewQuizOutline, confirmQuizOutline, type QuizOutlinePreview,
  type ForgeSelectionPayload, type SelectionTool, type ForgeModelSelection, type QuizBudgetTier,
} from "./forgeApi"

export function reportRequestId() {
  return typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? "rep_" + crypto.randomUUID()
    : "rep_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 10)
}

type SelectionProps<T> = {
  kind: SelectionTool
  notebookId: string
  modelMeta: ForgeModelPickerMeta
  modelSelection: ForgeModelSelection
  modelsReady: boolean
  creatingMode: boolean
  selectedReadySources: { id: string; version?: number }[]
  selectedSourceIds: string[]
  extraPrompt: string
  rankingHint?: string
  busy: boolean
  setError: (value: string | null) => void
  setNotice: (value: string | null) => void
  budgetTier: QuizBudgetTier
  setBudgetTier: (tier: QuizBudgetTier) => void
  allowFreeGen: boolean
  followSource?: boolean
  payload: T
  disabled?: boolean
  qualityMode?: string
  needsBlueprint?: boolean
  loadingBlueprint?: boolean
}

// Each mounted creation pane owns its draft. A parked pane loses its grant,
// even if the user immediately comes back without changing any fields.
export function useForgeSelection<T extends ForgeSelectionPayload>({
  kind, notebookId, modelMeta, modelSelection, modelsReady, creatingMode,
  selectedReadySources, selectedSourceIds, extraPrompt, rankingHint, busy, setError, setNotice,
  budgetTier, setBudgetTier, allowFreeGen, followSource = false, payload,
  disabled = false, qualityMode = "fast", needsBlueprint = false, loadingBlueprint = false,
}: SelectionProps<T>) {
  const [million, setMillion] = useState(false)
  const action = { presentation: "课件生成", audio_overview: "文稿生成", interactive_html: "网页生成", exam_paper: "出卷", quiz: "出题", report: "报告生成", mindmap: "导图生成", flashcards: "制卡" }[kind]
  const paneActive = usePaneActive()
  const reviewed = useRef<(T & ForgeSelectionPayload) | null>(null)
  const identity = useSyncExternalStore(subscribe, account, account)
  const outlineHelpId = useId()
  const skippedHelpId = useId()
  const [selectorKey, setSelectorKey] = useState("")
  const [selectorQuery, setSelectorQuery] = useState("")
  const [outline, setOutline] = useState<QuizOutlinePreview | null>(null)
  const skippedCount = outline?.skipped_source_count ?? 0
  const [reviewing, setReviewing] = useState(false)
  const [consent, setConsent] = useState(false)
  const outlineEpoch = useRef(0)
  const selectors = modelMeta.outlineOptions ?? []
  const optionKey = (m: typeof selectors[number]) => JSON.stringify([m.key, m.recipient_revision])
  const selector = selectors.find(m => optionKey(m) === selectorKey)
  const separate = !disabled && !!selectorKey
  const outlineReady = !disabled && paneActive && modelsReady && !!selector && !!selectorQuery.trim() && !!extraPrompt.trim() &&
    selectedReadySources.length > 0 && selectedReadySources.length === selectedSourceIds.length && !needsBlueprint
  const routingPayload = (): T & ForgeSelectionPayload => ({
    ...payload, grounding_strategy: "llm_outline",
    outline_selector: selector && { provider_id: selector.provider_id!, recipient_revision: selector.recipient_revision!,
      model: selector.model_id, query: selectorQuery.trim() },
  })
  const outlineKey = JSON.stringify([kind, disabled, paneActive, notebookId, identity?.account_id, identity?.workspace_id, identity?.account_generation,
    creatingMode, selectorKey, selectorQuery, extraPrompt, outlineReady, routingPayload(),
    selectedReadySources.map(s => [s.id, s.version])])
  useLayoutEffect(() => {
    reviewed.current = null
    setOutline(null)
    setConsent(false)
    setReviewing(false)
    return () => { outlineEpoch.current++ }
  }, [outlineKey])
  useLayoutEffect(() => {
    if (!selector) {
      setSelectorKey("")
      setSelectorQuery("")
    }
  }, [selector])
  useEffect(() => {
    if (!outline?.request_body) return
    const timer = window.setTimeout(() => {
      outlineEpoch.current++
      reviewed.current = null
      setOutline(null)
      setConsent(false)
      setNotice("选材预览已过期，请重新查看。")
    }, outline.expires_in * 1000)
    return () => window.clearTimeout(timer)
  }, [outline])
  const reviewOutline = async () => {
    if (!outlineReady || reviewing) return
    const epoch = ++outlineEpoch.current
    setOutline(null)
    setConsent(false)
    setReviewing(true)
    setError(null)
    setNotice(null)
    try {
      const request = routingPayload()
      if (kind === "report") Object.assign(request, { client_request_id: reportRequestId() })
      const result = await previewQuizOutline(notebookId, request, kind)
      if (epoch === outlineEpoch.current) {
        reviewed.current = request
        setOutline(result)
      }
    } catch (err) {
      if (epoch === outlineEpoch.current) setError(err instanceof Error ? err.message : "选材预览失败")
    } finally {
      if (epoch === outlineEpoch.current) setReviewing(false)
    }
  }
  const canSubmit = !separate || !!(outlineReady && outline?.request_body && consent)

  const authorize = async () => {
    const request = reviewed.current
    if (!request || !outline?.request_body || !consent || !outlineReady) return
    reviewed.current = null
    const epoch = outlineEpoch.current
    setConsent(false)
    setOutline(null)
    const grant = await confirmQuizOutline(notebookId, outline, kind)
    if (!grant.confirmation) throw new Error("选材确认失败，请重新预览。")
    if (epoch !== outlineEpoch.current) return
    return { ...request, outline_confirmation: grant.confirmation }
  }

  const budget = (
    <>
      <div className="sn-quiz-budget">
        <span>资料预算{million && " · tokens"}</span>
        <div className="sn-forge-seg" role="group" aria-label="资料预算">
          {(["standard", "extended"] as const).map(tier => (
            <button key={tier} type="button" aria-pressed={budgetTier === tier}
              className={budgetTier === tier ? "is-active" : ""}
              disabled={busy || loadingBlueprint}
              onClick={() => { if (budgetTier !== tier) setBudgetTier(tier) }}>
              {tier === "standard" ? (million ? "标准 · 20 万" : "标准") : (million ? "扩展 · 40 万" : "扩展")}
            </button>
          ))}
        </div>
        {!selectedReadySources.length && <small>选择已索引资料后核对实际上限</small>}
      </div>
      {selectedReadySources.length === selectedSourceIds.length && <EvidenceCoverageNotice
        key={selectedReadySources.map(({ id, version }) => `${id}:${version}`).join(",")}
        notebookId={notebookId}
        toolKind={kind}
        onVerifiedWindow={setMillion}
        budgetTier={budgetTier}
        sourceIds={selectedSourceIds}
        allowFreeGeneration={allowFreeGen}
        followSource={followSource}
        queryHint={extraPrompt}
        rankingHint={rankingHint}
        modelSelection={modelSelection}
      />}
    </>
  )
  const controls = (
    <section className="sn-quiz-selector" data-testid={kind + "-outline-routing"}>
      <strong>选材模型</strong>
      <SelectDropdown<string> ariaLabel="选材模型" width="full" size="compact"
        value={selectorKey} disabled={busy || loadingBlueprint}
        options={[{ value: "", label: "本地匹配（默认）" }, ...selectors.map(m => ({
          value: optionKey(m), label: m.provider_name + " · " + m.display_name,
        }))]} onChange={setSelectorKey} />
      {!selector ? (
        <small>{!selectors.length && "暂无已授权的直连选材模型。"}本地匹配无需额外调用，资料预算按{action}模型计算。</small>
      ) : (<>
        <label className="sn-forge-field">
          <span>本次选材要求</span>
          <textarea className="sn-forge-textarea" rows={2} maxLength={800} disabled={busy}
            value={selectorQuery} onChange={event => setSelectorQuery(event.target.value)}
            placeholder="单独填写章节或考点，请勿填写个人信息" />
        </label>
        <small id={outlineHelpId}>
          只向选材方发送这里填写的要求、临时编号、目录结构和短标题。最多调用一次，额外计费，4 秒超时仍可能计费。超时或格式无效时回到本地匹配。
        </small>
        {!extraPrompt.trim() && <small>请在「自定义高级选项」中指定{action}范围。</small>}
        {!selectedReadySources.length && <small>请先勾选已索引的资料。</small>}
        {needsBlueprint && <small>请先规划蓝图，再确认选材。</small>}
        <Button type="button" size="sm" variant="outline" disabled={!outlineReady || busy || reviewing || loadingBlueprint}
          onClick={() => void reviewOutline()}>{reviewing ? "正在准备…" : "查看选材请求"}</Button>
        {skippedCount > 0 && (
          <small role="status" id={skippedHelpId}>
            选材时跳过 {skippedCount} 份无目录资料，正文和短摘不会发给选材模型。
            {outline?.request_body && <>若目标或必读内容在其中，将自动改用本地匹配，命中的原文会发给{action}模型。</>}
          </small>
        )}
        {outline && (outline.request_body === null ? (
          <small role="status">{outline.reason === "scan_local_only" ? "所选资料均为无目录资料。" : "本次无需或无法发送目录。"}请切换至本地匹配。</small>
        ) : (<>
          <div className="sn-quiz-recipients" aria-live="polite">
            <div><b>{action}</b>　{outline.recipients.generation} 接收{action}要求、选取的原文及启用的学习上下文。{kind === "exam_paper" && "包括参考卷结构与配对解析。"}</div>
            <div><b>选材</b>　{outline.recipients.selection} 只接收下方请求。</div>
            {qualityMode !== "fast" && <div><b>审题</b>　{outline.recipients.generation} 接收题目、答案和相关依据。</div>}
            {outline.recipients.critic && <div><b>盲解</b>　{outline.recipients.critic} {kind === "exam_paper" ? "仅接收去除答案与解析的试题。" : "接收去答案的题目和相关依据。"}</div>}
          </div>
          <details>
            <summary>选材请求正文 · 约 {outline.estimated_tokens} tokens{outline.incomplete && " · 目录不完整"}</summary>
            <pre tabIndex={0}>{outline.request_body}</pre>
          </details>
          <label className="sn-forge-switch-row">
            <span>仅本次同意发送给以上接收方</span>
            <SettingSwitch aria-label="仅本次同意发送给以上接收方" aria-describedby={skippedCount ? outlineHelpId + " " + skippedHelpId : outlineHelpId}
              checked={consent} disabled={busy} onChange={event => setConsent(event.target.checked)} />
          </label>
        </>))}
      </>)}
    </section>
  )
  // A draft can check recipient conflicts locally before any model call.
  // It cannot consume the later, edited request's consent.
  const draftSelector = separate && selectorQuery.trim() ? routingPayload().outline_selector : undefined
  return { budget, controls, separate, canSubmit, authorize, draftSelector }
}
