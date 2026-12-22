import { Choice } from "./../Choice"
import { useMemo, useState } from "react"
import { SlidersHorizontal } from "lucide-react"
import { Button } from "../../components/ui/button"
import { TagPicker, type TagPickerOption } from "../motion"
import type { MistakeFilterGroup, MistakeFilters, MistakePage } from "./forgeApi"

const FILTER_GROUPS: [MistakeFilterGroup, string][] = [
  ["origins", "收录状态"], ["reasons", "错因"], ["tags", "标签"], ["types", "题型"],
  ["topics", "知识板块"], ["exams", "来源试卷"],
]
const TYPES: Record<string, string> = {
  single_choice: "单选", multiple_choice: "多选", true_false: "判断", fill_blank: "填空", short_answer: "简答", review_only: "仅复习",
}

const TOKEN_SEP = "::"

export function hasMistakeFilters(value: MistakeFilters) {
  return Boolean(value.search?.trim()) || FILTER_GROUPS.some(([key]) => value[key]?.length)
    || value.retryable !== undefined || value.practised !== undefined
}

export function MistakeFilterBar({
  value, facets, total, onChange,
}: {
  value: MistakeFilters
  facets: MistakePage["facets"]
  total?: number
  onChange: (value: MistakeFilters) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const [category, setCategory] = useState<MistakeFilterGroup | "practice">("origins")
  const groups = useMemo(
    () =>
      FILTER_GROUPS.map(([key, title]) => ({
        key,
        title,
        options:
          key === "origins"
            ? [
                { value: "wrong", label: "做错过" },
                { value: "good", label: "主动收录" },
              ]
            : (facets[key] ?? []).map((option) =>
                key === "types" ? { ...option, label: TYPES[option.value] ?? option.label } : option,
              ),
      })),
    [facets],
  )
  const activeGroup = groups.find((group) => group.key === category)
  const categories = [...FILTER_GROUPS, ["practice", "重做状态"] as const]

  function toggle(key: MistakeFilterGroup, item: string) {
    const current = value[key] ?? []
    onChange({
      ...value,
      [key]: current.includes(item)
        ? current.filter((selected) => selected !== item)
        : [...current, item],
    })
  }

  // Unified PowerSearch-style facet tokens for TagPicker
  const tokenOptions: TagPickerOption[] = useMemo(() => {
    const opts: TagPickerOption[] = []
    for (const grp of groups) {
      for (const opt of grp.options) {
        opts.push({
          value: `${grp.key}${TOKEN_SEP}${opt.value}`,
          label: opt.label,
          group: grp.title,
        })
      }
    }
    opts.push(
      { value: `retryable${TOKEN_SEP}true`, label: "可重做", group: "练习方式" },
      { value: `retryable${TOKEN_SEP}false`, label: "仅复习", group: "练习方式" },
      { value: `practised${TOKEN_SEP}true`, label: "已重刷答对", group: "重做状态" },
      { value: `practised${TOKEN_SEP}false`, label: "尚未重刷答对", group: "重做状态" },
    )
    return opts
  }, [groups])

  const selectedTokens = useMemo(() => {
    const tokens: string[] = []
    for (const grp of groups) {
      for (const item of value[grp.key] ?? []) {
        tokens.push(`${grp.key}${TOKEN_SEP}${item}`)
      }
    }
    if (value.retryable !== undefined) tokens.push(`retryable${TOKEN_SEP}${String(value.retryable)}`)
    if (value.practised !== undefined) tokens.push(`practised${TOKEN_SEP}${String(value.practised)}`)
    return tokens
  }, [groups, value])

  const handleTokensChange = (nextTokens: string[]) => {
    const next: MistakeFilters = {
      search: value.search,
      sort: value.sort,
    }
    for (const token of nextTokens) {
      const idx = token.indexOf(TOKEN_SEP)
      if (idx <= 0) continue
      const key = token.slice(0, idx)
      const val = token.slice(idx + TOKEN_SEP.length)
      if (key === "retryable") {
        next.retryable = val === "true"
      } else if (key === "practised") {
        next.practised = val === "true"
      } else if (FILTER_GROUPS.some(([gKey]) => gKey === key)) {
        const gKey = key as MistakeFilterGroup
        const prevList = next[gKey] ?? []
        if (!prevList.includes(val)) next[gKey] = [...prevList, val]
      }
    }
    onChange(next)
  }

  return (
    <section className="sn-mistake-filterbar" aria-label="题目搜索与筛选">
      <div className="sn-collection-controls">
        <input
          className="sn-forge-input sn-collection-search"
          type="search"
          aria-label="搜索题目或标签"
          maxLength={240}
          placeholder="搜索题干或标签"
          value={value.search ?? ""}
          onChange={(event) => onChange({ ...value, search: event.target.value })}
        />
        <Button type="button" size="sm" variant="outline" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          <SlidersHorizontal size={14} /> 分类浏览
        </Button>
        <Choice
          aria-label="题目排序"
          className="sn-forge-select sn-forge-select-sm"
          value={value.sort ?? "recent"}
          onChange={(event) => onChange({ ...value, sort: event.target.value as MistakeFilters["sort"] })}
        >
          <option value="recent">最近收录或更新</option>
          <option value="wrong">最多错次</option>
        </Choice>
        {total !== undefined && <span className="sn-collection-count" role="status">共 {total} 题</span>}
        {hasMistakeFilters(value) && (
          <Button type="button" size="sm" variant="ghost" onClick={() => onChange({ sort: value.sort })}>
            清空条件
          </Button>
        )}
      </div>

      {/* Unified TagPicker / PowerSearch quick filter */}
      <TagPicker
        ariaLabel="快捷筛选条件"
        placeholder="按错因、标签、题型或板块组合筛选…"
        selected={selectedTokens}
        options={tokenOptions}
        onChange={handleTokensChange}
        emptyText="暂无更多可选筛选条件"
      />

      {expanded && (
        <section
          className="sn-mistake-filter-options"
          aria-label="筛选条件"
          onKeyDown={(event) => {
            if (event.key === "Escape") setExpanded(false)
          }}
        >
          <nav className="sn-mistake-filter-categories" aria-label="筛选分类">
            {categories.map(([key, title]) => (
              <button
                type="button"
                key={key}
                aria-pressed={key === category}
                onClick={() => setCategory(key)}
              >
                {title}
              </button>
            ))}
          </nav>
          <Choice
            className="sn-forge-select sn-mistake-filter-category-select"
            aria-label="筛选分类"
            value={category}
            onChange={(event) => setCategory(event.target.value as typeof category)}
          >
            {categories.map(([key, title]) => (
              <option value={key} key={key}>
                {title}
              </option>
            ))}
          </Choice>
          <div className="sn-mistake-filter-values">
            {activeGroup ? (
              <fieldset>
                <legend>{activeGroup.title}</legend>
                <div className="sn-mistake-chips">
                  {activeGroup.options.map((option) => (
                    <label key={option.value} className="sn-mistake-chip">
                      <input
                        type="checkbox"
                        checked={value[activeGroup.key]?.includes(option.value) ?? false}
                        onChange={() => toggle(activeGroup.key, option.value)}
                      />{" "}
                      {option.label}
                    </label>
                  ))}
                </div>
                {!activeGroup.options.length && <span className="sn-collection-count">暂无可选条件</span>}
              </fieldset>
            ) : (
              <div className="sn-collection-controls">
                <Choice
                  className="sn-forge-select sn-forge-select-sm"
                  aria-label="可重做状态"
                  value={String(value.retryable ?? "")}
                  onChange={(event) =>
                    onChange({
                      ...value,
                      retryable: event.target.value ? event.target.value === "true" : undefined,
                    })
                  }
                >
                  <option value="">所有练习方式</option>
                  <option value="true">可重做</option>
                  <option value="false">仅复习</option>
                </Choice>
                <Choice
                  className="sn-forge-select sn-forge-select-sm"
                  aria-label="重做状态"
                  value={String(value.practised ?? "")}
                  onChange={(event) =>
                    onChange({
                      ...value,
                      practised: event.target.value ? event.target.value === "true" : undefined,
                    })
                  }
                >
                  <option value="">所有重做状态</option>
                  <option value="true">已重刷答对</option>
                  <option value="false">尚未重刷答对</option>
                </Choice>
              </div>
            )}
          </div>
        </section>
      )}
    </section>
  )
}
