import { type InputHTMLAttributes, useEffect, useRef } from "react"

/**
 * Tri-state animated stroke checkbox adapted from UI Moments `stroke-checklist`
 * and Fluent UI tri-state Checkbox (MIT License).
 * Keeps a native <input type="checkbox"> for 100% keyboard and screen-reader fidelity.
 */
export interface StrokeCheckboxProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "type"> {
  indeterminate?: boolean
}

export function StrokeCheckbox({
  checked = false,
  indeterminate = false,
  className,
  ...rest
}: StrokeCheckboxProps) {
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (inputRef.current) {
      inputRef.current.indeterminate = indeterminate
    }
  }, [indeterminate])

  const state = indeterminate ? "indeterminate" : checked ? "checked" : "unchecked"

  return (
    <span
      className={`sn-stroke-checkbox${className ? ` ${className}` : ""}`}
      data-state={state}
    >
      <input ref={inputRef} type="checkbox" checked={checked} {...rest} />
      <span className="sn-stroke-checkbox-box" aria-hidden="true">
        <svg viewBox="0 0 16 16">
          <path className="sn-stroke-checkbox-check" d="M3.5 8.5l3 3 6-7" />
          <path className="sn-stroke-checkbox-dash" d="M4 8h8" />
        </svg>
      </span>
    </span>
  )
}
