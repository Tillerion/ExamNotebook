import { useEffect, useState } from "react"
import { BarChart3, Sparkles } from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { SafePlainMathContent } from "../markdown"
import { DraftCardSkeleton } from "../motion"
import { fetchCourseAnalytics, type CourseAnalyticsData } from "./forgeApi"
import { useForgeContentZoom } from "./useForgeContentZoom"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const QTYPE_NAME: Record<string, string> = {
  single_choice: "单选题",
  multiple_choice: "多选题",
  true_false: "判断题",
  fill_blank: "填空题", short_answer: "简答题",
}

export interface LearningAnalyticsViewProps {
  notebookId: string
  notebookTitle: string
  onPracticeWeakPoint?: (knowledgePoint: string) => void
}

export function LearningAnalyticsView({
  notebookId,
  notebookTitle,
  onPracticeWeakPoint,
}: LearningAnalyticsViewProps) {
  const [days, setDays] = useState(14)
  const { contentZoomStyle } = useForgeContentZoom()
  const [attempt, setAttempt] = useState(0)
  const requestKey = `${notebookId}:${days}:${attempt}`
  const [result, setResult] = useState<{
    key: string
    data?: CourseAnalyticsData
    error?: string
  } | null>(null)
  const data = result?.key === requestKey ? result.data : undefined
  const error = result?.key === requestKey ? result.error : undefined

  useEffect(() => {
    let current = true
    setResult(null)
    void fetchCourseAnalytics(notebookId, days)
      .then(fresh => {
        if (current) setResult({ key: requestKey, data: fresh })
      })
      .catch(err => {
        if (current) setResult({ key: requestKey, error: err instanceof Error && err.message ? err.message : "加载学习分析失败" })
      })
    return () => { current = false }
  }, [notebookId, days, requestKey])

  const ov = data?.overview
  const acc7d =
    ov && ov.quiz_accuracy_7d !== null ? `${Math.round(ov.quiz_accuracy_7d * 100)}%` : "—"

  // Give every observation its own readable date, including the 30-day view.
  const points = data?.accuracy_trend.length ?? 0
  const chartWidth = Math.max(280, 96 + (points - 1) * 54)
  const pointX = (index: number) => points <= 1 ? chartWidth / 2 : 56 + index * (chartWidth - 96) / (points - 1)

  const masteryTotal = data
    ? data.flashcard_mastery.new +
      data.flashcard_mastery.learning +
      data.flashcard_mastery.review +
      data.flashcard_mastery.relearning
    : 0

  return (
    <div className="sn-forge-view" data-testid="forge-analytics-view">
      <header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-analytics">
            <BarChart3 size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>学习数据分析</h2>
        </div>
        <div className="sn-forge-header-actions">
          <div className="sn-forge-seg">
            {[7, 14, 30].map((d) => (
              <button
                key={d}
                type="button"
                className={`sn-mono${days === d ? " is-active" : ""}`}
                aria-pressed={days === d}
                onClick={() => setDays(d)}
              >
                近 {d} 天
              </button>
            ))}
          </div>
        </div>
      </header>

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            action={
              <Button type="button" size="sm" variant="outline" onClick={() => setAttempt(n => n + 1)}>
                重试
              </Button>
            }
            onDismiss={() => setResult((prev) => (prev ? { ...prev, error: undefined } : null))}
          />
        )}
      </ForgeNoticeStack>

      {error ? null : result?.key === requestKey && !data ? (
        <div className="sn-forge-empty">
          <span>暂无学习分析数据。</span>
          <Button type="button" size="sm" variant="outline" onClick={() => setAttempt(n => n + 1)}>
            重新加载
          </Button>
        </div>
      ) : !data || !ov ? (
        <div className="sn-forge-body">
          <DraftCardSkeleton rows={3} label="正在聚合学习记录…" />
        </div>
      ) : (
        <div className="sn-forge-body">
          <div className="sn-forge-zoom-content" style={contentZoomStyle}>
          {/* 4 KPI Cards */}
          <div className="sn-forge-kpi-row">
            <div className="sn-forge-kpi-card">
              <div className="sn-forge-kpi-val is-accent">{acc7d}</div>
              <div className="sn-forge-kpi-label">近 7 天刷题正确率</div>
            </div>
            <div className="sn-forge-kpi-card">
              <div className="sn-forge-kpi-val">{ov.total_attempts}</div>
              <div className="sn-forge-kpi-label">近 {days} 天作答题数</div>
            </div>
            <div className="sn-forge-kpi-card">
              <div className="sn-forge-kpi-val">{ov.active_mistakes}</div>
              <div className="sn-forge-kpi-label">待攻克错题</div>
            </div>
            <div className="sn-forge-kpi-card">
              <div className="sn-forge-kpi-val">
                {ov.due_flashcards} / {ov.total_flashcards}
              </div>
              <div className="sn-forge-kpi-label">待复习 / 全部闪卡</div>
            </div>
          </div>

          {/* Accuracy Trend SVG Chart */}
          <div className="sn-forge-form-card" style={{ maxWidth: "100%" }}>
            <div className="sn-study-row">
              <strong>刷题正确率趋势（近 {days} 天）</strong>
              <Badge variant="secondary" className="sn-mono">
                连续学习 {ov.study_streak_days} 天 · 闪卡复习 {ov.total_reviews} 次
              </Badge>
            </div>
            {data.accuracy_trend.length === 0 ? (
              <div style={{ fontSize: "var(--sn-type-label, 13px)", color: "var(--sn-text-muted)", padding: "12px 0" }}>
                暂无刷题作答记录，完成一次「交互测验」后这里会自动绘制每日正确率走势。
              </div>
            ) : (
              <div className="sn-chart-scroll" tabIndex={0} role="region" aria-label="正确率趋势，可左右滚动">
                <svg
                  viewBox={`0 0 ${chartWidth} 180`}
                  style={{ width: "100%", minWidth: chartWidth, height: 180, display: "block" }}
                  role="img"
                  aria-label="每日刷题正确率走势"
                >
                  {[0, 25, 50, 75, 100].map((pct) => {
                    const y = 148 - (pct / 100) * 124
                    return (
                      <g key={pct}>
                        <line
                          x1="40"
                          y1={y}
                          x2={chartWidth - 20}
                          y2={y}
                          stroke="var(--sn-border)"
                          strokeDasharray="3 3"
                        />
                        <text
                          x="34"
                          y={y + 4}
                          textAnchor="end"
                          fontSize="12"
                          fill="var(--sn-text-muted)"
                        >
                          {pct}%
                        </text>
                      </g>
                    )
                  })}
                  {data.accuracy_trend.length > 1 && (
                    <polyline
                      fill="none"
                      stroke="var(--sn-accent)"
                      strokeWidth="2.2"
                      points={data.accuracy_trend
                        .map((pt, i) => {
                          const x = pointX(i)
                          const y = 148 - pt.accuracy * 124
                          return `${x},${y}`
                        })
                        .join(" ")}
                    />
                  )}
                  {data.accuracy_trend.map((pt, i) => {
                    const x = pointX(i)
                    const y = 148 - pt.accuracy * 124
                    return (
                      <g key={pt.date}>
                        <circle cx={x} cy={y} r="4" fill="var(--sn-accent)" />
                        <text
                          x={x}
                          y={y - 9}
                          textAnchor="middle"
                          fontSize="12"
                          fontWeight="600"
                          fill="var(--sn-text)"
                        >
                          {Math.round(pt.accuracy * 100)}%
                        </text>
                        <text
                          x={x}
                          y="168"
                          textAnchor="middle"
                          fontSize="12"
                          fill="var(--sn-text-muted)"
                        >
                          {pt.date.slice(5)}
                        </text>
                      </g>
                    )
                  })}
                </svg>
              </div>
            )}
          </div>

          {/* Weak Points + 1-Click Remediation */}
          <div className="sn-forge-form-card" style={{ maxWidth: "100%" }}>
            <strong>薄弱知识点排行与一键补强</strong>
            {data.weak_points.length === 0 ? (
              <div style={{ fontSize: "var(--sn-type-label, 13px)", color: "var(--sn-text-muted)" }}>
                当前没有显著薄弱点，保持复习节奏即可。
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {data.weak_points.map((wp) => (
                  <div
                    key={wp.knowledge_point}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      flexWrap: "wrap",
                      overflowWrap: "anywhere",
                      justifyContent: "space-between",
                      gap: 10,
                      padding: "9px 12px",
                      border: "1px solid var(--sn-border)",
                      borderRadius: 8,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <strong>
                        <SafePlainMathContent content={wp.knowledge_point} />
                      </strong>
                      {wp.active_mistakes > 0 && (
                        <Badge variant="secondary" className="sn-mono">
                          留存 {wp.active_mistakes} 题 · 共错 {wp.active_wrong_count} 次
                        </Badge>
                      )}
                      {wp.attempts > 0 && (
                        <Badge variant="secondary" className="sn-mono">本期错 {wp.window_wrong_count} 次</Badge>
                      )}
                      <Badge variant="outline" className="sn-mono">
                        {wp.attempts > 0 ? `本期正确率 ${Math.round(wp.accuracy * 100)}%` : "本期未作答"}
                      </Badge>
                    </div>
                    {onPracticeWeakPoint && (
                      <Button
                        type="button"
                        size="sm"
                        variant="default"
                        onClick={() => onPracticeWeakPoint(wp.knowledge_point)}
                        data-testid="analytics-remediate-btn"
                      >
                        <Sparkles size={12} />
                        <span>针对性刷题</span>
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* FSRS Mastery & Question Type Accuracy */}
          <div
            style={{
              maxWidth: "100%",
              width: "100%",
              margin: "0 auto",
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 300px), 1fr))",
              gap: 14,
            }}
          >
            <div className="sn-forge-form-card" style={{ margin: 0, maxWidth: "100%" }}>
              <strong>FSRS 闪卡掌握度分布</strong>
              <div className="sn-mono" style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 8, fontSize: "var(--sn-type-label, 13px)" }}>
                <div>新卡：{data.flashcard_mastery.new}</div>
                <div>学习中：{data.flashcard_mastery.learning}</div>
                <div style={{ color: "#16a34a", fontWeight: 600 }}>
                  稳定复习：{data.flashcard_mastery.review}
                </div>
                <div style={{ color: "var(--sn-danger)" }}>
                  重学中：{data.flashcard_mastery.relearning}
                </div>
              </div>
              {masteryTotal > 0 && (
                <div style={{ display: "flex", height: 8, borderRadius: 999, overflow: "hidden", background: "var(--sn-surface-rail)" }}>
                  <div style={{ width: `${(data.flashcard_mastery.review / masteryTotal) * 100}%`, background: "#16a34a" }} />
                  <div style={{ width: `${(data.flashcard_mastery.learning / masteryTotal) * 100}%`, background: "var(--sn-accent)" }} />
                  <div style={{ width: `${(data.flashcard_mastery.relearning / masteryTotal) * 100}%`, background: "#d97706" }} />
                </div>
              )}
            </div>

            <div className="sn-forge-form-card" style={{ margin: 0, maxWidth: "100%" }}>
              <strong>各题型正确率分布</strong>
              {data.by_question_type.length === 0 ? (
                <div style={{ fontSize: "var(--sn-type-hint, 12.5px)", color: "var(--sn-text-muted)" }}>暂无分题型统计。</div>
              ) : (
                <div className="sn-mono" style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: "var(--sn-type-label, 13px)" }}>
                  {data.by_question_type.map((qt) => (
                    <div key={qt.question_type} style={{ display: "flex", justifyContent: "space-between" }}>
                      <span>{QTYPE_NAME[qt.question_type] ?? qt.question_type}</span>
                      <span>
                        {Math.round(qt.accuracy * 100)}%（{qt.correct}/{qt.attempts}）
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
          </div>
        </div>
      )}
    </div>
  )
}
