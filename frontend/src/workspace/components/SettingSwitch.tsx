import { forwardRef, type InputHTMLAttributes } from "react"

export interface SettingSwitchProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "role"> {
  testId?: string
}

/**
 * Shared rounded pill toggle switch for instant boolean settings.
 * Renders a native <input type="checkbox" role="switch"> to preserve full
 * native label association, Space keyboard toggle, disabled semantics, and
 * form integration. Do NOT use for multi-select lists or explicit consent checks.
 */
export const SettingSwitch = forwardRef<HTMLInputElement, SettingSwitchProps>(
  function SettingSwitch({ className, testId, checked, ...rest }, ref) {
    return (
      <input
        ref={ref}
        type="checkbox"
        role="switch"
        checked={checked}
        aria-checked={checked !== undefined ? Boolean(checked) : undefined}
        data-testid={testId}
        className={`sn-setting-switch${className ? ` ${className}` : ""}`}
        {...rest}
      />
    )
  },
)
