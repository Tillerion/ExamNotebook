import { useEffect, useId, useRef, useState } from "react"
import * as echarts from "echarts/core"
import { LineChart, ScatterChart } from "echarts/charts"
import { GridComponent } from "echarts/components"
import { SVGRenderer } from "echarts/renderers"
import { equilibrium, number, type Parameters } from "./market"

echarts.use([LineChart, ScatterChart, GridComponent, SVGRenderer])

export interface MarketProps {
  initial: Parameters
  variant?: "demo" | "workspace"
  hideHeading?: boolean
}

export function Market({
  initial,
  variant = "demo",
  hideHeading = false,
}: MarketProps) {
  const [p, set] = useState(initial)
  const [isDark, setIsDark] = useState(false)
  const uid = useId()
  const surface = useRef<HTMLDivElement>(null)
  const chart = useRef<echarts.EChartsType | null>(null)
  const result = equilibrium(p)

  useEffect(() => {
    if (variant !== "workspace" || !surface.current) {
      setIsDark(false)
      return
    }
    const workspaceEl = surface.current.closest<HTMLElement>(".sn-workspace")
    if (!workspaceEl) {
      setIsDark(false)
      return
    }
    const syncTheme = () => {
      setIsDark(workspaceEl.getAttribute("data-theme") === "dark")
    }
    syncTheme()
    const observer = new MutationObserver(syncTheme)
    observer.observe(workspaceEl, {
      attributes: true,
      attributeFilter: ["data-theme"],
    })
    return () => observer.disconnect()
  }, [variant])

  useEffect(() => {
    if (!surface.current) return
    const instance = echarts.init(surface.current, undefined, {
      renderer: "svg",
    })
    chart.current = instance
    const ro = new ResizeObserver(() => instance.resize())
    ro.observe(surface.current)
    return () => {
      ro.disconnect()
      instance.dispose()
      chart.current = null
    }
  }, [])
  useEffect(() => {
    const {
      demand_intercept: a,
      demand_slope: b,
      supply_intercept: c,
      supply_slope: d,
    } = p
    const eq = equilibrium(p)
    // Use the same viewport while either intercept is adjusted; crossings stay comparable.
    const maxPrice = Math.max(60, Math.ceil(160 / (b + d) / 10) * 10 + 10)
    const maxQuantity = 180 // Both intercepts range from 0 to 160.
    const palette =
      variant === "workspace" && isDark
        ? {
            axisLine: "#5e6d78",
            axisLabel: "#b4c0ca",
            axisName: "#d2dce4",
            splitLine: "#313940",
            demand: "#56cbb8",
            supply: "#e08b6f",
            dotFill: "#edf1f4",
            dotBorder: "#1a1f23",
            dotLabel: "#edf1f4",
          }
        : {
            axisLine: "#9baca6",
            axisLabel: "#4d625c",
            axisName: "#3e544c",
            splitLine: "#dfe7e1",
            demand: "#11685d",
            supply: "#b75437",
            dotFill: "#253f36",
            dotBorder: "#fff",
            dotLabel: "#263d33",
          }
    const axis = {
      axisLine: { show: true, lineStyle: { color: palette.axisLine } },
      axisTick: { show: false },
      axisLabel: { color: palette.axisLabel, fontFamily: "Arial" },
      nameTextStyle: { color: palette.axisName },
    }
    chart.current?.setOption(
      {
        animation: false,
        grid:
          variant === "workspace"
            ? { left: 46, right: 18, top: 32, bottom: 40 }
            : { left: 51, right: 24, top: 38, bottom: 47 },
        xAxis: {
          ...axis,
          type: "value",
          name: "数量 Q",
          max: maxQuantity,
          nameLocation: "middle",
          nameGap: variant === "workspace" ? 24 : 28,
          splitLine: { show: false },
        },
        yAxis: {
          ...axis,
          type: "value",
          name: "价格 P",
          max: maxPrice,
          nameGap: 14,
          splitLine: { lineStyle: { color: palette.splitLine, type: "dashed" } },
        },
        series: [
          {
            name: "需求",
            type: "line",
            symbol: "none",
            lineStyle: { width: 3, color: palette.demand },
            data: [
              [Math.max(0, a - b * maxPrice), Math.min(a / b, maxPrice)],
              [a, 0],
            ],
          },
          {
            name: "供给",
            type: "line",
            symbol: "none",
            lineStyle: { width: 3, type: "dashed", color: palette.supply },
            data: [
              [c, 0],
              [c + d * maxPrice, maxPrice],
            ],
          },
          {
            name: "均衡点",
            type: "scatter",
            z: 5,
            symbolSize: 11,
            itemStyle: {
              color: palette.dotFill,
              opacity: 1,
              borderColor: palette.dotBorder,
              borderWidth: 2,
            },
            label: {
              show: true,
              position: "top",
              color: palette.dotLabel,
              formatter: "E",
              fontWeight: 700,
            },
            data: eq ? [[eq.quantity, eq.price]] : [],
          },
        ],
      },
      true,
    )
  }, [p, variant, isDark])
  return (
    <section className="experiment" aria-label="交互式供需图">
      <div className="plot-head">
        {!hideHeading && <h2>供需曲线</h2>}
        <div className="legend">
          <span>
            <i />
            需求
          </span>
          <span>
            <i />
            供给
          </span>
        </div>
      </div>
      <div
        className="plot"
        ref={surface}
        role="img"
        aria-label={
          result
            ? `供需曲线相交于数量 ${number(result.quantity)}、价格 ${number(result.price)}`
            : "供需曲线没有有效内点交点"
        }
      />
      <div className="controls">
        {(["demand_intercept", "supply_intercept"] as const).map((key, i) => {
          const inputId = `${uid}-${key}`
          return (
            <label key={key} htmlFor={inputId} className={i ? "supply" : ""}>
              <span>
                {i ? "供给截距 c" : "需求截距 a"}
                <output>{p[key]}</output>
              </span>
              <input
                id={inputId}
                aria-label={i ? "供给截距" : "需求截距"}
                type="range"
                min="0"
                max="160"
                step="1"
                value={p[key]}
                onChange={(e) => set({ ...p, [key]: Number(e.target.value) })}
              />
            </label>
          )
        })}
      </div>
      <div className="results" aria-live="polite">
        {result ? (
          <>
            <span>
              均衡价格 P* <b>{number(result.price)}</b>
            </span>
            <span>
              均衡数量 Q* <b>{number(result.quantity)}</b>
            </span>
          </>
        ) : (
          <strong>无有效内点解</strong>
        )}
        <button type="button" onClick={() => set(initial)}>
          重置参数
        </button>
      </div>
    </section>
  )
}
