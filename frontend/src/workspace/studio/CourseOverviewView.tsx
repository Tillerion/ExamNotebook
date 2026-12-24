import { Choice } from "./../Choice"
import { apiFetch as fetch } from "../../cloud/client"
import { useEffect, useMemo, useState } from "react"
import { Calendar, Sparkles, Tag } from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { IconEdit, SourceKindIcon, StudioKindIcon } from "../icons"
import type { ForgeCourseSummary } from "../CourseStartHub"
import { fetchForgeSummary } from "../forge/forgeApi"
import { getCachedSources, subscribeSourcesCache } from "../sources/sourceCache"
import type { SourceItem, SourceKind } from "../sources/types"
import { formatStudioTimestamp, type StudioNotebookSnapshot } from "./studioModel"
import { ForgeNoticeBanner, ForgeNoticeStack } from "../forge/ForgeNoticeBanner"

const SUBJECT_PRESETS = [
  "经济学",
  "计算机",
  "数学",
  "物理与工程",
  "法学",
  "医学与生物",
  "语言与人文",
  "管理学",
  "综合学科",
] as const

const SOURCE_KIND_LABELS: Record<SourceKind, string> = {
  pdf: "PDF",
  markdown: "Markdown",
  document: "Word 文档",
  presentation: "PPT 演示",
  spreadsheet: "表格",
  image: "图片",
  text: "纯文本",
}

function computeCountdown(examDate?: string): { text: string; tone: "urgent" | "normal" | "past" } | null {
  if (!examDate || !/^\d{4}-\d{2}-\d{2}$/.test(examDate)) return null
  const now = new Date()
  const todayUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  const [y, m, d] = examDate.split("-").map(Number)
  const targetUtc = Date.UTC(y, m - 1, d)
  const diffDays = Math.round((targetUtc - todayUtc) / 86_400_000)
  if (diffDays === 0) return { text: "就在今天", tone: "urgent" }
  if (diffDays > 0) {
    return {
      text: `距离考试还有 ${diffDays} 天`,
      tone: diffDays <= 14 ? "urgent" : "normal",
    }
  }
  return { text: `考试已过 ${Math.abs(diffDays)} 天`, tone: "past" }
}

export interface CourseOverviewViewProps {
  notebook: StudioNotebookSnapshot
  onEditCourse?: () => void
  onNotebookUpdated?: (updated: StudioNotebookSnapshot) => void
  onOpenForgeModule?: (itemId: string) => void
}

