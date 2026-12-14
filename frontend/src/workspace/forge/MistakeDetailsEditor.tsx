import { useEffect, useMemo, useState } from "react"
import { TagPicker, type TagPickerOption } from "../motion"
import { listMistakeTagHistory, type MistakeEditableFields } from "./forgeApi"

const PRESET_REASONS = [
  "概念不清", "审题遗漏", "条件误读", "公式误用", "推理失误", "方法不当", "计算错误",
  "单位有误", "符号误用", "读图失误", "粗心大意", "时间不足", "知识遗忘",
]

export function MistakeDetailsEditor({
  notebookId, value, disabled, showReasons, onChange,
}: {
  notebookId: string
  value: MistakeEditableFields
  disabled: boolean
  showReasons: boolean
  onChange: (next: MistakeEditableFields) => void
}) {
  const [tagSearch, setTagSearch] = useState("")
  const [historyLoaded, setHistoryLoaded] = useState(false)
  const [allTags, setAllTags] = useState(false)
  const [history, setHistory] = useState<{ tags: string[]; has_more: boolean }>()
  const [offset, setOffset] = useState(0)
  const [error, setError] = useState("")

  useEffect(() => {
    if (!historyLoaded) return
    const controller = new AbortController()
    setError("")
    void listMistakeTagHistory(notebookId, allTags ? 60 : 25, tagSearch, offset, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setHistory(result)
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("无法读取历史标签")
      })
    return () => controller.abort()
  }, [notebookId, historyLoaded, allTags, tagSearch, offset])

  const reasonOptions: TagPickerOption[] = useMemo(
    () =>
      PRESET_REASONS.map((reason) => ({
        value: reason,
        label: reason,
        group: "常见错因",
      })),
    [],
  )

  const tagOptions: TagPickerOption[] = useMemo(
    () =>
      (history?.tags ?? []).map((tag) => ({
        value: tag,
        label: tag,
        group: "本课历史标签",
      })),
    [history?.tags],
  )

  return (
    <fieldset className="sn-mistake-fields" disabled={disabled} aria-label="题目笔记">
      {showReasons && (
        <div className="sn-forge-field">
          <span>错因{value.reasons.length ? ` · ${value.reasons.length}` : ""}</span>
          <TagPicker
            allowCustom
            maxItems={16}
            maxTagLength={40}
            disabled={disabled}
            ariaLabel="错因"
            placeholder="选择常见错因，或输入自定义错因按 Enter…"
            selected={value.reasons}
            options={reasonOptions}
            onChange={(reasons) => onChange({ ...value, reasons })}
          />
        </div>
      )}
      <label className="sn-forge-field">
        <span>易错提醒</span>
        <textarea
          className="sn-forge-textarea"
          rows={2}
          maxLength={2000}
          placeholder="补充你的错因笔记或易错提醒…"
          value={value.user_note}
          onChange={(event) => onChange({ ...value, user_note: event.target.value })}
        />
      </label>
      <div
        className="sn-forge-field"
        onFocus={() => {
          if (!historyLoaded) setHistoryLoaded(true)
        }}
      >
        <span>标签{value.tags.length ? ` · ${value.tags.length}/12` : ""}</span>
        <TagPicker
          allowCustom
          maxItems={12}
          maxTagLength={30}
          disabled={disabled}
          ariaLabel="添加标签"
          placeholder="选择历史标签或输入后按 Enter 添加…"
          selected={value.tags}
          options={tagOptions}
          onQueryChange={(q) => {
            if (!historyLoaded) setHistoryLoaded(true)
            setTagSearch(q)
            setOffset(0)
          }}
          onChange={(tags) => onChange({ ...value, tags })}
          emptyText={error || (!history && historyLoaded ? "正在读取历史标签…" : "输入新标签后按 Enter 添加")}
          footer={
            history && (history.has_more || offset > 0) ? (
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 6,
                  padding: "4px 6px 2px",
                  borderTop: "1px solid var(--sn-border)",
                  marginTop: 4,
                }}
              >
                {!allTags && history.has_more && (
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onMouseDown={(e) => {
                      e.preventDefault()
                      setAllTags(true)
                    }}
                  >
                    展开更多历史标签
                  </button>
                )}
                {allTags && offset > 0 && (
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onMouseDown={(e) => {
                      e.preventDefault()
                      setOffset(Math.max(0, offset - 60))
                    }}
                  >
                    上一页
                  </button>
                )}
                {allTags && history.has_more && (
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onMouseDown={(e) => {
                      e.preventDefault()
                      setOffset(offset + 60)
                    }}
                  >
                    下一页
                  </button>
                )}
              </div>
            ) : undefined
          }
        />
      </div>
    </fieldset>
  )
}
