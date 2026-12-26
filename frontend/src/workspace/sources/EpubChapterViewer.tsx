import { documentPinch } from "../documentPinch"
import { useSwipePager } from "../useSwipePager"
import { Choice } from "./../Choice"
import { WorkspaceLink } from "../../cloud/Media"
import { useCallback, useEffect, useMemo, useState } from "react"
import { IconDownload, SourceKindIcon } from "../icons"
import { TideRingLoader } from "../motion"
import { formatFileSize } from "./formatters"
import { MarkdownViewer } from "./MarkdownViewer"
import {
  describeError,
  fetchSourceEpubChapters,
  type EpubBookResponse,
} from "./sourcesApi"
import type { CitationNavigationTarget } from "./types"

interface EpubChapterViewerProps {
  notebookId: string
  sourceId: string
  filename: string
  size: number
  downloadUrl: string
  citationNavigation?: CitationNavigationTarget | null
}

export function EpubChapterViewer({
  notebookId,
  sourceId,
  filename,
  size,
  downloadUrl,
  citationNavigation,
}: EpubChapterViewerProps) {
  const [book, setBook] = useState<EpubBookResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [chapterIndex, setChapterIndex] = useState(1)
  const [chapterDir, setChapterDir] = useState<"next" | "prev" | null>(null)
  const [tocOpen, setTocOpen] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 640 : true,
  )

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    fetchSourceEpubChapters(notebookId, sourceId, controller.signal)
      .then((data) => {
        setBook(data)
        setChapterIndex((prev) =>
          data.chapters.some((ch) => ch.index === prev)
            ? prev
            : (data.chapters[0]?.index ?? 1),
        )
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setError(describeError(err, "加载 EPUB 章节内容失败。"))
        setLoading(false)
      })
    return () => controller.abort()
  }, [notebookId, sourceId, attempt])

  useEffect(() => {
    if (!citationNavigation || !book) return
    const loc = citationNavigation.locator
    if (loc.kind === "docx" && loc.block_index >= 1) {
      const target = book.chapters.find((ch) => ch.index === loc.block_index)
      if (target) {
        setChapterIndex(target.index)
      }
    }
  }, [citationNavigation, book])

  const activeChapter = useMemo(() => {
    if (!book || book.chapters.length === 0) return null
    return (
      book.chapters.find((ch) => ch.index === chapterIndex) ?? book.chapters[0]
    )
  }, [book, chapterIndex])

  const activePos = useMemo(() => {
    if (!book || !activeChapter) return -1
    return book.chapters.findIndex((ch) => ch.index === activeChapter.index)
  }, [book, activeChapter])

  const goToChapterPos = useCallback(
    (nextPos: number) => {
      if (!book || nextPos < 0 || nextPos >= book.chapters.length) return
      const target = book.chapters[nextPos]
      if (!target) return
      setChapterDir(nextPos > activePos ? "next" : nextPos < activePos ? "prev" : null)
      setChapterIndex(target.index)
    },
    [book, activePos],
  )

  const epubSwipe = useSwipePager({
    enabled: Boolean(book && book.chapters.length > 1 && activeChapter),
    canPrev: activePos > 0,
    canNext: Boolean(book && activePos >= 0 && activePos < book.chapters.length - 1),
    allowMouseDrag: false,
    getDragTarget: (el) => el.querySelector<HTMLElement>(".sn-epub-chapter-body"),
    maxDragOffset: 100,
    dragFade: 0.14,
    onTurn: (delta) => {
      goToChapterPos(activePos + delta)
    },
  })

  const bindEpubScroll = useCallback(
    (node: HTMLDivElement | null) => {
      epubSwipe.ref(node)
      const cleanPinch = documentPinch(node)
      return () => {
        epubSwipe.ref(null)
        cleanPinch?.()
      }
    },
    [epubSwipe.ref],
  )

  return (
    <div className="sn-reader-doc-view" data-testid="epub-chapter-viewer">
      <div className="sn-reader-toolbar" role="toolbar" aria-label="EPUB 阅读工具栏">
        <div className="sn-reader-file-meta">
          <SourceKindIcon kind="document" size={16} />
          <h2 className="sn-reader-filename" title={book?.title || filename}>
            {book?.title || filename}
          </h2>
          {book?.author && (
            <span className="sn-reader-size" title={`作者：${book.author}`}>
              {book.author}
            </span>
          )}
          <span className="sn-reader-size sn-mono">{formatFileSize(size)}</span>
          {book && (
            <span className="sn-reader-size sn-mono">
              共 {book.chapter_count} 章
            </span>
          )}
        </div>
        <div className="sn-reader-toolbar-group">
          {book && book.chapters.length > 0 && (
            <>
              <button
                type="button"
                className={`sn-reader-btn${tocOpen ? " is-active" : ""}`}
                onClick={() => setTocOpen((v) => !v)}
              >
                目录
              </button>
              <button
                type="button"
                className="sn-reader-btn"
                disabled={activePos <= 0}
                onClick={() => goToChapterPos(activePos - 1)}
              >
                上一章
              </button>
              <Choice
                aria-label="选择 EPUB 章节"
                className="sn-reader-btn"
                style={{ maxWidth: 220 }}
                value={activeChapter?.index ?? 1}
                onChange={(e) => {
                  const nextIdx = Number(e.target.value)
                  const nextPos = book.chapters.findIndex((c) => c.index === nextIdx)
                  if (nextPos >= 0) goToChapterPos(nextPos)
                  else setChapterIndex(nextIdx)
                }}
              >
                {book.chapters.map((ch) => (
                  <option key={ch.index} value={ch.index}>
                    {ch.index}. {ch.title}
                  </option>
                ))}
              </Choice>
              <button
                type="button"
                className="sn-reader-btn"
                disabled={activePos < 0 || activePos >= book.chapters.length - 1}
                onClick={() => goToChapterPos(activePos + 1)}
              >
                下一章
              </button>
            </>
          )}
          <WorkspaceLink
            href={downloadUrl}
            download={filename}
            className="sn-reader-btn sn-reader-download"
            title="下载 EPUB 原件"
          >
            <IconDownload size={14} />
            <span>原件</span>
          </WorkspaceLink>
        </div>
      </div>

      {loading ? (
        <div className="sn-reader-state" role="status">
          <TideRingLoader size={18} label="正在解析 EPUB 章节目录" />
          <span>正在解析 EPUB 章节目录…</span>
        </div>
      ) : error ? (
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p>{error}</p>
          <button
            type="button"
            className="sn-reader-btn"
            onClick={() => setAttempt((n) => n + 1)}
          >
            重试
          </button>
        </div>
      ) : !book || book.chapters.length === 0 || !activeChapter ? (
        <div className="sn-reader-state">
          <p>该 EPUB 文件中未检测到可展示的文本章节，可下载原件阅读。</p>
        </div>
      ) : (
        <div
          style={{
            display: "flex",
            flex: "1 1 auto",
            minHeight: 0,
            overflow: "hidden",
          }}
        >
          {tocOpen && (
            <aside
              className="sn-epub-toc"
              aria-label="EPUB 章节目录"
              style={{
                width: 230,
                flexShrink: 0,
                borderRight: "1px solid var(--sn-border, #e5e7eb)",
                overflowY: "auto",
                background: "var(--sn-surface-subtle, #f9fafb)",
              }}
            >
              <div
                style={{
                  fontSize: 12,
                  fontWeight: 600,
                  color: "var(--sn-text-muted, #6b7280)",
                  padding: "4px 8px 8px",
                }}
              >
                章节目录（{book.chapter_count}）
              </div>
              <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
                {book.chapters.map((ch) => {
                  const selected = ch.index === activeChapter.index
                  return (
                    <li key={ch.index} style={{ marginBottom: 2 }}>
                      <button
                        type="button"
                        onClick={() => setChapterIndex(ch.index)}
                        style={{
                          width: "100%",
                          textAlign: "left",
                          padding: "6px 8px",
                          borderRadius: 6,
                          border: "none",
                          cursor: "pointer",
                          fontSize: 13,
                          lineHeight: 1.4,
                          background: selected
                            ? "var(--sn-accent-soft, rgba(37,99,235,0.12))"
                            : "transparent",
                          color: selected
                            ? "var(--sn-accent, #2563eb)"
                            : "var(--sn-text, #1f2937)",
                          fontWeight: selected ? 600 : 400,
                        }}
                        title={ch.title}
                      >
                        <span style={{ opacity: 0.65, marginRight: 6 }}>
                          {ch.index}.
                        </span>
                        {ch.title}
                      </button>
                    </li>
                  )
                })}
              </ul>
            </aside>
          )}
          <div
            key={activeChapter.index} ref={bindEpubScroll} className="sn-reader-scroll"
            style={{ flex: "1 1 auto", minWidth: 0, overflowY: "auto" }}
          >
            <div
              className="sn-epub-chapter-body"
              data-turn-dir={chapterDir ?? undefined}
              style={{ maxWidth: 820, margin: "0 auto", padding: "24px 32px 64px" }}
            >
              <div
                style={{
                  fontSize: 12,
                  color: "var(--sn-text-muted, #6b7280)",
                  marginBottom: 12,
                  borderBottom: "1px solid var(--sn-border, #e5e7eb)",
                  paddingBottom: 8,
                }}
              >
                第 {activeChapter.index} / {book.chapter_count} 章 · {activeChapter.title}
              </div>
              <MarkdownViewer content={activeChapter.markdown} />
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  marginTop: 32,
                  paddingTop: 16,
                  borderTop: "1px solid var(--sn-border, #e5e7eb)",
                }}
              >
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={activePos <= 0}
                  onClick={() => goToChapterPos(activePos - 1)}
                >
                  ← 上一章
                </button>
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={activePos < 0 || activePos >= book.chapters.length - 1}
                  onClick={() => goToChapterPos(activePos + 1)}
                >
                  下一章 →
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