export function CourseOverviewView({
  notebook,
  onEditCourse,
  onNotebookUpdated,
  onOpenForgeModule,
}: CourseOverviewViewProps) {
  const [sources, setSources] = useState<SourceItem[]>(
    () => getCachedSources(notebook.id) ?? [],
  )
  const [summary, setSummary] = useState<ForgeCourseSummary | null>(null)
  const [generating, setGenerating] = useState(false)
  const [savingMeta, setSavingMeta] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [subjectDraft, setSubjectDraft] = useState(notebook.subject_category ?? "")
  const [examDateDraft, setExamDateDraft] = useState(notebook.exam_date ?? "")

  useEffect(() => {
    setSubjectDraft(notebook.subject_category ?? "")
    setExamDateDraft(notebook.exam_date ?? "")
  }, [notebook.id, notebook.subject_category, notebook.exam_date])

  useEffect(() => {
    const sync = () => setSources(getCachedSources(notebook.id) ?? [])
    sync()
    return subscribeSourcesCache(notebook.id, sync)
  }, [notebook.id])

  useEffect(() => {
    const controller = new AbortController()
    void fetchForgeSummary(notebook.id, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSummary(res)
      })
      .catch(() => {
        // Ignore non-critical summary error
      })
    return () => controller.abort()
  }, [notebook.id])

  const sourceBreakdown = useMemo(() => {
    const map = new Map<SourceKind, number>()
    let readyCount = 0
    for (const s of sources) {
      map.set(s.kind, (map.get(s.kind) ?? 0) + 1)
      if (s.index_status === "ready") readyCount += 1
    }
    return {
      total: sources.length,
      readyCount,
      byKind: Array.from(map.entries()).sort((a, b) => b[1] - a[1]),
    }
  }, [sources])

  const countdown = computeCountdown(examDateDraft || notebook.exam_date)

  const handleGenerateOverview = async () => {
    if (generating) return
    setGenerating(true)
    setError(null)
    setNotice(null)
    try {
      const res = await fetch(
        `/api/v1/notebooks/${encodeURIComponent(notebook.id)}/overview/generate`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "X-ExamNotebook-Action": "workspace",
          },
        },
      )
      if (!res.ok) {
        let msg = `生成课程简介失败（HTTP ${res.status}）`
        try {
          const data = (await res.json()) as { detail?: { message?: string } | string }
          if (typeof data.detail === "string") msg = data.detail
          else if (data.detail?.message) msg = data.detail.message
        } catch {
          // ignore
        }
        throw new Error(msg)
      }
      const updated = (await res.json()) as StudioNotebookSnapshot
      const overviewSource = res.headers.get("X-Overview-Source")
      onNotebookUpdated?.(updated)
      setNotice(
        overviewSource === "ai"
          ? "已调用模型根据本课资料自动生成课程简介与学科分类。"
          : "当前未连接可用模型或调用未返回结果，已先按课程资料清单生成基础简介（可在设置配置模型后重试）。",
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "自动生成简介失败。")
    } finally {
      setGenerating(false)
    }
  }

  const handleSaveMeta = async (patch: { subject_category?: string; exam_date?: string }) => {
    if (savingMeta) return
    setSavingMeta(true)
    setError(null)
    try {
      const res = await fetch(
        `/api/v1/notebooks/${encodeURIComponent(notebook.id)}`,
        {
          method: "PATCH",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-ExamNotebook-Action": "workspace",
          },
          body: JSON.stringify(patch),
        },
      )
      if (!res.ok) throw new Error(`保存失败（HTTP ${res.status}）`)
      const updated = (await res.json()) as StudioNotebookSnapshot
      onNotebookUpdated?.(updated)
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存课程元信息失败。")
    } finally {
      setSavingMeta(false)
    }
  }

  return (
    <article className="sn-studio-view" aria-label="课程概览" data-testid="course-overview-view">
      <header className="sn-studio-view-head">
        <div className="sn-studio-view-title-row">
          <span className="sn-studio-view-icon">
            <StudioKindIcon kind="course-overview" size={18} />
          </span>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <h2 className="sn-studio-view-title">{notebook.title}</h2>
              {(notebook.subject_category || subjectDraft) && (
                <Badge variant="accent" data-testid="course-subject-badge">
                  {notebook.subject_category || subjectDraft}
                </Badge>
              )}
              {countdown && (
                <Badge
                  variant={countdown.tone === "urgent" ? "default" : "secondary"}
                  className="sn-mono"
                  data-testid="course-exam-countdown"
                >
                  {countdown.text}
                </Badge>
              )}
            </div>
            <p className="sn-studio-view-meta">
              {notebook.archived ? "已归档" : "进行中"} · 更新于{" "}
              <span className="sn-mono">{formatStudioTimestamp(notebook.updated_at)}</span>
            </p>
          </div>
        </div>
        <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <Button
            type="button"
            size="sm"
            variant="default"
            disabled={generating || sourceBreakdown.total === 0}
            onClick={() => void handleGenerateOverview()}
            data-testid="course-overview-ai-generate-btn"
            title={sourceBreakdown.total === 0 ? "请先导入课程资料" : "根据本课资料自动生成简介与学科分类"}
          >
            <Sparkles size={13} />
            <span>{generating ? "生成中…" : "AI 生成简介"}</span>
          </Button>
          {onEditCourse && (
            <button
              type="button"
              className="sn-btn sn-btn-secondary sn-btn-sm"
              onClick={onEditCourse}
            >
              <IconEdit size={14} />
              <span>编辑课程</span>
            </button>
          )}
        </div>
      </header>

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
        {notice && (
          <ForgeNoticeBanner
            tone="info"
            message={notice}
            onDismiss={() => setNotice(null)}
          />
        )}
      </ForgeNoticeStack>

      {/* Course Description */}
      <section className="sn-studio-view-section">
        <h3 className="sn-studio-view-section-title">课程简介</h3>
        {notebook.description ? (
          <p className="sn-studio-view-desc" data-testid="course-overview-description">
            {notebook.description}
          </p>
        ) : (
          <p className="sn-studio-view-muted">
            暂未填写课程简介。点击右上角「AI 生成简介」即可根据已上传资料自动提炼，也可点击「编辑课程」手动编写。
          </p>
        )}
      </section>

      {/* Subject Category & Exam Date quick settings */}
      <section className="sn-studio-view-section">
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
            gap: 12,
          }}
        >
          <label className="sn-forge-field">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Tag size={13} />
              <span>学科分类</span>
            </span>
            <Choice
              className="sn-forge-select"
              value={subjectDraft}
              disabled={savingMeta}
              data-testid="course-subject-select"
              onChange={(e) => {
                const val = e.target.value
                setSubjectDraft(val)
                void handleSaveMeta({ subject_category: val })
              }}
            >
              <option value="">未分类</option>
              {SUBJECT_PRESETS.map((cat) => (
                <option key={cat} value={cat}>
                  {cat}
                </option>
              ))}
              {subjectDraft && !(SUBJECT_PRESETS as readonly string[]).includes(subjectDraft) && (
                <option value={subjectDraft}>{subjectDraft}</option>
              )}
            </Choice>
          </label>

          <label className="sn-forge-field">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Calendar size={13} />
              <span>目标考试日期（可选）</span>
            </span>
            <input
              type="date"
              className="sn-forge-input sn-mono"
              value={examDateDraft}
              disabled={savingMeta}
              data-testid="course-exam-date-input"
              onChange={(e) => {
                const val = e.target.value
                setExamDateDraft(val)
                void handleSaveMeta({ exam_date: val })
              }}
            />
          </label>
        </div>
      </section>

      {/* Compact 4-KPI Learning Progress Overview */}
      {summary && (
        <section className="sn-studio-view-section">
          <h3 className="sn-studio-view-section-title">学习进度一览</h3>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))",
              gap: 10,
            }}
          >
            {[
              { id: "exam-paper", label: "模拟试卷", value: summary.exam_papers_count, unit: "套" },
              {
                id: "analytics",
                label: "近 7 日正确率",
                value:
                  summary.quiz_accuracy_7d !== null
                    ? `${Math.round(summary.quiz_accuracy_7d * 100)}`
                    : "—",
                unit: summary.quiz_accuracy_7d !== null ? "%" : "",
              },
              { id: "flashcards", label: "待复习闪卡", value: summary.due_flashcards, unit: "张" },
              { id: "mistakes", label: "待攻克错题", value: summary.active_mistakes, unit: "题" },
            ].map((kpi) => (
              <button
                key={kpi.id}
                type="button"
                onClick={() => onOpenForgeModule?.(kpi.id)}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "flex-start",
                  gap: 4,
                  padding: "10px 12px",
                  borderRadius: 8,
                  border: "1px solid var(--sn-border)",
                  background: "var(--sn-surface-elevated)",
                  cursor: onOpenForgeModule ? "pointer" : "default",
                  textAlign: "left",
                }}
              >
                <span style={{ fontSize: "var(--sn-type-meta, 12px)", color: "var(--sn-text-muted)" }}>{kpi.label}</span>
                <span className="sn-mono" style={{ fontSize: "calc(20px * var(--sn-scale, 1))", fontWeight: 700, color: "var(--sn-text)" }}>
                  {kpi.value}
                  <span style={{ fontSize: "var(--sn-type-meta, 12px)", fontWeight: 400, marginLeft: 3, color: "var(--sn-text-muted)" }}>
                    {kpi.unit}
                  </span>
                </span>
              </button>
            ))}
          </div>
          {onOpenForgeModule && (
            <button
              type="button"
              onClick={() => onOpenForgeModule("course-memories")}
              data-testid="course-overview-open-learning-path"
              style={{
                marginTop: 10,
                width: "100%",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                padding: "10px 13px",
                borderRadius: 9,
                border: "1px solid color-mix(in srgb, var(--sn-accent) 32%, var(--sn-border))",
                background: "color-mix(in srgb, var(--sn-accent-soft) 40%, var(--sn-surface-elevated))",
                cursor: "pointer",
                textAlign: "left",
                color: "var(--sn-text)",
              }}
            >
              <span>
                <strong style={{ fontSize: 13.5, display: "block" }}>打开本课「学情与路径」工作台</strong>
                <span style={{ fontSize: 12, color: "var(--sn-text-muted)" }}>
                  查看按章节复习进度、交互式概念先修图谱、红黄蓝绿灰四象限规划并一键联动 Forge
                </span>
              </span>
              <span style={{ fontSize: 12.5, fontWeight: 600, color: "var(--sn-accent)", whiteSpace: "nowrap" }}>
                进入规划 →
              </span>
            </button>
          )}
        </section>
      )}

      {/* Source Breakdown */}
      <section className="sn-studio-view-section">
        <h3 className="sn-studio-view-section-title">
          资料构成（共 {sourceBreakdown.total} 份 · 已索引 {sourceBreakdown.readyCount} 份）
        </h3>
        {sourceBreakdown.byKind.length === 0 ? (
          <p className="sn-studio-view-muted">尚未导入资料，可在左侧资料区上传教材、讲义或笔记。</p>
        ) : (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {sourceBreakdown.byKind.map(([kind, count]) => (
              <span
                key={kind}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "5px 10px",
                  borderRadius: 999,
                  border: "1px solid var(--sn-border)",
                  background: "var(--sn-surface-elevated)",
                  fontSize: "var(--sn-type-hint, 12.5px)",
                }}
              >
                <SourceKindIcon kind={kind} size={14} />
                <span>{SOURCE_KIND_LABELS[kind] ?? kind}</span>
                <span className="sn-mono" style={{ fontWeight: 600 }}>
                  {count}
                </span>
              </span>
            ))}
          </div>
        )}
      </section>

      <dl className="sn-studio-view-facts">
        <div className="sn-studio-fact-row">
          <dt>创建时间</dt>
          <dd className="sn-mono">{formatStudioTimestamp(notebook.created_at)}</dd>
        </div>
        <div className="sn-studio-fact-row">
          <dt>最近更新</dt>
          <dd className="sn-mono">{formatStudioTimestamp(notebook.updated_at)}</dd>
        </div>
        <div className="sn-studio-fact-row">
          <dt>课程标识</dt>
          <dd className="sn-code-font">{notebook.id}</dd>
        </div>
      </dl>
    </article>
  )
}
