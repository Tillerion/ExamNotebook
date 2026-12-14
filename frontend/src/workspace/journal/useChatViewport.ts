import { useLayoutEffect, type RefObject } from "react"

/** A resized visual viewport may be shorter than 100dvh on touch browsers.
 * Only react while editing. Hardware keyboards and ordinary focus leave the nav alone. */
export function useChatViewport(root: RefObject<HTMLElement | null>, enabled: boolean) {
  useLayoutEffect(() => {
    const node = root.current
    if (!enabled || !node) return
    const viewport = window.visualViewport
    let resting = window.innerHeight
    let frame = 0
    const reset = () => {
      node.removeAttribute("data-keyboard-open")
      node.style.removeProperty("--sn-chat-height")
      node.style.removeProperty("--sn-chat-offset")
    }
    const measure = () => {
      const editing = document.activeElement?.matches(".sn-journal-composer-input") && node.contains(document.activeElement)
      const height = viewport?.height ?? window.innerHeight
      if (!editing || (viewport && viewport.scale !== 1) || Math.max(resting, window.innerHeight) - height < 100) {
        if (!editing) resting = window.innerHeight
        reset()
        return
      }
      node.setAttribute("data-keyboard-open", "")
      node.style.setProperty("--sn-chat-height", height + "px")
      node.style.setProperty("--sn-chat-offset", (viewport?.offsetTop ?? 0) + "px")
    }
    const update = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(measure)
    }
    measure()
    window.addEventListener("resize", update)
    viewport?.addEventListener("resize", update)
    viewport?.addEventListener("scroll", update)
    node.addEventListener("focusin", update)
    node.addEventListener("focusout", update)
    return () => {
      window.removeEventListener("resize", update)
      viewport?.removeEventListener("resize", update)
      viewport?.removeEventListener("scroll", update)
      node.removeEventListener("focusin", update)
      node.removeEventListener("focusout", update)
      cancelAnimationFrame(frame)
      reset()
    }
  }, [enabled, root])
}
