import { type CSSProperties, type KeyboardEvent, useRef, useState } from "react"
import { safeAnimate } from "./motion"

/**
 * Compact 12-hue circular accent ring adapted from UI Moments `hue-orbit`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
const ORBIT_SWATCHES: readonly { hue: number; label: string; hex: string }[] = [
  { hue: 0, label: "朱砂红", hex: "#c93b3b" },
  { hue: 30, label: "暖琥珀", hex: "#c86a1f" },
  { hue: 60, label: "橄榄金", hex: "#948418" },
  { hue: 90, label: "苔藓绿", hex: "#4a8b2c" },
  { hue: 120, label: "翡翠绿", hex: "#1f8a52" },
  { hue: 150, label: "松青绿", hex: "#147566" },
  { hue: 180, label: "青碧蓝", hex: "#127b8a" },
  { hue: 210, label: "湖海蓝", hex: "#1d63b8" },
  { hue: 240, label: "钴蓝", hex: "#2643e6" },
  { hue: 270, label: "星云紫", hex: "#623eb8" },
  { hue: 300, label: "梅子紫", hex: "#9b3593" },
  { hue: 330, label: "玫瑰红", hex: "#be2f68" },
]

function hexToNearestHueIndex(hex: string): number {
  const normalized = hex.trim().toLowerCase()
  const exact = ORBIT_SWATCHES.findIndex((item) => item.hex === normalized)
  if (exact >= 0) return exact
  if (!/^#[0-9a-f]{6}$/.test(normalized)) return 8
  const r = parseInt(normalized.slice(1, 3), 16) / 255
  const g = parseInt(normalized.slice(3, 5), 16) / 255
  const b = parseInt(normalized.slice(5, 7), 16) / 255
  const max = Math.max(r, g, b)
  const min = Math.min(r, g, b)
  const delta = max - min
  if (delta === 0) return 8
  let h = 0
  if (max === r) h = ((g - b) / delta) % 6
  else if (max === g) h = (b - r) / delta + 2
  else h = (r - g) / delta + 4
  const deg = (h * 60 + 360) % 360
  return Math.round(deg / 30) % ORBIT_SWATCHES.length
}

export interface HueOrbitPickerProps {
  valueHex: string
  onChangeHex: (hex: string) => void
  ariaLabel?: string
}

export function HueOrbitPicker({
  valueHex,
  onChangeHex,
  ariaLabel = "环形色相选择器",
}: HueOrbitPickerProps) {
  const [dragging, setDragging] = useState(false)
  const wheelRef = useRef<HTMLDivElement>(null)
  const coreRef = useRef<HTMLSpanElement>(null)
  const activeIdx = hexToNearestHueIndex(valueHex)
  const activeSwatch = ORBIT_SWATCHES[activeIdx] ?? ORBIT_SWATCHES[8]

  const pickByIndex = (idx: number, pulse = true) => {
    const wrapped = ((idx % ORBIT_SWATCHES.length) + ORBIT_SWATCHES.length) % ORBIT_SWATCHES.length
    const next = ORBIT_SWATCHES[wrapped]
    if (!next) return
    if (next.hex !== valueHex.toLowerCase()) {
      onChangeHex(next.hex)
      if (pulse) {
        safeAnimate(
          coreRef.current,
          [{ scale: "1" }, { scale: "1.07" }, { scale: "1" }],
          { duration: 240, easing: "ease-out" },
        )
      }
    }
  }

  const pickFromPointer = (clientX: number, clientY: number) => {
    const box = wheelRef.current?.getBoundingClientRect()
    if (!box) return
    const dx = clientX - (box.left + box.width / 2)
    const dy = clientY - (box.top + box.height / 2)
    if (Math.hypot(dx, dy) < 8) return
    const angle = ((Math.atan2(dx, -dy) * 180) / Math.PI + 360) % 360
    pickByIndex(Math.round(angle / 30))
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "ArrowRight" || event.key === "ArrowUp") {
      event.preventDefault()
      pickByIndex(activeIdx + 1)
    } else if (event.key === "ArrowLeft" || event.key === "ArrowDown") {
      event.preventDefault()
      pickByIndex(activeIdx - 1)
    }
  }

  return (
    <div
      ref={wheelRef}
      className="sn-hue-orbit"
      role="slider"
      tabIndex={0}
      aria-label={ariaLabel}
      aria-valuemin={0}
      aria-valuemax={330}
      aria-valuenow={activeSwatch.hue}
      aria-valuetext={`${activeSwatch.label} ${valueHex}`}
      data-dragging={dragging ? "true" : undefined}
      onKeyDown={handleKeyDown}
      onPointerDown={(event) => {
        if (event.button !== 0 || !event.isPrimary) return
        setDragging(true)
        event.currentTarget.setPointerCapture?.(event.pointerId)
        pickFromPointer(event.clientX, event.clientY)
      }}
      onPointerMove={(event) => {
        if (!dragging) return
        pickFromPointer(event.clientX, event.clientY)
      }}
      onPointerUp={() => setDragging(false)}
      onPointerCancel={() => setDragging(false)}
      onLostPointerCapture={() => setDragging(false)}
    >
      {ORBIT_SWATCHES.map((swatch, idx) => (
        <span
          key={swatch.hue}
          className="sn-hue-orbit-dot"
          data-active={idx === activeIdx ? "true" : undefined}
          title={`${swatch.label} ${swatch.hex}`}
          style={
            {
              "--sn-hue-deg": `${swatch.hue}deg`,
              backgroundColor: swatch.hex,
            } as CSSProperties
          }
        />
      ))}
      <span
        ref={coreRef}
        className="sn-hue-orbit-core"
        style={{ backgroundColor: valueHex }}
        aria-hidden="true"
      />
    </div>
  )
}
