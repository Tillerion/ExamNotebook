import { documentPinch } from "../documentPinch"
import { Choice } from "./../Choice"
import { WorkspaceLink } from "../../cloud/Media"
import { useEffect, useRef, useState } from "react"
import { IconDownload, IconMore, SourceKindIcon } from "../icons"
import { useWorkspaceScale } from "../workspaceScaleContext"
import {
  DEFAULT_COL_PAGE_SIZE,
  DEFAULT_ROW_PAGE_SIZE,
  columnIndexToName,
} from "./formatters"
import {
  describeError,
  fetchSourceCells,
  fetchSourceSheets,
} from "./sourcesApi"
import type { CellValue, CitationNavigationTarget, SheetInfo } from "./types"

export interface SpreadsheetViewerProps {
  notebookId: string
  sourceId: string
  filename: string
  downloadUrl: string
  citationNavigation?: CitationNavigationTarget | null
}

function formatCell(value: CellValue): string {
  if (value === null || value === undefined) return ""
  if (typeof value === "boolean") return value ? "TRUE" : "FALSE"
  return String(value)
}

export function SpreadsheetViewer({
  notebookId,
  sourceId,
  filename,
  downloadUrl,
  citationNavigation,
}: SpreadsheetViewerProps) {
  const toolbarRef = useRef<HTMLDivElement | null>(null)
  const menuWrapRef = useRef<HTMLDivElement | null>(null)
  const lastHandledNavRef = useRef<number | null>(null)

  const [sheets, setSheets] = useState<SheetInfo[]>([])
  const [sheetIndex, setSheetIndex] = useState(0)
  const [rowOffset, setRowOffset] = useState(0)
  const [columnOffset, setColumnOffset] = useState(0)
  const [citedRowRange, setCitedRowRange] = useState<{
    sheetIndex: number
    start: number
    end: number
  } | null>(null)

  const [rows, setRows] = useState<CellValue[][]>([])
  const [hasMoreRows, setHasMoreRows] = useState(false)
  const [hasMoreColumns, setHasMoreColumns] = useState(false)

  const [loadingSheets, setLoadingSheets] = useState(true)
  const [loadingCells, setLoadingCells] = useState(false)
  const [sheetsError, setSheetsError] = useState<string | null>(null)
  const [cellsError, setCellsError] = useState<string | null>(null)
  const [sheetAttempt, setSheetAttempt] = useState(0)
  const [cellAttempt, setCellAttempt] = useState(0)
  const [toolbarWidth, setToolbarWidth] = useState(840)
  const [moreOpen, setMoreOpen] = useState(false)
  const uiScale = useWorkspaceScale()

  useEffect(() => {
    const el = toolbarRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const updateWidth = () => {
      const next = el.clientWidth
      if (next > 0) setToolbarWidth(next)
    }
    updateWidth()
    const observer = new ResizeObserver(updateWidth)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!moreOpen) return
    const handleOutside = (event: MouseEvent) => {
      if (
        menuWrapRef.current &&
        !menuWrapRef.current.contains(event.target as Node)
      ) {
        setMoreOpen(false)
      }
    }
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreOpen(false)
    }
    document.addEventListener("mousedown", handleOutside)
    document.addEventListener("keydown", handleEsc)
    return () => {
      document.removeEventListener("mousedown", handleOutside)
      document.removeEventListener("keydown", handleEsc)
    }
  }, [moreOpen])

  useEffect(() => {
    const controller = new AbortController()
    setSheets([])
    setSheetIndex(0)
    setRowOffset(0)
    setColumnOffset(0)
    setRows([])
    setHasMoreRows(false)
    setHasMoreColumns(false)
    setSheetsError(null)
    setCellsError(null)
    setLoadingSheets(true)

    void fetchSourceSheets(notebookId, sourceId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        setSheets(data.sheets)
        setSheetIndex(0)
        setLoadingSheets(false)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setLoadingSheets(false)
        setSheetsError(describeError(error, "读取工作表目录失败。"))
      })

    return () => controller.abort()
  }, [notebookId, sourceId, sheetAttempt])

  useEffect(() => {
    if (!citationNavigation || loadingSheets || sheets.length === 0) return
    if (
      citationNavigation.sourceId !== sourceId ||
      citationNavigation.navigationId === lastHandledNavRef.current ||
      citationNavigation.locator.kind !== "spreadsheet"
    ) {
      return
    }
    lastHandledNavRef.current = citationNavigation.navigationId
    const loc = citationNavigation.locator
    let targetIdx = sheets.findIndex((s) => s.name === loc.sheet)
    if (
      targetIdx < 0 &&
      typeof loc.sheet_index === "number" &&
      loc.sheet_index >= 0 &&
      loc.sheet_index < sheets.length
    ) {
      targetIdx = loc.sheet_index
    }
    if (targetIdx < 0) targetIdx = 0
    const targetRowOffset =
      Math.floor(Math.max(0, loc.row_start - 1) / DEFAULT_ROW_PAGE_SIZE) *
      DEFAULT_ROW_PAGE_SIZE
    setSheetIndex(targetIdx)
    setRowOffset(targetRowOffset)
    setColumnOffset(0)
    setCitedRowRange({
      sheetIndex: targetIdx,
      start: loc.row_start,
      end: loc.row_end,
    })
  }, [citationNavigation, loadingSheets, sheets, sourceId])

  useEffect(() => {
    if (loadingSheets || sheetsError || sheets.length === 0) return
    const controller = new AbortController()
    setLoadingCells(true)
    setCellsError(null)

    void fetchSourceCells(
      notebookId,
      sourceId,
      {
        sheet: sheetIndex,
        row: rowOffset,
        column: columnOffset,
        rows: DEFAULT_ROW_PAGE_SIZE,
        columns: DEFAULT_COL_PAGE_SIZE,
      },
      controller.signal,
    )
      .then((data) => {
        if (controller.signal.aborted) return
        setRows(data.rows)
        setHasMoreRows(Boolean(data.has_more_rows))
        setHasMoreColumns(Boolean(data.has_more_columns))
        setLoadingCells(false)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setRows([])
        setLoadingCells(false)
        setCellsError(describeError(error, "读取单元格数据失败。"))
      })

    return () => controller.abort()
  }, [
    notebookId,
    sourceId,
    sheets,
    loadingSheets,
    sheetsError,
    sheetIndex,
    rowOffset,
    columnOffset,
    cellAttempt,
  ])

  const maxVisibleCols = rows.reduce(
    (max, currentRow) => Math.max(max, currentRow.length),
    0,
  )
  const colCount = Math.max(maxVisibleCols, 1)
  const rowStartDisplay = rowOffset + 1
  const rowEndDisplay = rowOffset + rows.length
  const colStartName = columnIndexToName(columnOffset)
  const colEndName = columnIndexToName(columnOffset + colCount - 1)

  const effectiveToolbarWidth = toolbarWidth / uiScale
  const isCompactTier = effectiveToolbarWidth < 760
  const isNarrowTier = effectiveToolbarWidth < 540

  return (
    <div className="sn-reader-sheet">
      <div
        ref={toolbarRef}
        className="sn-reader-toolbar"
        role="toolbar"
        aria-label="表格导航控制"
      >
        <div className="sn-reader-file-meta">
          <SourceKindIcon kind="spreadsheet" size={16} />
          <h2 className="sn-reader-filename" title={filename}>
            {filename}
          </h2>
        </div>

        <div className="sn-reader-toolbar-group">
          {sheets.length > 0 && (
            <>
              <label className="sn-reader-sheet-label">
                {!isNarrowTier && <span>工作表</span>}
                <Choice
                  className="sn-reader-select"
                  aria-label="选择工作表"
                  value={String(sheetIndex)}
                  onChange={(e) => {
                    setSheetIndex(Number(e.target.value))
                    setRowOffset(0)
                    setColumnOffset(0)
                  }}
                >
                  {sheets.map((sheet, idx) => (
                    <option key={`${idx}-${sheet.name}`} value={String(idx)}>
                      {sheet.name}
                    </option>
                  ))}
                </Choice>
              </label>

              <button
                type="button"
                className="sn-reader-btn"
                disabled={loadingCells || rowOffset === 0}
                onClick={() =>
                  setRowOffset((prev) =>
                    Math.max(0, prev - DEFAULT_ROW_PAGE_SIZE),
                  )
                }
              >
                上一页行
              </button>
              {!isNarrowTier && (
                <span className="sn-reader-range-label sn-mono">
                  {rows.length > 0
                    ? `${rowStartDisplay}–${rowEndDisplay} 行`
                    : `${rowStartDisplay} 行起`}
                </span>
              )}
              <button
                type="button"
                className="sn-reader-btn"
                disabled={loadingCells || !hasMoreRows}
                onClick={() =>
                  setRowOffset((prev) => prev + DEFAULT_ROW_PAGE_SIZE)
                }
              >
                下一页行
              </button>
            </>
          )}

          {!isCompactTier && sheets.length > 0 && (
            <>
              {rowOffset > 0 && (
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={loadingCells}
                  onClick={() => setRowOffset(0)}
                >
                  首行
                </button>
              )}
              <button
                type="button"
                className="sn-reader-btn"
                disabled={loadingCells || columnOffset === 0}
                onClick={() =>
                  setColumnOffset((prev) =>
                    Math.max(0, prev - DEFAULT_COL_PAGE_SIZE),
                  )
                }
              >
                上一组列
              </button>
              <span className="sn-reader-range-label sn-mono">
                {maxVisibleCols > 0
                  ? `${colStartName}–${colEndName} 列`
                  : `${colStartName} 列起`}
              </span>
              <button
                type="button"
                className="sn-reader-btn"
                disabled={loadingCells || !hasMoreColumns}
                onClick={() =>
                  setColumnOffset((prev) => prev + DEFAULT_COL_PAGE_SIZE)
                }
              >
                下一组列
              </button>
              {columnOffset > 0 && (
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={loadingCells}
                  onClick={() => setColumnOffset(0)}
                >
                  首列
                </button>
              )}
            </>
          )}

          {!isCompactTier && (
            <WorkspaceLink
              className="sn-reader-btn sn-reader-link-btn"
              href={downloadUrl}
              download={filename}
            >
              <IconDownload size={14} />
              <span>下载原件</span>
            </WorkspaceLink>
          )}

          {isCompactTier && (
            <div className="sn-reader-more-wrap" ref={menuWrapRef}>
              <button
                type="button"
                className="sn-reader-btn sn-reader-more-btn"
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                aria-label="更多表格操作"
                onClick={() => setMoreOpen((open) => !open)}
              >
                <IconMore size={15} />
                {!isNarrowTier && <span>更多</span>}
              </button>
              {moreOpen && (
                <div className="sn-reader-more-menu" role="menu" aria-label="表格更多操作">
                  {sheets.length > 0 && (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-reader-menu-item"
                        disabled={loadingCells || rowOffset === 0}
                        onClick={() => {
                          setRowOffset(0)
                          setMoreOpen(false)
                        }}
                      >
                        <span>回到首行</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-reader-menu-item"
                        disabled={loadingCells || columnOffset === 0}
                        onClick={() => {
                          setColumnOffset((prev) =>
                            Math.max(0, prev - DEFAULT_COL_PAGE_SIZE),
                          )
                          setMoreOpen(false)
                        }}
                      >
                        <span>上一组列</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-reader-menu-item"
                        disabled={loadingCells || !hasMoreColumns}
                        onClick={() => {
                          setColumnOffset((prev) => prev + DEFAULT_COL_PAGE_SIZE)
                          setMoreOpen(false)
                        }}
                      >
                        <span>下一组列</span>
                      </button>
                      {columnOffset > 0 && (
                        <button
                          type="button"
                          role="menuitem"
                          className="sn-reader-menu-item"
                          disabled={loadingCells}
                          onClick={() => {
                            setColumnOffset(0)
                            setMoreOpen(false)
                          }}
                        >
                          <span>回到首列</span>
                        </button>
                      )}
                    </>
                  )}
                  <WorkspaceLink
                    role="menuitem"
                    className="sn-reader-menu-item"
                    href={downloadUrl}
                    download={filename}
                    onClick={() => setMoreOpen(false)}
                  >
                    <IconDownload size={14} />
                    <span>下载原件</span>
                  </WorkspaceLink>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {loadingSheets ? (
        <div className="sn-reader-state" role="status">
          正在读取工作表列表…
        </div>
      ) : sheetsError ? (
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p>{sheetsError}</p>
          <div className="sn-reader-actions">
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setSheetAttempt((n) => n + 1)}
            >
              重试
            </button>
            <WorkspaceLink
              className="sn-reader-btn sn-reader-link-btn"
              href={downloadUrl}
              download={filename}
            >
              下载原件
            </WorkspaceLink>
          </div>
        </div>
      ) : sheets.length === 0 ? (
        <div className="sn-reader-state">
          <p>该工作簿没有可显示的可见工作表。</p>
        </div>
      ) : cellsError ? (
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p>{cellsError}</p>
          <div className="sn-reader-actions">
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setCellAttempt((n) => n + 1)}
            >
              重试
            </button>
            <WorkspaceLink
              className="sn-reader-btn sn-reader-link-btn"
              href={downloadUrl}
              download={filename}
            >
              下载原件
            </WorkspaceLink>
          </div>
        </div>
      ) : loadingCells ? (
        <div className="sn-reader-state" role="status">
          正在读取单元格范围…
        </div>
      ) : rows.length === 0 ? (
        <div className="sn-reader-state">
          <p>当前范围没有数据。</p>
        </div>
      ) : (
        <div
          ref={documentPinch} className="sn-reader-table-wrap"
          role="region"
          aria-label={`${sheets[sheetIndex]?.name ?? "表格"} 数据预览`}
          tabIndex={0}
        >
          <table className="sn-reader-table">
            <thead>
              <tr>
                <th scope="col" className="sn-reader-corner-cell">
                  #
                </th>
                {Array.from({ length: maxVisibleCols }, (_, cIdx) => (
                  <th key={cIdx} scope="col">
                    {columnIndexToName(columnOffset + cIdx)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((rowData, rIdx) => {
                const rowNum1Based = rowOffset + rIdx + 1
                const isCited =
                  citedRowRange !== null &&
                  citedRowRange.sheetIndex === sheetIndex &&
                  rowNum1Based >= citedRowRange.start &&
                  rowNum1Based <= citedRowRange.end
                return (
                <tr
                  key={rowOffset + rIdx}
                  className={isCited ? "sn-reader-row-cited" : undefined}
                  data-cited={isCited ? "true" : undefined}
                >
                  <th scope="row" className="sn-reader-row-num">
                    {rowNum1Based}
                  </th>
                  {Array.from({ length: maxVisibleCols }, (_, cIdx) => {
                    const value = cIdx < rowData.length ? rowData[cIdx] : null
                    const isNum = typeof value === "number"
                    return (
                      <td
                        key={cIdx}
                        className={isNum ? "sn-reader-num-cell" : undefined}
                      >
                        {formatCell(value)}
                      </td>
                    )
                  })}
                </tr>
              )})}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
