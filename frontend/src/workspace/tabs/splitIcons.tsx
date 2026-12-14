import type { CSSProperties } from "react"

interface SplitIconProps {
  size?: number
  className?: string
}

const baseProps = {
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.6,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
  "aria-hidden": true as const,
}

function iconProps(size: number, className?: string) {
  return {
    width: size,
    height: size,
    className: className ? `sn-icon ${className}` : "sn-icon",
    style: { "--sn-icon-base": `${size}px` } as CSSProperties,
  }
}

export function IconSplitHorizontal({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <rect x="2" y="2.5" width="12" height="11" rx="1.5" />
      <path d="M8 2.5v11" />
    </svg>
  )
}

export function IconSplitVertical({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <rect x="2" y="2.5" width="12" height="11" rx="1.5" />
      <path d="M2 8h12" />
    </svg>
  )
}

export function IconSwapPanes({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <path d="M3 5.5h9.5M10 3l2.5 2.5L10 8" />
      <path d="M13 10.5H3.5M6 8l-2.5 2.5L6 13" />
    </svg>
  )
}

export function IconArrowLeft({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <path d="M12.5 8H3.5M7 4.5L3.5 8 7 11.5" />
    </svg>
  )
}

export function IconArrowRight({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <path d="M3.5 8h9M9 4.5L12.5 8 9 11.5" />
    </svg>
  )
}

export function IconReplacePane({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <rect x="2.25" y="2.75" width="11.5" height="10.5" rx="1.5" />
      <path d="M5.5 8h5M8.5 6l2 2-2 2" />
    </svg>
  )
}

export function IconExitSplit({ size = 14, className }: SplitIconProps) {
  return (
    <svg viewBox="0 0 16 16" {...iconProps(size, className)} {...baseProps}>
      <rect x="2" y="2.5" width="12" height="11" rx="1.5" />
      <path d="M5.5 6l2.5 2-2.5 2M10.5 6L8 8l2.5 2" />
    </svg>
  )
}
