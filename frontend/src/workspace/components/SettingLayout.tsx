import type { ReactNode } from "react"

export interface SettingSectionProps {
  title?: ReactNode
  description?: ReactNode
  action?: ReactNode
  children: ReactNode
  className?: string
  testId?: string
}

/**
 * Open white-canvas settings group with flat typographic header and zero card-in-card nesting.
 */
export function SettingSection({
  title,
  description,
  action,
  children,
  className,
  testId,
}: SettingSectionProps) {
  return (
    <section
      className={`sn-setting-section${className ? ` ${className}` : ""}`}
      data-testid={testId}
    >
      {(title || description || action) && (
        <div className="sn-setting-section-head">
          <div>
            {title && <h3 className="sn-setting-section-title">{title}</h3>}
            {description && <p className="sn-setting-section-desc">{description}</p>}
          </div>
          {action}
        </div>
      )}
      {children}
    </section>
  )
}

export interface SettingRowProps {
  title: ReactNode
  description?: ReactNode
  extra?: ReactNode
  control: ReactNode
  asLabel?: boolean
  htmlFor?: string
  stackMobile?: boolean
  noBorder?: boolean
  className?: string
  testId?: string
}

/**
 * Standard left-copy / right-control hairline row for settings pages.
 * Use asLabel={true} when control contains a <SettingSwitch> so clicking the
 * entire row toggles the switch cleanly.
 */
export function SettingRow({
  title,
  description,
  extra,
  control,
  asLabel = false,
  htmlFor,
  stackMobile = false,
  noBorder = false,
  className,
  testId,
}: SettingRowProps) {
  const cls = [
    "sn-setting-row",
    asLabel ? "is-clickable" : "",
    stackMobile ? "is-stack-mobile" : "",
    noBorder ? "is-no-border" : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ")

  const content = (
    <>
      <div className="sn-setting-row-copy">
        <span className="sn-setting-row-title">{title}</span>
        {description && <span className="sn-setting-row-desc">{description}</span>}
        {extra}
      </div>
      <div className="sn-setting-row-ctrl">{control}</div>
    </>
  )

  if (asLabel) {
    return (
      <label className={cls} htmlFor={htmlFor} data-testid={testId}>
        {content}
      </label>
    )
  }

  return (
    <div className={cls} data-testid={testId}>
      {content}
    </div>
  )
}
