import { SafeMarkdownContent } from "../markdown/SafeMarkdownContent"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { BookOpen, PencilLine, Sparkles, Calculator, BrainCircuit, BriefcaseBusiness, FlaskConical, CodeXml, TrendingUp, Cpu, Landmark, Languages, Scale, Workflow, Sigma, Stethoscope, Atom, ChartColumn, type LucideIcon } from "lucide-react"
import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { isPersonalCloud, remote } from "../../cloud/client"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  createSkill,
  deleteSkill,
  importSkillUpload,
  importSkillUrl,
  listSkills,
  SKILLS_CHANGED_EVENT,
  updateSkill,
  type SkillCategory,
  type SkillImportPreview,
  type SkillItem,
  type SkillScope,
} from "./skillsApi"
import "./skills.css"

type TabFilter = "discipline" | "style" | "custom"

const subjects: Record<string, [LucideIcon, string]> = {
  accounting: [Calculator, "#187968"], "ai-bigdata": [BrainCircuit, "#9670dc"],
  business: [BriefcaseBusiness, "#ba7621"], chemistry: [FlaskConical, "#199378"],
  cs: [CodeXml, "#337fd1"], economics: [TrendingUp, "#c76938"],
  electronics: [Cpu, "#008697"], finance: [Landmark, "#ad8523"],
  "foreign-lang": [Languages, "#af5597"], law: [Scale, "#7e69cb"],
  "management-or": [Workflow, "#4186b4"], math: [Sigma, "#4574db"],
  medicine: [Stethoscope, "#ce5862"], physics: [Atom, "#269baf"],
  statistics: [ChartColumn, "#628d33"],
}

function SubjectIcon({id}: {id: string}) {
  const [Icon, color] = subjects[id.replace(/^builtin:discipline-/, "")] ?? [BookOpen, "#278172"]
  return <Icon aria-hidden color={color} />
}

const SKILL_CATEGORY_OPTIONS: readonly SelectDropdownOption<SkillCategory>[] = [
  { value: "style", label: "增效风格", description: "默认关闭，按需叠加到对话与出题" },
  { value: "discipline", label: "学科思维", description: "可按课程绑定为主/辅学科" },
  { value: "task", label: "任务专项", description: "用于特定学习任务模板" },
]

const SCOPE_LABELS: Record<SkillScope, string> = {
  chat: "对话",
  exam: "试卷",
  quiz: "测验",
  report: "报告",
  html: "交互网页",
}

const DEFAULT_NEW_SKILL_MD = `---
name: 我的专属学习 Skill
category: style
description: 按我的课程要求自定义讲解与答题风格
scopes: [chat, exam, quiz, report]
---

# 我的专属学习规范

## 核心思维与排版
- 写下你希望 AI 严格遵守的核心要求。

## 聊天讲解与诊错
- 写下你在对话讲解或诊错时的偏好。
`

