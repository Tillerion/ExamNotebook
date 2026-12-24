import { ArrowDown } from "lucide-react"

/**
 * Three-state scroll-to-bottom pill adapted from Meta Astryx `ChatLayoutScrollButton`
 * (via UI Moments, MIT License): hidden at bottom -> circular arrow when scrolled up
 * -> expanded pill with label when new streaming output arrives off-screen.
 */
export const SCROLL_TO_BOTTOM_SHOW_GAP = 160
export const SCROLL_TO_BOTTOM_HIDE_GAP = 80

export function nextScrollToBottomVisible(prev: boolean, gap: number): boolean {
  return prev ? gap >= SCROLL_TO_BOTTOM_HIDE_GAP : gap > SCROLL_TO_BOTTOM_SHOW_GAP
}

export interface ScrollToBottomPillProps {
  visible: boolean
  hasNewActivity?: boolean
  onClick: () => void
}

export function ScrollToBottomPill({
  visible,
  hasNewActivity = false,
  onClick,
}: ScrollToBottomPillProps) {
  const expanded = visible && hasNewActivity
  return (
    <div className="sn-scroll-bottom-wrap" aria-hidden={!visible}>
      <button
        type="button"
        className="sn-scroll-bottom-btn"
        data-visible={visible ? "true" : "false"}
        data-expanded={expanded ? "true" : "false"}
        tabIndex={visible ? 0 : -1}
        aria-label={expanded ? "有新回复，滚动到底部" : "滚动到最新消息"}
        title={expanded ? "有新回复，点击直达底部" : "回到底部"}
        onClick={onClick}
      >
        <ArrowDown size={15} aria-hidden="true" />
        {expanded && <span>有新回复</span>}
      </button>
    </div>
  )
}
