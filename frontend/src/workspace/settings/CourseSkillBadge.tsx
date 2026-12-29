import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  getNotebookSkills,
  listSkills,
  SKILLS_CHANGED_EVENT,
  updateNotebookSkills,
  type NotebookSkillBinding,
  type SkillItem,
} from "./skillsApi"
import "./skills.css"

export interface CourseSkillBadgeProps {
  notebookId: string
  notebookTitle: string
  disabled?: boolean
}

export function CourseSkillBadge({
  notebookId,
  notebookTitle,
  disabled = false,
}: CourseSkillBadgeProps) {
  const [open, setOpen] = useState(false)
  const [skills, setSkills] = useState<SkillItem[]>([])
  const [binding, setBinding] = useState<NotebookSkillBinding | null>(null)
  const [saving, setSaving] = useState(false)
  const wrapRef = useRef<HTMLDivElement>(null)

  const loadAll = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const [all, b] = await Promise.all([
          listSkills(signal),
          getNotebookSkills(notebookId, signal),
        ])
        setSkills(all)
        setBinding(b)
      } catch {
        // Non-blocking
      }
    },
    [notebookId],
  )

  useEffect(() => {
    setOpen(false)
    const controller = new AbortController()
    void loadAll(controller.signal)
    const onChanged = () => void loadAll()
    window.addEventListener(SKILLS_CHANGED_EVENT, onChanged)
    return () => {
      controller.abort()
      window.removeEventListener(SKILLS_CHANGED_EVENT, onChanged)
    }
  }, [loadAll, notebookTitle])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false)
    }
    document.addEventListener("mousedown", onDown)
    document.addEventListener("keydown", onKey)
    return () => {
      document.removeEventListener("mousedown", onDown)
      document.removeEventListener("keydown", onKey)
    }
  }, [open])

  const skillById = useMemo(() => {
    const map = new Map<string, SkillItem>()
    for (const s of skills) map.set(s.id, s)
    return map
  }, [skills])

  const disciplineSkills = useMemo(
    () => skills.filter((s) => s.category === "discipline"),
    [skills],
  )
  const extraSkillChoices = useMemo(
    () =>
      skills.filter(
        (s) => s.category !== "discipline" && s.id !== "builtin:task-workbench-core",
      ),
    [skills],
  )

  const primarySkill = binding?.primary_skill_id
    ? skillById.get(binding.primary_skill_id) ?? null
    : null
  const secondarySkill = binding?.secondary_skill_id
    ? skillById.get(binding.secondary_skill_id) ?? null
    : null

  const badgeLabel = useMemo(() => {
    if (!binding) return "学科…"
    if (!binding.discipline_enabled || !primarySkill) {
      const extraCnt = binding.extra_skill_ids.length
      return extraCnt > 0 ? `通用 · +${extraCnt} 技能` : "通用（未启用学科）"
    }
    const base = secondarySkill
      ? `${primarySkill.icon} ${primarySkill.name} + ${secondarySkill.name.replace(/与.*$/, "")}`
      : `${primarySkill.icon} ${primarySkill.name}`
    return binding.extra_skill_ids.length > 0
      ? `${base} · +${binding.extra_skill_ids.length}`
      : base
  }, [binding, primarySkill, secondarySkill])

  async function applyPatch(patch: Parameters<typeof updateNotebookSkills>[1]) {
    if (saving) return
    setSaving(true)
    try {
      const updated = await updateNotebookSkills(notebookId, patch)
      setBinding(updated)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="sn-course-skill-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`sn-course-skill-pill${binding?.discipline_enabled && primarySkill ? " is-active" : ""}`}
        data-testid="course-skill-badge"
        disabled={disabled}
        title={[badgeLabel, binding?.auto_matched_reason || "配置本课程学科思维与常驻 Skill"].join(" · ")}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span>{badgeLabel}</span>
      </button>

      {open && binding && (
        <div
          className="sn-course-skill-popover"
          role="dialog"
          aria-label="课程技能配置"
          data-testid="course-skill-popover"
        >
          <div className="sn-course-skill-pop-head">
            <strong>本课程学科与技能</strong>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              disabled={saving}
              onClick={() => void applyPatch({ reset_auto: true })}
              title="按当前课程名重新自动识别匹配"
            >
              自动识别
            </button>
          </div>

          {binding.auto_matched_reason && (
            <p className="sn-course-skill-reason">
              {binding.user_overridden ? "已手动锁定 · " : "自动规则："}
              {binding.auto_matched_reason}
            </p>
          )}

          <label className="sn-course-skill-switch">
            <span>启用本课程学科 Skill（对对话与 Forge 出题生效）</span>
            <SettingSwitch
              testId="course-skill-enable-toggle"
              checked={binding.discipline_enabled}
              disabled={saving}
              onChange={(e) => {
                const enabled = e.target.checked
                void applyPatch({
                  discipline_enabled: enabled,
                  ...(enabled && !binding.primary_skill_id && disciplineSkills[0]
                    ? { primary_skill_id: disciplineSkills[0].id }
                    : {}),
                })
              }}
            />
          </label>

          {binding.discipline_enabled && (() => {
            const primaryOpts: SelectDropdownOption<string>[] = [
              { value: "", label: "不指定" },
              ...disciplineSkills.map((s) => ({
                value: s.id,
                label: `${s.icon ? `${s.icon} ` : ""}${s.name}`,
              })),
            ]
            const secondaryOpts: SelectDropdownOption<string>[] = [
              { value: "", label: "无（单学科）" },
              ...disciplineSkills
                .filter((s) => s.id !== binding.primary_skill_id)
                .map((s) => ({
                  value: s.id,
                  label: `${s.icon ? `${s.icon} ` : ""}${s.name}`,
                })),
            ]
            return (
              <div className="sn-course-skill-selects">
                <div className="sn-skill-field">
                  <span>主学科</span>
                  <SelectDropdown<string>
                    ariaLabel="主学科"
                    triggerTestId="course-skill-primary-select"
                    size="compact"
                    width="full"
                    options={primaryOpts}
                    value={binding.primary_skill_id ?? ""}
                    disabled={saving}
                    onChange={(val) =>
                      void applyPatch({
                        discipline_enabled: true,
                        primary_skill_id: val || null,
                      })
                    }
                  />
                </div>

                <div className="sn-skill-field">
                  <span>辅学科（交叉课程可选）</span>
                  <SelectDropdown<string>
                    ariaLabel="辅学科"
                    triggerTestId="course-skill-secondary-select"
                    size="compact"
                    width="full"
                    options={secondaryOpts}
                    value={binding.secondary_skill_id ?? ""}
                    disabled={saving}
                    onChange={(val) =>
                      void applyPatch({
                        secondary_skill_id: val || null,
                      })
                    }
                  />
                </div>
              </div>
            )
          })()}

          {extraSkillChoices.length > 0 && (
            <div className="sn-course-skill-extras">
              <span className="sn-course-skill-subhead">
                本课常驻增效 Skill（默认全关，最多选 2 个）
              </span>
              <div className="sn-course-skill-extra-list">
                {extraSkillChoices.map((s) => {
                  const checked = binding.extra_skill_ids.includes(s.id)
                  return (
                    <label key={s.id} className="sn-course-skill-extra-item">
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={saving || (!checked && binding.extra_skill_ids.length >= 2)}
                        onChange={() => {
                          const next = checked
                            ? binding.extra_skill_ids.filter((x) => x !== s.id)
                            : [...binding.extra_skill_ids, s.id]
                          void applyPatch({ extra_skill_ids: next })
                        }}
                      />
                      <span>
                        {s.icon} {s.name}
                      </span>
                    </label>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
