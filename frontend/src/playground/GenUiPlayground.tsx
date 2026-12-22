import { apiFetch as fetch, storage as scopedStorage } from "../cloud/client"
import { Moon, Play, RotateCcw, Square, Sun } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { AnswerCitations } from "../workspace/journal/AnswerCitations"
import type { CitationSnapshot } from "../workspace/journal/types"
import { parseV4StreamIncremental } from "../workspace/journal/v4/streamSegmenter"
import { V4MessageView } from "../workspace/journal/v4/V4MessageView"
import { PLAYGROUND_SCENARIOS, type PlaygroundScenario } from "./fixtures"
import "../styles/theme-v2.css"
import "../workspace/journal/journal.css"
import "./playground.css"

const STORAGE_STATE_KEY = "examnotebook.playground.v4.ui_state"

interface LiveProviderInfo {
  id: string
  preset_id: string
  name: string
  enabled: boolean
  models: Array<{ id: string; display_name: string; enabled: boolean }>
}

function loadSavedUiState(scenarioId: string): Record<string, unknown> {
  try {
    const raw = scopedStorage("localStorage").getItem(`${STORAGE_STATE_KEY}.${scenarioId}`)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {}
  } catch {
    return {}
  }
}

function getInitialScenarioId(): string {
  if (typeof window !== "undefined") {
    const param = new URLSearchParams(window.location.search).get("scenario")
    if (param && PLAYGROUND_SCENARIOS.some((s) => s.id === param)) return param
  }
  return PLAYGROUND_SCENARIOS[0].id
}

