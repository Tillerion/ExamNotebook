import {ReadingTable} from "../../ReadingTable"
import { useMemo, useState } from "react"
import { CopyMorphButton } from "../../motion"
import { SafePlainMathContent } from "../SafeMarkdownContent"
import type { DataTableRichBlock } from "./types"

function originLabel(origin: DataTableRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

function parseSortableNumber(raw: string): number {
  const cleaned = raw.replace(/[,，%\s¥￥$€]/g, "")
  const match = cleaned.match(/-?\d+(?:\.\d+)?/)
  if (!match) return Number.NaN
  return Number(match[0])
}

function escapeCsvCell(value: string): string {
  // Spreadsheet apps can interpret copied CSV fields as formulas.
  if (/^\s*[=+\-@]/.test(value) && !/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value)) {
    value = `'${value}`
  }
  if (/[",\r\n]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`
  }
  return value
}

export interface RichDataTableBlockProps {
  block: DataTableRichBlock
  citationsSlot?: React.ReactNode
}

export function RichDataTableBlock({
  block,
  citationsSlot,
}: RichDataTableBlockProps) {
  const [sortCol, setSortCol] = useState<number | null>(
    block.default_sort_col ?? null,
  )
  const [sortDir, setSortDir] = useState<"asc" | "desc">(
    block.default_sort_dir ?? "asc",
  )
  const [copiedCsv, setCopiedCsv] = useState(false)

  const sortedRows = useMemo(() => {
    if (sortCol === null || sortCol < 0 || sortCol >= block.columns.length) {
      return block.rows
    }
    const col = block.columns[sortCol]
    const copy = [...block.rows]
    copy.sort((a, b) => {
      const va = a[sortCol] ?? ""
      const vb = b[sortCol] ?? ""
      let cmp = 0
      if (col.numeric) {
        const na = parseSortableNumber(va)
        const nb = parseSortableNumber(vb)
        if (Number.isFinite(na) && Number.isFinite(nb)) {
          cmp = na - nb
        } else if (Number.isFinite(na) !== Number.isFinite(nb)) {
          return Number.isFinite(na) ? -1 : 1
        } else {
          cmp = va.localeCompare(vb, "zh-CN")
        }
      } else {
        cmp = va.localeCompare(vb, "zh-CN", { numeric: true })
      }
      return sortDir === "asc" ? cmp : -cmp
    })
    return copy
  }, [block.columns, block.rows, sortCol, sortDir])

  const handleSortClick = (idx: number) => {
    if (sortCol === idx) {
      setSortDir((prev) => (prev === "asc" ? "desc" : "asc"))
    } else {
      setSortCol(idx)
      setSortDir("asc")
    }
  }

  const handleCopyCsv = async () => {
    const header = block.columns
      .map((c) => escapeCsvCell(c.unit ? `${c.label} (${c.unit})` : c.label))
      .join(",")
    const body = sortedRows
      .map((row) => row.map((cell) => escapeCsvCell(cell)).join(","))
      .join("\n")
    try {
      await navigator.clipboard.writeText(`${header}\n${body}`)
      setCopiedCsv(true)
      window.setTimeout(() => setCopiedCsv(false), 1800)
    } catch {
      // ignore clipboard restrictions
    }
  }

  return (
    <section
      className="sn-learning-block sn-rich-data-table"
      data-rich-kind="data_table"
      aria-label={`数据表：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${
              block.data_origin === "example" ? "example" : "course"
            }`}
          >
            {originLabel(block.data_origin)}
          </span>
          <span className="sn-learning-type-tag">可排序数据表</span>
        </div>
        <CopyMorphButton
          className="sn-rich-action-btn"
          label="复制 CSV"
          copiedLabel="已复制 CSV"
          copied={copiedCsv}
          onCopy={handleCopyCsv}
        />
      </div>

      <ReadingTable>
        <table className="sn-rich-sortable-table">
          <thead>
            <tr>
              {block.columns.map((col, idx) => {
                const isSorted = sortCol === idx
                const indicator = isSorted ? (sortDir === "asc" ? " ↑" : " ↓") : " ↕"
                return (
                  <th
                    key={`th-${idx}`}
                    style={{ textAlign: col.align }}
                    aria-sort={
                      isSorted
                        ? sortDir === "asc"
                          ? "ascending"
                          : "descending"
                        : "none"
                    }
                  >
                    <button
                      type="button"
                      className={`sn-rich-sort-btn${isSorted ? " is-sorted" : ""}`}
                      onClick={() => handleSortClick(idx)}
                    >
                      <span>
                        {col.label}
                        {col.unit ? ` (${col.unit})` : ""}
                      </span>
                      <span className="sn-rich-sort-arrow" aria-hidden="true">
                        {indicator}
                      </span>
                    </button>
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody>
            {sortedRows.map((row, rIdx) => (
              <tr key={`tr-${rIdx}`}>
                {row.map((cell, cIdx) => {
                  const col = block.columns[cIdx]
                  return (
                    <td
                      key={`td-${rIdx}-${cIdx}`}
                      style={{ textAlign: col?.align ?? "left" }}
                      className={col?.numeric ? "sn-mono" : undefined}
                    >
                      <SafePlainMathContent content={cell} />
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </ReadingTable>

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
      {citationsSlot}
    </section>
  )
}
