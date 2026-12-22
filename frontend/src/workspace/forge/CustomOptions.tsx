import { useEffect, useRef, type ReactNode } from "react"

export function CustomOptions({ children, tags, error, preview }: {
  children: ReactNode
  tags: (string | false | undefined | null)[]
  error?: string | null
  preview?: unknown
}) {
  const ref = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const panel = ref.current
    if (!panel || !(error || preview)) return
    panel.open = true
    const frame = requestAnimationFrame(() => {
      const field = panel.querySelector<HTMLElement>('[aria-invalid="true"]') ??
        (error?.includes("补充") ? panel.querySelector("textarea") : null) ??
        panel.querySelector("summary")
      field?.focus({preventScroll:true})
      field?.scrollIntoView({block:"center"})
    })
    return () => cancelAnimationFrame(frame)
  }, [error, !!preview])

  return <details className="sn-plan-model sn-custom-options" ref={ref}>
    <summary>自定义高级选项
      {tags.filter(Boolean).map(tag => <span key={String(tag)}>{tag}</span>)}
    </summary>
    {error && <p className="sn-option-error">{error}</p>}
    {children}
  </details>
}
