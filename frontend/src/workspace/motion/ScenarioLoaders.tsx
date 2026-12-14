import { type CSSProperties } from "react"

/**
 * Scenario-based loaders adapted from UI Moments original loaders
 * (`tide-ring`, `dot-field`, `paper-fold`, `draft-card`, MIT License).
 */

export function TideRingLoader({
  size = 18,
  label = "加载中",
  className,
}: {
  size?: number
  label?: string
  className?: string
}) {
  return (
    <span
      className={`sn-loader-tide-ring${className ? ` ${className}` : ""}`}
      role="img"
      aria-label={label}
      style={{ "--sn-loader-size": `${size}px` } as CSSProperties}
    >
      <span className="sn-tr-track" aria-hidden="true" />
      <span className="sn-tr-arc" aria-hidden="true" />
    </span>
  )
}

export function DotFieldLoader({
  size = 15,
  label = "正在思考",
  className,
}: {
  size?: number
  label?: string
  className?: string
}) {
  return (
    <span
      className={`sn-loader-dot-field${className ? ` ${className}` : ""}`}
      role="img"
      aria-label={label}
      style={{ "--sn-loader-size": `${size}px` } as CSSProperties}
    >
      {Array.from({ length: 9 }, (_, idx) => {
        const diag = (idx % 3) + Math.floor(idx / 3)
        return <span key={idx} data-diag={diag} aria-hidden="true" />
      })}
    </span>
  )
}

export function PaperFoldLoader({
  size = 20,
  label = "正在制作",
  className,
}: {
  size?: number
  label?: string
  className?: string
}) {
  return (
    <span
      className={`sn-loader-paper-fold${className ? ` ${className}` : ""}`}
      role="img"
      aria-label={label}
      style={{ "--sn-loader-size": `${size}px` } as CSSProperties}
    >
      <span className="sn-pf-back" aria-hidden="true" />
      <span className="sn-pf-mid" aria-hidden="true" />
      <span className="sn-pf-front" aria-hidden="true" />
    </span>
  )
}

export function DraftCardSkeleton({
  label = "正在加载内容…",
  rows = 2,
}: {
  label?: string
  rows?: number
}) {
  return (
    <div
      style={{ display: "grid", gap: 10, padding: "12px 0" }}
      role="status"
      aria-label={label}
    >
      {Array.from({ length: rows }, (_, idx) => (
        <div key={idx} className="sn-skeleton-card" aria-hidden="true">
          <div className="sn-skeleton-line is-title" />
          <div className="sn-skeleton-line is-mid" />
          <div className="sn-skeleton-line is-short" />
        </div>
      ))}
    </div>
  )
}
