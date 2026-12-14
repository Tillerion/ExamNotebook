import { type InputHTMLAttributes, useRef, useState } from "react"
import { safeAnimate } from "./motion"

/**
 * Password/API-key input with blinking eye toggle adapted from UI Moments `strength-meter`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
export interface SecretPasswordInputProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "type"> {
  toggleLabelShow?: string
  toggleLabelHide?: string
}

export function SecretPasswordInput({
  toggleLabelShow = "显示密钥",
  toggleLabelHide = "隐藏密钥",
  className,
  disabled,
  ...inputProps
}: SecretPasswordInputProps) {
  const [visible, setVisible] = useState(false)
  const svgRef = useRef<SVGSVGElement>(null)

  const handleToggle = () => {
    setVisible((prev) => !prev)
    const lids = svgRef.current?.querySelectorAll(".sn-eye-lid")
    lids?.forEach((lid) => {
      safeAnimate(
        lid,
        [{ scale: "1 1" }, { scale: "1 0.14" }, { scale: "1 1" }],
        { duration: 240, easing: "ease-in-out" },
      )
    })
  }

  return (
    <span className="sn-secret-input-wrap">
      <input
        {...inputProps}
        type={visible ? "text" : "password"}
        disabled={disabled}
        className={className}
      />
      <button
        type="button"
        className="sn-secret-eye-btn"
        disabled={disabled}
        aria-pressed={visible}
        aria-label={visible ? toggleLabelHide : toggleLabelShow}
        title={visible ? toggleLabelHide : toggleLabelShow}
        onClick={handleToggle}
      >
        <svg ref={svgRef} viewBox="0 0 20 20" aria-hidden="true">
          <path
            className="sn-eye-lid"
            d="M2 10s3-5.5 8-5.5S18 10 18 10s-3 5.5-8 5.5S2 10 2 10Z"
          />
          <circle className="sn-eye-lid" cx="10" cy="10" r="2.4" />
          <path className="sn-eye-slash" d="M3.5 3.5l13 13" />
        </svg>
      </button>
    </span>
  )
}