export default function GenUiPlayground() {
  const [scenarioId, setScenarioId] = useState<string>(() => getInitialScenarioId())
  const scenario: PlaygroundScenario = useMemo(
    () => PLAYGROUND_SCENARIOS.find((s) => s.id === scenarioId) ?? PLAYGROUND_SCENARIOS[0],
    [scenarioId],
  )

  const [mode, setMode] = useState<"sim" | "live">("sim")
  const [theme, setTheme] = useState<"light" | "dark">("light")
  const [inspectorTab, setInspectorTab] = useState<"parts" | "state" | "raw" | "metrics">("parts")

  const [displayedText, setDisplayedText] = useState<string>(scenario.rawStream)
  const [streaming, setStreaming] = useState<boolean>(false)
  const [statusLabel, setStatusLabel] = useState<string>("就绪（全量渲染）")
  const [faultNote, setFaultNote] = useState<string | null>(null)
  const [followUpEcho, setFollowUpEcho] = useState<string | null>(null)
  const [uiStateSnapshot, setUiStateSnapshot] = useState<Record<string, unknown>>(() =>
    loadSavedUiState(scenario.id),
  )

  // High-frequency streaming simulation refs
  const streamCursorRef = useRef<number>(0)
  const streamTargetRef = useRef<string>(scenario.rawStream)
  const streamTimerRef = useRef<number | null>(null)
  const chunkCountRef = useRef<number>(0)
  const streamStartMsRef = useRef<number>(0)
  const [metrics, setMetrics] = useState<{
    chunks: number
    firstByteMs: number | null
    firstTextMs: number | null
    elapsedMs: number | null
  }>({ chunks: 0, firstByteMs: null, firstTextMs: null, elapsedMs: null })

  // Smart scroll lock
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const [pinnedBottom, setPinnedBottom] = useState<boolean>(true)
  const [showFillerHistory, setShowFillerHistory] = useState<boolean>(false)

  // Live model state
  const [providers, setProviders] = useState<LiveProviderInfo[]>([])
  const [selectedProviderId, setSelectedProviderId] = useState<string>("")
  const [selectedModel, setSelectedModel] = useState<string>("")
  const [livePrompt, setLivePrompt] = useState<string>(scenario.defaultPrompt)
  const liveAbortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme)
  }, [theme])

  useEffect(() => {
    if (mode !== "live") return
    let cancelled = false
    fetch("/api/v1/providers")
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { providers?: LiveProviderInfo[] } | null) => {
        if (cancelled || !data?.providers) return
        const enabled = data.providers.filter((p) => p.enabled)
        // Prefer Zhipu GLM Coding Plan first, then DeepSeek
        enabled.sort((a, b) => {
          const rank = (p: LiveProviderInfo) =>
            p.preset_id === "zhipu_coding" ? 0 : p.preset_id === "deepseek" ? 1 : 2
          return rank(a) - rank(b)
        })
        setProviders(enabled)
        if (enabled.length > 0 && !selectedProviderId) {
          setSelectedProviderId(enabled[0].id)
          const firstModel = enabled[0].models.find((m) => m.enabled)?.id ?? enabled[0].models[0]?.id ?? ""
          setSelectedModel(firstModel)
        }
      })
      .catch(() => {
        // Ignore when offline/static
      })
    return () => {
      cancelled = true
    }
  }, [mode, selectedProviderId])

  const stopSimulation = useCallback((reason?: string) => {
    if (streamTimerRef.current !== null) {
      window.clearInterval(streamTimerRef.current)
      streamTimerRef.current = null
    }
    if (liveAbortRef.current) {
      liveAbortRef.current.abort()
      liveAbortRef.current = null
    }
    setStreaming(false)
    if (reason) setStatusLabel(reason)
  }, [])

  const selectScenario = (next: PlaygroundScenario) => {
    stopSimulation()
    setScenarioId(next.id)
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href)
      url.searchParams.set("scenario", next.id)
      window.history.replaceState(null, "", url.toString())
    }
    streamTargetRef.current = next.rawStream
    streamCursorRef.current = next.rawStream.length
    setDisplayedText(next.rawStream)
    setLivePrompt(next.defaultPrompt)
    setFaultNote(null)
    setFollowUpEcho(null)
    setStatusLabel(`已切换场景 ${next.number}（全量）`)
    setUiStateSnapshot(loadSavedUiState(next.id))
  }

  const startSimulatedStream = (opts?: { highFreq?: boolean; injectBadPatch?: boolean }) => {
    stopSimulation()
    const payload = opts?.injectBadPatch
      ? scenario.rawStream.replace(
          '{"op":"add","path":"/elements"',
          '{"bad_patch": true\n{"op":"add","path":"/elements"',
        )
      : scenario.rawStream
    streamTargetRef.current = payload
    streamCursorRef.current = 0
    chunkCountRef.current = 0
    streamStartMsRef.current = performance.now()
    setDisplayedText("")
    setStreaming(true)
    setFaultNote(opts?.injectBadPatch ? "已注入畸形 JSONL 补丁测试容错跳过" : null)
    setStatusLabel(opts?.highFreq ? "高频抗闪压测流式输出中…" : "确定性流式输出中…")
    if (opts?.highFreq) setShowFillerHistory(true)

    const chunkSize = opts?.highFreq ? 10 : 24
    const intervalMs = opts?.highFreq ? 16 : 24

    streamTimerRef.current = window.setInterval(() => {
      const prev = streamCursorRef.current
      const next = Math.min(payload.length, prev + chunkSize)
      streamCursorRef.current = next
      chunkCountRef.current += 1
      const nowText = payload.slice(0, next)
      setDisplayedText(nowText)
      const nowMs = Math.round(performance.now() - streamStartMsRef.current)
      setMetrics((m) => ({
        chunks: chunkCountRef.current,
        firstByteMs: m.firstByteMs ?? nowMs,
        firstTextMs: m.firstTextMs ?? nowMs,
        elapsedMs: nowMs,
      }))
      if (next >= payload.length) {
        stopSimulation(`流式完成（${chunkCountRef.current} 个分片，耗时 ${nowMs}ms）`)
      }
    }, intervalMs)
  }

  const injectDelayedTextTest = () => {
    stopSimulation()
    setDisplayedText("")
    setStreaming(true)
    setStatusLabel("等待阶段：仅收到推理事件（尚未出正文）…")
    setFaultNote("模拟上游先发 reasoning/thinking 事件，600ms 后才到首正文。")
    streamStartMsRef.current = performance.now()
    window.setTimeout(() => {
      const firstTextMs = Math.round(performance.now() - streamStartMsRef.current)
      setDisplayedText(scenario.rawStream)
      setStreaming(false)
      setStatusLabel(`迟到正文到达并完成（首正文 ${firstTextMs}ms）`)
      setMetrics({ chunks: 1, firstByteMs: 50, firstTextMs, elapsedMs: firstTextMs })
    }, 600)
  }

  const runLiveStream = async () => {
    if (!selectedProviderId || !selectedModel || !livePrompt.trim()) return
    stopSimulation()
    const ctrl = new AbortController()
    liveAbortRef.current = ctrl
    setDisplayedText("")
    setStreaming(true)
    setFaultNote(null)
    setStatusLabel(`直连真实模型 ${selectedModel} 流式生成中…`)
    const started = performance.now()
    let firstChunkMs: number | null = null
    let acc = ""
    let chunks = 0

    try {
      const res = await fetch("/api/v1/playground/stream", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-ExamNotebook-Action": "workspace",
        },
        body: JSON.stringify({
          provider_id: selectedProviderId,
          model: selectedModel,
          prompt: livePrompt.trim(),
        }),
        signal: ctrl.signal,
      })
      if (!res.ok || !res.body) {
        setStreaming(false)
        setStatusLabel(`请求失败（HTTP ${res.status}）`)
        return
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ""
      let currentEvent = "message"

      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split("\n")
        buffer = lines.pop() ?? ""
        for (const rawLine of lines) {
          const line = rawLine.replace(/\r$/, "")
          if (line.startsWith("event:")) {
            currentEvent = line.slice(6).trim()
          } else if (line.startsWith("data:")) {
            const jsonText = line.slice(5).trim()
            if (!jsonText) continue
            try {
              const data = JSON.parse(jsonText) as Record<string, unknown>
              if (currentEvent === "delta" && typeof data.text === "string") {
                acc += data.text
                chunks += 1
                if (firstChunkMs === null) {
                  firstChunkMs = Math.round(performance.now() - started)
                }
                setDisplayedText(acc)
                setMetrics({
                  chunks,
                  firstByteMs: firstChunkMs,
                  firstTextMs: firstChunkMs,
                  elapsedMs: Math.round(performance.now() - started),
                })
              } else if (currentEvent === "completed") {
                const elapsed = Math.round(performance.now() - started)
                setStatusLabel(
                  `真模完成（${String(data.model ?? selectedModel)} · 首字 ${String(data.first_text_ms ?? firstChunkMs ?? "-")}ms · 总计 ${elapsed}ms）`,
                )
              } else if (currentEvent === "error") {
                setFaultNote(String(data.message ?? "真模调用失败"))
              }
            } catch {
              // Ignore malformed SSE lines
            }
          }
        }
      }
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        setFaultNote(err instanceof Error ? err.message : "真模连接中断")
      }
    } finally {
      setStreaming(false)
      liveAbortRef.current = null
    }
  }

  // Scroll lock: only follow bottom if user stayed pinned near bottom
  useEffect(() => {
    const el = scrollContainerRef.current
    if (!el || !pinnedBottom || !streaming) return
    el.scrollTop = el.scrollHeight
  }, [displayedText, pinnedBottom, streaming])

  const handleScrollContainer = () => {
    const el = scrollContainerRef.current
    if (!el) return
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight
    setPinnedBottom(distance < 48)
  }

  const parsedParts = useMemo(
    () => parseV4StreamIncremental(displayedText, streaming),
    [displayedText, streaming],
  )

  const citationsMap = useMemo(() => {
    const map = new Map<string, CitationSnapshot>()
    for (const c of scenario.citations ?? []) {
      map.set(c.citation_id, c)
    }
    return map
  }, [scenario.citations])

  const handleUiStateChange = useCallback(
    (nextState: Record<string, unknown>) => {
      setUiStateSnapshot(nextState)
      try {
        scopedStorage("localStorage").setItem(
          `${STORAGE_STATE_KEY}.${scenario.id}`,
          JSON.stringify(nextState),
        )
      } catch {
        // Ignore storage quota errors
      }
    },
    [scenario.id],
  )

  const activeProvider = providers.find((p) => p.id === selectedProviderId)

  return (
    <div className="sn-pg-shell" data-theme={theme} data-testid="genui-playground">
      <header className="sn-pg-topbar">
        <div className="sn-pg-brand">
          <h1>Generative UI v4 独立试验台</h1>
          <span className="sn-v4-badge">/playground/genui</span>
          <span className="sn-pg-status-line" role="status">
            {statusLabel}
          </span>
        </div>
        <div className="sn-pg-actions">
          <button
            type="button"
            className={`sn-pg-btn${mode === "sim" ? " is-active" : ""}`}
            onClick={() => setMode("sim")}
          >
            确定性仿真模式
          </button>
          <button
            type="button"
            className={`sn-pg-btn${mode === "live" ? " is-active" : ""}`}
            onClick={() => setMode("live")}
          >
            直连真实模型（智谱 / DeepSeek）
          </button>
          <button
            type="button"
            className="sn-pg-btn"
            aria-label={theme === "light" ? "切换暗色主题" : "切换浅色主题"}
            onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
          >
            {theme === "light" ? <Moon size={14} aria-hidden="true" /> : <Sun size={14} aria-hidden="true" />}
            {theme === "light" ? "暗色" : "浅色"}
          </button>
          <a href="/" className="sn-pg-btn">
            返回主工作台
          </a>
        </div>
      </header>

      <main className="sn-pg-main">
        <aside className="sn-pg-scenarios" aria-label="v4 验证场景列表">
          <div className="sn-pg-section-label">13 大场景清单</div>
          {PLAYGROUND_SCENARIOS.map((item) => (
            <button
              key={item.id}
              type="button"
              data-scenario-id={item.id}
              className={`sn-pg-scenario-btn${item.id === scenario.id ? " is-active" : ""}`}
              onClick={() => selectScenario(item)}
            >
              <span className="sn-pg-scenario-title">
                {item.number}. {item.title}
              </span>
              <span className="sn-pg-scenario-cat">{item.category}</span>
            </button>
          ))}
        </aside>

        <section className="sn-pg-stage-col">
          <div className="sn-pg-toolbar">
            <p className="sn-pg-desc">{scenario.description}</p>
            {mode === "sim" ? (
              <div className="sn-pg-toolbar-row">
                <button
                  type="button"
                  className="sn-pg-btn is-primary"
                  onClick={() => startSimulatedStream()}
                >
                  <Play size={13} aria-hidden="true" />
                  流式播放
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  onClick={() => startSimulatedStream({ highFreq: true })}
                >
                  高频防屏闪压测
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  disabled={!streaming}
                  onClick={() => stopSimulation("已中途停止（保留已生成片段）")}
                >
                  <Square size={13} aria-hidden="true" />
                  中断停止
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  onClick={() => selectScenario(scenario)}
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  全量直出
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  onClick={() => startSimulatedStream({ injectBadPatch: true })}
                >
                  注入坏补丁
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  onClick={injectDelayedTextTest}
                >
                  注入迟到正文
                </button>
                <button
                  type="button"
                  className="sn-pg-btn"
                  onClick={() => setShowFillerHistory((v) => !v)}
                >
                  {showFillerHistory ? "隐藏上方历史" : "加长上方历史"}
                </button>
              </div>
            ) : (
              <div className="sn-pg-live-bar">
                <select
                  aria-label="选择模型厂商"
                  value={selectedProviderId}
                  onChange={(e) => {
                    const p = providers.find((item) => item.id === e.target.value)
                    setSelectedProviderId(e.target.value)
                    const m = p?.models.find((x) => x.enabled)?.id ?? p?.models[0]?.id ?? ""
                    setSelectedModel(m)
                  }}
                >
                  {providers.length === 0 ? (
                    <option value="">未检测到已启用的在线模型厂商</option>
                  ) : (
                    providers.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))
                  )}
                </select>
                <select
                  aria-label="选择模型"
                  value={selectedModel}
                  onChange={(e) => setSelectedModel(e.target.value)}
                >
                  {(activeProvider?.models ?? []).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name || m.id}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  value={livePrompt}
                  aria-label="输入真模测试提示词"
                  onChange={(e) => setLivePrompt(e.target.value)}
                />
                <button
                  type="button"
                  className="sn-pg-btn is-primary"
                  disabled={!selectedProviderId || !selectedModel || streaming}
                  onClick={() => void runLiveStream()}
                >
                  发送真模测试
                </button>
                {streaming && (
                  <button
                    type="button"
                    className="sn-pg-btn"
                    onClick={() => stopSimulation("已中止真模生成")}
                  >
                    停止
                  </button>
                )}
              </div>
            )}
            {faultNote && (
              <div className="sn-v4-degraded" role="status">
                {faultNote}
              </div>
            )}
          </div>

          <div
            ref={scrollContainerRef}
            className="sn-pg-thread-scroll"
            data-testid="playground-scroll-stage"
            onScroll={handleScrollContainer}
          >
            {showFillerHistory && (
              <div className="sn-pg-history-filler" data-testid="playground-history-filler">
                <strong>历史对话前序段落（用于上翻滚屏与防跳动验证）</strong>
                <p>
                  第 1 轮回顾：在测试长流式消息时，向上翻阅上方历史消息应当保持当前阅读位置不被拉回底部；下方新增区块完成后也应维持已有节点稳定。
                </p>
                <p>
                  第 2 轮回顾：消费者在预算线约束 $P_x x + P_y y = I$ 下追求效用最大化，满足边际替代率等于价格比。
                </p>
                <p>第 3 轮回顾：B+ 树多路平衡查找树保证所有叶子节点处于同一深度。</p>
                <p>第 4 轮回顾：请尝试在流式输出过程中滚动到此处并观察位置是否保持稳定。</p>
              </div>
            )}

            <div className="sn-pg-message-card" data-testid="playground-message-card">
              <V4MessageView
                key={scenario.id}
                messageId={`pg-${scenario.id}`}
                parts={parsedParts}
                streaming={streaming}
                citations={citationsMap}
                initialUiState={uiStateSnapshot}
                onUiStateChange={handleUiStateChange}
                onAskFollowUp={(text) => setFollowUpEcho(`已触发追问预填：${text}`)}
                onSelectClarify={(payload) =>
                  setFollowUpEcho(`已选择澄清项 [${payload.label}] → ${payload.prompt}`)
                }
              />

              {citationsMap.size > 0 && (
                <div style={{ marginTop: 12 }}>
                  <AnswerCitations
                    messageId={`pg-${scenario.id}`}
                    citations={citationsMap}
                    onOpenCitation={(snap) =>
                      setFollowUpEcho(`已点击引用定位：${snap.filename}（${snap.citation_id}）`)
                    }
                  />
                </div>
              )}

              {followUpEcho && (
                <div className="sn-pg-followup-banner" role="status">
                  {followUpEcho}
                </div>
              )}
            </div>

            {!pinnedBottom && (
              <button
                type="button"
                className="sn-pg-btn is-primary sn-pg-scroll-bottom-btn"
                onClick={() => {
                  const el = scrollContainerRef.current
                  if (el) {
                    el.scrollTop = el.scrollHeight
                    setPinnedBottom(true)
                  }
                }}
              >
                回到底部
              </button>
            )}
          </div>
        </section>

        <aside className="sn-pg-inspector" aria-label="调试检查面板">
          <div className="sn-pg-toolbar-row">
            {(
              [
                { id: "parts", label: `Segments (${parsedParts.length})` },
                { id: "state", label: "StateStore" },
                { id: "raw", label: "Raw Stream" },
                { id: "metrics", label: "Timing" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                className={`sn-pg-btn${inspectorTab === tab.id ? " is-active" : ""}`}
                onClick={() => setInspectorTab(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {inspectorTab === "parts" && (
            <pre className="sn-pg-inspector-pre" data-testid="inspector-parts">
              {JSON.stringify(
                parsedParts.map((p) =>
                  p.kind === "markdown"
                    ? { id: p.id, kind: p.kind, streaming: p.streaming, chars: p.content.length }
                    : p.kind === "spec"
                      ? {
                          id: p.id,
                          kind: p.kind,
                          streaming: p.streaming,
                          patchesApplied: p.patchesApplied,
                          skippedLineCount: p.skippedLineCount,
                          root: p.spec?.root ?? "",
                        }
                      : {
                          id: p.id,
                          kind: p.kind,
                          stage: p.stage,
                          meta: p.meta,
                        },
                ),
                null,
                2,
              )}
            </pre>
          )}

          {inspectorTab === "state" && (
            <pre className="sn-pg-inspector-pre" data-testid="inspector-state">
              {JSON.stringify(uiStateSnapshot, null, 2)}
            </pre>
          )}

          {inspectorTab === "raw" && (
            <pre className="sn-pg-inspector-pre" data-testid="inspector-raw">
              {displayedText}
            </pre>
          )}

          {inspectorTab === "metrics" && (
            <pre className="sn-pg-inspector-pre" data-testid="inspector-metrics">
              {JSON.stringify({ streaming, pinnedBottom, ...metrics }, null, 2)}
            </pre>
          )}
        </aside>
      </main>
    </div>
  )
}