export function SkillsSettingsPanel() {
  const canEdit = !remote || isPersonalCloud()
  const [skills, setSkills] = useState<SkillItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [tab, setTab] = useState<TabFilter>("discipline")
  const [search, setSearch] = useState("")

  // Detail / editor modal state
  const [viewing, setViewing] = useState<SkillItem | null>(null)
  const [editing, setEditing] = useState<{
    mode: "create" | "edit" | "fork"
    id?: string
    baseBuiltinId?: string | null
    name: string
    category: SkillCategory
    description: string
    scopes: SkillScope[]
    markdown: string
  } | null>(null)
  const [savingEdit, setSavingEdit] = useState(false)

  // Import modal state
  const [importOpen, setImportOpen] = useState(false)
  const [importMode, setImportMode] = useState<"upload" | "url">("upload")
  const [importUrl, setImportUrl] = useState("")
  const [pendingFile, setPendingFile] = useState<File | null>(null)
  const [importPreview, setImportPreview] = useState<SkillImportPreview | null>(null)
  const [importBusy, setImportBusy] = useState(false)
  const [importErr, setImportErr] = useState<string | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const items = await listSkills(signal)
      setSkills(items)
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        setError(err instanceof Error ? err.message : "加载技能库失败")
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void refresh(controller.signal)
    const onChanged = () => void refresh()
    window.addEventListener(SKILLS_CHANGED_EVENT, onChanged)
    return () => {
      controller.abort()
      window.removeEventListener(SKILLS_CHANGED_EVENT, onChanged)
    }
  }, [refresh])

  const counts = useMemo(() => {
    let discipline = 0
    let style = 0
    let custom = 0
    for (const s of skills) {
      if (s.source_kind !== "builtin") custom += 1
      else if (s.category === "discipline") discipline += 1
      else style += 1
    }
    return { discipline, style, custom }
  }, [skills])

  const filteredSkills = useMemo(() => {
    const q = search.trim().toLowerCase()
    return skills.filter((s) => {
      if (tab === "discipline" && (s.source_kind !== "builtin" || s.category !== "discipline")) {
        return false
      }
      if (tab === "style" && (s.source_kind !== "builtin" || s.category === "discipline")) {
        return false
      }
      if (tab === "custom" && s.source_kind === "builtin") {
        return false
      }
      if (!q) return true
      return (
        s.name.toLowerCase().includes(q) ||
        s.description.toLowerCase().includes(q) ||
        s.aliases.some((a) => a.toLowerCase().includes(q))
      )
    })
  }, [search, skills, tab])

  async function handleToggleGlobal(skill: SkillItem) {
    try {
      const updated = await updateSkill(skill.id, {
        enabled_global: !skill.enabled_global,
      })
      setSkills((prev) => prev.map((x) => (x.id === updated.id ? updated : x)))
      setNotice(
        updated.enabled_global
          ? `已全局启用「${updated.name}」（可在任意课程或单轮中生效）。`
          : `已取消「${updated.name}」的全局默认启用。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换失败")
    }
  }

  function openForkEditor(skill: SkillItem) {
    setViewing(null)
    setEditing({
      mode: "fork",
      baseBuiltinId: skill.source_kind === "builtin" ? skill.id : skill.base_builtin_id,
      name: `${skill.name}（自定义版）`,
      category: skill.category,
      description: skill.description,
      scopes: [...skill.scopes],
      markdown: skill.markdown,
    })
  }

  async function handleSaveEditor() {
    if (!editing || savingEdit) return
    setSavingEdit(true)
    setError(null)
    try {
      if (editing.mode === "edit" && editing.id) {
        await updateSkill(editing.id, {
          name: editing.name,
          category: editing.category,
          description: editing.description,
          scopes: editing.scopes,
          markdown: editing.markdown,
        })
        setNotice(`已更新自定义 Skill「${editing.name}」。`)
      } else {
        await createSkill({
          name: editing.name,
          category: editing.category,
          description: editing.description,
          scopes: editing.scopes,
          markdown: editing.markdown,
          base_builtin_id: editing.baseBuiltinId ?? null,
          enabled_global: false,
        })
        setTab("custom")
        setNotice(`已创建 Skill「${editing.name}」（默认关闭，可在课程或对话工具箱按需开启）。`)
      }
      setEditing(null)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存 Skill 失败")
    } finally {
      setSavingEdit(false)
    }
  }

  async function handleDelete(skill: SkillItem) {
    try {
      await deleteSkill(skill.id)
      setNotice(`已删除「${skill.name}」。`)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除 Skill 失败")
    }
  }

  async function handleRunImportPreview() {
    setImportBusy(true)
    setImportErr(null)
    setImportPreview(null)
    try {
      if (importMode === "upload") {
        if (!pendingFile) throw new Error("请先选择一个 .md 或 .zip 文件。")
        const res = await importSkillUpload(pendingFile, false)
        setImportPreview(res)
      } else {
        if (!importUrl.trim()) throw new Error("请先粘贴 GitHub 或 HTTPS SKILL.md 链接。")
        const res = await importSkillUrl(importUrl.trim(), false)
        setImportPreview(res)
      }
    } catch (err) {
      setImportErr(err instanceof Error ? err.message : "解析体检失败")
    } finally {
      setImportBusy(false)
    }
  }

  async function handleConfirmImport() {
    if (!importPreview) return
    const proof = importPreview.content_sha256
    setImportBusy(true)
    setImportErr(null)
    try {
      const res =
        importMode === "upload" && pendingFile
          ? await importSkillUpload(pendingFile, true, proof)
          : await importSkillUrl(importUrl.trim(), true, proof)
      if (res.saved && res.skill) {
        setImportOpen(false)
        setImportPreview(null)
        setPendingFile(null)
        setImportUrl("")
        setTab("custom")
        setNotice(`已安全导入 Skill「${res.skill.name}」（默认关闭，按需启用）。`)
        await refresh()
      }
    } catch (err) {
      setImportPreview(null)
      setImportErr(err instanceof Error ? err.message : "导入入库失败")
    } finally {
      setImportBusy(false)
    }
  }

  return (
    <div className="sn-skills-panel sn-setting-page" data-testid="skills-settings-panel">
      <div className="sn-skills-header">
        <div>

        </div>
        {canEdit && <div className="sn-skills-header-actions">
          <button
            type="button"
            className="sn-btn sn-btn-ghost sn-btn-sm"
            data-testid="skills-import-open-btn"
            onClick={() => {
              setImportOpen(true)
              setImportErr(null)
              setImportPreview(null)
            }}
          >
            导入 .md / 链接
          </button>
          <button
            type="button"
            className="sn-btn sn-btn-primary sn-btn-sm"
            data-testid="skills-create-btn"
            onClick={() =>
              setEditing({
                mode: "create",
                name: "我的专属学习 Skill",
                category: "style",
                description: "按我的课程要求自定义讲解与答题风格",
                scopes: ["chat", "exam", "quiz", "report"],
                markdown: DEFAULT_NEW_SKILL_MD,
              })
            }
          >
            + 新建 Skill
          </button>
        </div>}
      </div>

      <div className="sn-skills-toolbar">
        <div className="sn-skills-tabs" onClick={()=>setViewing(null)} role="tablist" aria-label="Skill 分类">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "discipline"}
            data-testid="skills-tab-discipline"
            className={`sn-skills-tab${tab === "discipline" ? " is-active" : ""}`}
            onClick={() => setTab("discipline")}
          >
            学科思维 ({counts.discipline})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "style"}
            data-testid="skills-tab-style"
            className={`sn-skills-tab${tab === "style" ? " is-active" : ""}`}
            onClick={() => setTab("style")}
          >
            增效与基线 ({counts.style})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "custom"}
            data-testid="skills-tab-custom"
            className={`sn-skills-tab${tab === "custom" ? " is-active" : ""}`}
            onClick={() => setTab("custom")}
          >
            自定义与导入 ({counts.custom})
          </button>
        </div>
        <input
          type="search"
          className="sn-skills-search"
          placeholder="搜索学科、课程名或技能…"
          value={search}
          onChange={(e) => {setViewing(null);setSearch(e.target.value)}}
        />
      </div>

      {notice && <div className="sn-skills-notice">{notice}</div>}
      {error && <div className="sn-skills-error" role="alert">{error}</div>}

      {loading && skills.length === 0 ? (
        <div className="sn-skills-empty">正在加载技能库…</div>
      ) : filteredSkills.length === 0 ? (
        <div className="sn-skills-empty">
          {canEdit && tab === "custom"
            ? "还没有自定义或外部导入的 Skill。你可以点击右上角「+ 新建 Skill」、「导入 .md / 链接」，或从内置学科点「复制并自定义」。"
            : "没有匹配该关键词的 Skill。"}
        </div>
      ) : (
        <div className="skill-browser" data-detail={!!viewing || undefined}>
        <div className="sn-skills-grid">
          {filteredSkills.map((skill) => {
            return (
              <div
                key={skill.id}
                className="sn-skill-card"
                data-testid={`skill-card-${skill.slug}`}
              >
                <button className="skill-summary" aria-pressed={(viewing??filteredSkills[0]).id===skill.id} onClick={()=>setViewing(skill)}>
                  {skill.source_kind==="builtin" ? skill.category==="discipline" ? <SubjectIcon id={skill.id}/> : <Sparkles color="#8659c6"/> : <PencilLine color="#cc8122"/>}
                  <span><strong>{skill.name}</strong><small>{skill.description.split(/[。！？\n]/)[0]}</small></span>
                </button>
              </div>
            )
          })}
        </div>
        <article className="skill-detail">
          {viewing && <button className="sn-btn" onClick={()=>setViewing(null)}>返回列表</button>}
          {[filteredSkills.find(item=>item.id===viewing?.id)??filteredSkills[0]].map(skill=>{
            const isBuiltin = skill.source_kind === "builtin"
            const canToggleGlobal = skill.category !== "discipline" && skill.id !== "builtin:task-workbench-core"
            return <section key={skill.id}>
                <h3 className="skill-detail-name">{skill.name}</h3>
                <small>{isBuiltin ? "系统内置" : "自定义"} · 适用范围 {skill.scopes.map(scope => SCOPE_LABELS[scope]).join("、") || "未指定"}</small>
                <div className="sn-skill-card-head">
                  {canEdit && canToggleGlobal && (
                    <label
                      className="sn-skill-global-toggle"
                      title="全局默认开启后，所有课程默认叠加此增效 Skill（默认关闭）"
                    >
                      <span>全局默认</span>
                      <SettingSwitch
                        testId={`skill-global-switch-${skill.slug}`}
                        checked={skill.enabled_global}
                        onChange={() => void handleToggleGlobal(skill)}
                      />
                    </label>
                  )}
                </div>

                {skill.warnings.length > 0 && (
                  <div className="sn-skill-warn-badge">
                    ⚠ 体检提示：{skill.warnings[0]}
                  </div>
                )}

                <div className="sn-skill-card-actions">
                  {canEdit && <button
                    type="button"
                    className="sn-btn sn-btn-ghost sn-btn-sm"
                    onClick={() => openForkEditor(skill)}
                  >
                    复制并自定义
                  </button>}
                  {canEdit && !isBuiltin && (
                    <>
                      <button
                        type="button"
                        className="sn-btn sn-btn-ghost sn-btn-sm"
                        onClick={() =>
                          setEditing({
                            mode: "edit",
                            id: skill.id,
                            name: skill.name,
                            category: skill.category,
                            description: skill.description,
                            scopes: [...skill.scopes],
                            markdown: skill.markdown,
                          })
                        }
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        className="sn-btn sn-btn-ghost sn-btn-sm sn-skill-danger-btn"
                        onClick={() => void handleDelete(skill)}
                      >
                        删除
                      </button>
                    </>
                  )}
                </div>
                <SafeMarkdownContent content={skill.markdown.replace(/^---\s*\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)/,"").replace(/^\s*# [^\n]+\n/,"")}/>
            </section>
          })}
        </article>
        </div>
      )}

      {editing && (
        <div className="sn-skill-submodal-backdrop" onClick={() => !savingEdit && setEditing(null)}>
          <div className="sn-skill-submodal" onClick={(e) => e.stopPropagation()}>
            <div className="sn-skill-submodal-head">
              <strong>
                {editing.mode === "edit"
                  ? "编辑自定义 Skill"
                  : editing.mode === "fork"
                    ? "基于内置模板自定义 Skill"
                    : "新建自定义 Skill"}
              </strong>
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                disabled={savingEdit}
                onClick={() => setEditing(null)}
              >
                取消
              </button>
            </div>

            <div className="sn-skill-form">
              <div className="sn-skill-form-row">
                <label className="sn-skill-field">
                  <span>名称</span>
                  <input
                    type="text"
                    value={editing.name}
                    maxLength={80}
                    onChange={(e) => setEditing({ ...editing, name: e.target.value })}
                  />
                </label>
                <div className="sn-skill-field">
                  <span>类型</span>
                  <SelectDropdown<SkillCategory>
                    ariaLabel="Skill 类型"
                    triggerTestId="skill-category-select"
                    width="full"
                    options={SKILL_CATEGORY_OPTIONS}
                    value={editing.category}
                    onChange={(next) =>
                      setEditing({ ...editing, category: next })
                    }
                  />
                </div>
              </div>

              <label className="sn-skill-field">
                <span>简介</span>
                <AutoGrowTextarea
                  minRows={2}
                  maxRows={4}
                  allowNewlines={false}
                  value={editing.description}
                  maxLength={280}
                  onChange={(e) => setEditing({ ...editing, description: e.target.value })}
                />
              </label>

              <div className="sn-skill-field">
                <span>生效场景</span>
                <div className="sn-skill-scope-checks">
                  {(Object.keys(SCOPE_LABELS) as SkillScope[]).map((sc) => {
                    const checked = editing.scopes.includes(sc)
                    return (
                      <label key={sc} className="sn-skill-scope-check">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            const next = checked
                              ? editing.scopes.filter((x) => x !== sc)
                              : [...editing.scopes, sc]
                            setEditing({
                              ...editing,
                              scopes: next.length > 0 ? next : ["chat"],
                            })
                          }}
                        />
                        <span>{SCOPE_LABELS[sc]}</span>
                      </label>
                    )
                  })}
                </div>
              </div>

              <label className="sn-skill-field">
                <span>SKILL.md 正文（支持按 ## 标题自动分场景切片）</span>
                <textarea
                  rows={12}
                  value={editing.markdown}
                  onChange={(e) => setEditing({ ...editing, markdown: e.target.value })}
                />
              </label>
            </div>

            <div className="sn-skill-submodal-foot">
              <button
                type="button"
                className="sn-btn sn-btn-primary sn-btn-sm"
                disabled={savingEdit || !editing.markdown.trim()}
                onClick={() => void handleSaveEditor()}
              >
                {savingEdit ? "保存中…" : "保存 Skill"}
              </button>
            </div>
          </div>
        </div>
      )}

      {importOpen && (
        <div className="sn-skill-submodal-backdrop" onClick={() => !importBusy && setImportOpen(false)}>
          <div className="sn-skill-submodal" onClick={(e) => e.stopPropagation()}>
            <div className="sn-skill-submodal-head">
              <strong>导入外部 SKILL.md（带安全与适配体检）</strong>
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                disabled={importBusy}
                onClick={() => setImportOpen(false)}
              >
                关闭
              </button>
            </div>

            <div className="sn-skills-tabs" style={{ marginBottom: 10 }}>
              <button
                type="button"
                className={`sn-skills-tab${importMode === "upload" ? " is-active" : ""}`}
                disabled={importBusy}
                onClick={() => {
                  setImportMode("upload")
                  setImportPreview(null)
                  setImportErr(null)
                }}
              >
                上传本地 .md / .zip
              </button>
              <button
                type="button"
                className={`sn-skills-tab${importMode === "url" ? " is-active" : ""}`}
                disabled={importBusy}
                onClick={() => {
                  setImportMode("url")
                  setImportPreview(null)
                  setImportErr(null)
                }}
              >
                从 GitHub / HTTPS 链接拉取
              </button>
            </div>

            {importMode === "upload" ? (
              <div className="sn-skill-import-box">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".md,.markdown,.txt,.zip"
                  disabled={importBusy}
                  onChange={(e) => {
                    setPendingFile(e.target.files?.[0] ?? null)
                    setImportPreview(null)
                    setImportErr(null)
                  }}
                />
                <p className="sn-skills-subtitle" style={{ marginTop: 6 }}>
                  支持 SKILL.md 或包含 SKILL.md 的 ZIP。只导入 Markdown，压缩包内的脚本不会导入。
                </p>
              </div>
            ) : (
              <label className="sn-skill-field">
                <span>GitHub 仓库 / SKILL.md 链接（仅允许安全 HTTPS）</span>
                <input
                  type="url"
                  placeholder="https://github.com/owner/repo/blob/main/SKILL.md"
                  value={importUrl}
                  disabled={importBusy}
                  onChange={(e) => {
                    setImportUrl(e.target.value)
                    setImportPreview(null)
                    setImportErr(null)
                  }}
                />
              </label>
            )}

            {importErr && <div className="sn-skills-error" role="alert">{importErr}</div>}

            {importPreview && (
              <div className="sn-skill-audit-card">
                <div className="sn-skill-audit-head">
                  <strong>{importPreview.preview.name}</strong>
                  <span>{importPreview.preview.char_count} 字</span>
                </div>
                {importPreview.warnings.length > 0 ? (
                  <ul className="sn-skill-audit-warnings">
                    {importPreview.warnings.map((w, i) => (
                      <li key={i}>⚠ {w}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="sn-skill-audit-ok">未触发内置检查规则。请阅读内容后再确认导入。</p>
                )}
                <pre className="sn-skill-markdown-pre" style={{ maxHeight: 160 }}>
                  {importPreview.preview.markdown}
                </pre>
              </div>
            )}

            <div className="sn-skill-submodal-foot">
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                disabled={importBusy}
                onClick={() => void handleRunImportPreview()}
              >
                {importBusy ? "正在体检…" : "第一步：解析并体检"}
              </button>
              <button
                type="button"
                className="sn-btn sn-btn-primary sn-btn-sm"
                disabled={importBusy || !importPreview}
                onClick={() => void handleConfirmImport()}
              >
                确认导入
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
