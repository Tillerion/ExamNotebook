import { useEffect, useState } from "react"

// SVGs and canvas renderers don't inherit changes to workspace CSS variables.
function snapshot() {
  const root = typeof document === "undefined" ? null : document.querySelector<HTMLElement>(".sn-workspace")
  const dark = root?.dataset.theme === "dark" || (typeof document !== "undefined" && document.documentElement.dataset.theme === "dark")
  const css = root && getComputedStyle(root)
  const color = (key: string, fallback: string) => {
    const value = css?.getPropertyValue(key).trim() || ""
    return /^#[a-f0-9]{6}$/i.test(value) ? value : fallback
  }
  const size = parseFloat(css?.getPropertyValue("--sn-study-size") || "") || 17.5
  return {
    dark,
    paper: color("--sn-paper", dark ? "#1b2424" : "#ffffff"),
    accent: color("--sn-accent", dark ? "#83d6bb" : "#145c52"),
    ink: color("--sn-ink", dark ? "#eef5f4" : "#1a302c"),
    labelSize: Math.min(24, Math.max(10, Math.round(size * .76))),
  }
}

export function useReadingPalette() {
  const [palette, setPalette] = useState(snapshot)
  useEffect(() => {
    if (typeof MutationObserver === "undefined") return
    const ws = document.querySelector(".sn-workspace")
    const sync = () => {
      const next = snapshot()
      setPalette(prev => Object.keys(next).every(k => prev[k as keyof typeof prev] === next[k as keyof typeof next]) ? prev : next)
    }
    const observer = new MutationObserver(sync)
    const options = { attributes: true, attributeFilter: ["style", "data-theme", "data-accent"] }
    if (ws) observer.observe(ws, options)
    observer.observe(document.documentElement, options)
    sync()
    return () => observer.disconnect()
  }, [])
  return palette
}
