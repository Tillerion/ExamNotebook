import { HotPreview } from "../HotPreview"
import { useCallback, useEffect, useRef, useState } from "react"
import { Bookmark, Trash2 } from "lucide-react"
import { SafeMarkdownContent } from "../markdown"
import { PassageSelectionBar } from "../selection"
import { SourceChip } from "./SourceChip"
import { useForgeContentZoom } from "./useForgeContentZoom"
import { deleteBookmark, listBookmarks, type BookmarkItem } from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const bookmarksMemoryCache = new Map<string, BookmarkItem[]>()

export interface BookmarksViewProps {
  notebookId: string
  notebookTitle: string
  onOpenSource?: (sourceId: string) => void
  onAskTutor?: (prompt: string) => void
  onForgeDataChanged?: () => void
}

export function BookmarksView({
  notebookId,
  notebookTitle,
  onOpenSource,
  onAskTutor,
  onForgeDataChanged,
}: BookmarksViewProps) {
  const viewRef = useRef<HTMLDivElement>(null)
  const loadSeqRef = useRef(0)
  const activeNotebookIdRef = useRef(notebookId)
  activeNotebookIdRef.current = notebookId
  const cachedInit = bookmarksMemoryCache.get(notebookId)
  const { contentZoomStyle } = useForgeContentZoom()
  const [items, setItems] = useState<BookmarkItem[]>(() => cachedInit ?? [])
  const [loading, setLoading] = useState(() => !cachedInit)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current
    const targetNb = notebookId
    const cached = bookmarksMemoryCache.get(targetNb)
    if (cached) {
      setItems(cached)
      setLoading(false)
    } else {
      setItems([])
      setLoading(true)
    }
    setError(null)
    try {
      const list = await listBookmarks(targetNb)
      bookmarksMemoryCache.set(targetNb, list)
      if (seq !== loadSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setItems(list)
    } catch (err) {
      if (seq !== loadSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "加载收藏夹失败")
    } finally {
      if (seq === loadSeqRef.current && activeNotebookIdRef.current === targetNb) {
        setLoading(false)
      }
    }
  }, [notebookId])

  useEffect(() => {
    void load()
    return () => {
      loadSeqRef.current += 1
    }
  }, [load])

  const handleDelete = async (id: string) => {
    const targetNb = notebookId
    try {
      await deleteBookmark(targetNb, id)
      const cached = bookmarksMemoryCache.get(targetNb)
      if (cached) {
        bookmarksMemoryCache.set(targetNb, cached.filter((b) => b.id !== id))
      }
      if (activeNotebookIdRef.current !== targetNb) return
      setItems((prev) => {
        const next = prev.filter((b) => b.id !== id)
        bookmarksMemoryCache.set(targetNb, next)
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      if (activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "移除收藏失败")
    }
  }

  return (
    <div ref={viewRef} className="sn-forge-view" data-testid="forge-bookmarks-view">
      <header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-bookmarks">
            <Bookmark size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>
            收藏夹（<span className="sn-mono">{items.length}</span>）
          </h2>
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
      </ForgeNoticeStack>

      {loading ? (
        <HotPreview course={notebookId} resource="forge/bookmarks"><div className="sn-forge-empty">正在加载收藏摘录…</div></HotPreview>
      ) : items.length === 0 ? (
        <div className="sn-forge-empty">
          <div>尚未收藏任何段落。</div>
          <div style={{ fontSize: "var(--sn-type-meta, 12px)" }}>
            在教材顶栏收藏本章摘要，或在教材、PDF 和 Markdown 资料中选中文字后点击「加入收藏」。
          </div>
        </div>
      ) : (
        <div className="sn-forge-body">
          <div className="sn-forge-zoom-content" style={contentZoomStyle}>
          {items.map((item) => (
            <article key={item.id} className="sn-forge-quiz-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong>{item.title}</strong>
                  {item.source_title && (
                    <SourceChip
                      label={item.source_title}
                      locator={item.page_number ? `P.${item.page_number}` : null}
                      sourceId={item.source_id}
                      onOpenSource={onOpenSource}
                    />
                  )}
                </div>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className="sn-forge-icon-btn is-danger"
                    title="移除收藏"
                    onClick={() => void handleDelete(item.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
              <blockquote className="sn-study-text sn-saved-passage">
                <SafeMarkdownContent content={item.excerpt} />
              </blockquote>
              {item.note && (
                <div style={{ fontSize: "var(--sn-type-hint, 12.5px)" }}>
                  <SafeMarkdownContent content={item.note} />
                </div>
              )}
            </article>
          ))}
          </div>
        </div>
      )}
      <PassageSelectionBar
        containerRef={viewRef}
        notebookId={notebookId}
        contextTitle={`${notebookTitle} · 收藏夹`}
        onAskTutor={onAskTutor}
        onForgeDataChanged={onForgeDataChanged}
        allowBookmark={false}
        enabled={!loading && items.length > 0}
        testId="bookmarks-selection-toolbar"
      />
    </div>
  )
}
