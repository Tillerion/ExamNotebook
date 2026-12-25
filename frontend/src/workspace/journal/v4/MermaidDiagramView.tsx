import { useTouchWorkspace } from "../../ReaderBar"
import { usePlotPinch } from "./usePlotPinch"
import { WideTools } from "../../WideTools"
import { useReadingPalette } from "../../readingPalette"
import { Maximize2, Minus, Plus } from "lucide-react"
import mermaid from "mermaid"
import { useEffect, useId, useMemo, useRef, useState } from "react"
import { createPortal } from "react-dom"
import { CopyMorphButton } from "../../motion"
import { SafePlainMathContent } from "../../markdown/SafeMarkdownContent"

const diagramFont = '"Google Sans Text", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif'

const DISALLOWED_MERMAID_SVG_TAGS = new Set([
  "script",
  "iframe",
  "object",
  "embed",
  "audio",
  "video",
  "canvas",
  "form",
  "input",
  "textarea",
  "button",
  "select",
  "meta",
  "link",
])

export function sanitizeMermaidSvg(rawSvg: string): string {
  if (typeof DOMParser === "undefined") {
    return rawSvg.replace(/<script[\s\S]*?<\/script>/gi, "")
  }
  // Mermaid v11 emits non-self-closing HTML void tags (<br>, <hr>, <wbr>) inside <foreignObject>,
  // which causes strict image/svg+xml parsing to fail with <parsererror>.
  const normalizedXml = rawSvg.replace(/<(br|hr|wbr)(\s[^<>]*?)?(?<!\/)>/gi, "<$1$2/>")
  const xmlDoc = new DOMParser().parseFromString(normalizedXml, "image/svg+xml")
  let svg: Element | null =
    !xmlDoc.querySelector("parsererror") &&
    xmlDoc.documentElement &&
    xmlDoc.documentElement.tagName.toLowerCase() === "svg"
      ? xmlDoc.documentElement
      : null
  let parsedAsHtml = false

  if (!svg) {
    // Fallback to inert HTML document parsing for SVG with HTML entities inside <foreignObject>
    const htmlDoc = new DOMParser().parseFromString(rawSvg, "text/html")
    svg = htmlDoc.querySelector("svg")
    parsedAsHtml = true
  }

  if (!svg || svg.tagName.toLowerCase() !== "svg") {
    throw new Error("Invalid SVG output from Mermaid")
  }

  const walk = (el: Element) => {
    for (const attr of [...el.attributes]) {
      const name = attr.name.toLowerCase()
      const val = attr.value.trim()
      if (name.startsWith("on")) {
        el.removeAttribute(attr.name)
        continue
      }
      if (
        (name === "href" || name === "xlink:href" || name === "src") &&
        !/^#/i.test(val)
      ) {
        el.removeAttribute(attr.name)
        continue
      }
      if (name === "style" && /(?:javascript:|expression\s*\(|url\s*\(\s*['"]?\s*(?:https?:|\/\/))/i.test(val)) {
        el.removeAttribute(attr.name)
      }
    }
    for (const child of [...el.children]) {
      const tag = child.tagName.toLowerCase()
      if (DISALLOWED_MERMAID_SVG_TAGS.has(tag)) {
        child.remove()
      } else {
        walk(child)
      }
    }
  }
  walk(svg)

  // Normalize root <svg> sizing so tall/wide Mermaid diagrams remain legible
  // inline and scale smoothly when zoomed inside the portal lightbox.
  let vbWidth = 0
  let vbHeight = 0
  const vbAttr = (svg.getAttribute("viewBox") ?? "").trim()
  if (vbAttr) {
    const parts = vbAttr.split(/[\s,]+/).map((n) => Number.parseFloat(n))
    if (parts.length === 4 && Number.isFinite(parts[2]) && Number.isFinite(parts[3]) && parts[2] > 0 && parts[3] > 0) {
      vbWidth = parts[2]
      vbHeight = parts[3]
    }
  }
  if (!(vbWidth > 0 && vbHeight > 0)) {
    const wAttr = Number.parseFloat(svg.getAttribute("width") ?? "")
    const hAttr = Number.parseFloat(svg.getAttribute("height") ?? "")
    if (Number.isFinite(wAttr) && Number.isFinite(hAttr) && wAttr > 0 && hAttr > 0) {
      vbWidth = wAttr
      vbHeight = hAttr
      svg.setAttribute("viewBox", `0 0 ${wAttr} ${hAttr}`)
    }
  }
  if (vbWidth > 0 && vbHeight > 0) {
    svg.setAttribute("data-vb-width", String(Math.round(vbWidth)))
    svg.setAttribute("data-vb-height", String(Math.round(vbHeight)))
  }
  const existingStyle = svg.getAttribute("style")
  if (existingStyle) {
    const cleanedStyle = existingStyle
      .replace(/(?:^|;)\s*max-width\s*:[^;]+/gi, "")
      .replace(/(?:^|;)\s*max-height\s*:[^;]+/gi, "")
      .replace(/^;\s*/, "")
      .trim()
    if (cleanedStyle) svg.setAttribute("style", cleanedStyle)
    else svg.removeAttribute("style")
  }
  svg.setAttribute("width", "100%")
  svg.removeAttribute("height")

  return parsedAsHtml ? svg.outerHTML : new XMLSerializer().serializeToString(svg)
}

export function extractMermaidSvgDims(svgHtml: string): { width: number; height: number } {
  const dw = svgHtml.match(/data-vb-width=["'](\d+(?:\.\d+)?)["']/i)
  const dh = svgHtml.match(/data-vb-height=["'](\d+(?:\.\d+)?)["']/i)
  if (dw && dh) {
    const width = Number.parseFloat(dw[1])
    const height = Number.parseFloat(dh[1])
    if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
      return { width, height }
    }
  }
  const vb = svgHtml.match(/viewBox=["']\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*["']/i)
  if (vb) {
    const width = Number.parseFloat(vb[1])
    const height = Number.parseFloat(vb[2])
    if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
      return { width, height }
    }
  }
  return { width: 640, height: 360 }
}

/**
 * Auto-heal common Mermaid syntax slips produced by fast LLMs (e.g. unquoted Chinese
 * labels with parentheses/colons in erDiagram/flowchart, full-width colons, varchar(20)).
 */
export function healMermaidSyntax(raw: string): string {
  const cleaned = raw
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/^\s*```(?:mermaid)?\s*\n?/i, "")
    .replace(/\n?\s*```\s*$/i, "")
    .trim()
  if (!cleaned) return ""

  const lines = cleaned.split("\n")
  const firstNonEmpty = (lines.find((l) => l.trim().length > 0) ?? "").trim()
  const isEr = /^erDiagram\b/i.test(firstNonEmpty)
  const isFlow = /^(?:flowchart|graph)\b/i.test(firstNonEmpty)
  const isState = /^stateDiagram(?:-v2)?\b/i.test(firstNonEmpty)

  // State diagrams where an LLM accidentally used flowchart bracket syntax `ID["label"]`
  // parse without error in Mermaid v11 but split labels across broken boxes. Hoist `state "label" as ID`.
  if (isState && /\b[A-Za-z0-9_]+\s*\["[^"]+"\]/.test(cleaned)) {
    const hoisted: string[] = []
    const seenIds = new Set<string>()
    const bodyLines: string[] = []
    for (const line of lines) {
      const trimmed = line.trim()
      if (!trimmed || trimmed.startsWith("%%") || /^stateDiagram(?:-v2)?\b/i.test(trimmed)) {
        bodyLines.push(line)
        continue
      }
      const replaced = line.replace(
        /\b([A-Za-z0-9_]+)\s*\["([^"]+)"\]/g,
        (_m, id: string, rawLabel: string) => {
          if (!seenIds.has(id)) {
            seenIds.add(id)
            const cleanLbl = rawLabel.replace(/\\n|<br\s*\/?>/gi, " ").replace(/\s+/g, " ").trim()
            hoisted.push(`    state "${cleanLbl}" as ${id}`)
          }
          return id
        },
      )
      // Drop lines that became a lone bare node identifier after hoisting
      if (/^\s*[A-Za-z0-9_]+\s*$/.test(replaced)) continue
      bodyLines.push(replaced)
    }
    const headerIdx = bodyLines.findIndex((l) => /^stateDiagram(?:-v2)?\b/i.test(l.trim()))
    if (headerIdx !== -1 && hoisted.length > 0) {
      bodyLines.splice(headerIdx + 1, 0, ...hoisted)
      return bodyLines.join("\n")
    }
  }

  const healedLines = lines.map((line) => {
    const trimmed = line.trim()
    if (!trimmed || trimmed.startsWith("%%")) return line

    if (isEr) {
      // Normalize full-width colon in ER relationship lines: A ||--o{ B ： 选修(m:n)
      let next = line.replace(/^(\s*[^:{}\s]+\s+[|}o][|o\-.*{}]{1,6}[|{o]\s+[^:{}\s]+\s*)[：:]\s*(.+?)\s*$/, (_m, left: string, label: string) => {
        const cleanLabel = label.trim().replace(/^["'“”]|["'“”]$/g, "").replace(/"/g, "'")
        return `${left}: "${cleanLabel}"`
      })
      // Normalize parameterized types inside ER attribute block: varchar(20) sid PK -> varchar sid PK
      if (/^\s+[a-zA-Z0-9_]+\([^)]+\)\s+/.test(next)) {
        next = next.replace(/^(\s+[a-zA-Z0-9_]+)\([^)]+\)(\s+)/, "$1$2")
      }
      // Remove Chinese full-width braces if emitted
      next = next.replace(/｛/g, "{").replace(/｝/g, "}")
      return next
    }

    if (isFlow) {
      // Quote unquoted node labels containing (), （）, ：, / inside [...] or {...}
      return line
        .replace(/(\b[A-Za-z0-9_]+)\[([^\]"\n]*[()（）:：/][^\]"\n]*)\]/g, (_m, id: string, label: string) => {
          return `${id}["${label.replace(/"/g, "'")}"]`
        })
        .replace(/(\b[A-Za-z0-9_]+)\{([^}"\n]*[()（）:：/][^}"\n]*)\}/g, (_m, id: string, label: string) => {
          return `${id}{"${label.replace(/"/g, "'")}"}`
        })
    }

    return line
  })

  return healedLines.join("\n")
}

export interface MermaidDiagramViewProps {
  title?: string
  chart: string
  caption?: string
}

export function MermaidDiagramView({ title, chart, caption }: MermaidDiagramViewProps) {
  const rawId = useId()
  const renderId = `sn-mmd-${rawId.replace(/[^a-zA-Z0-9_-]/g, "")}`
  const { dark: isDark, accent, paper, ink, labelSize } = useReadingPalette()
  const [svgHtml, setSvgHtml] = useState<string>("")
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [showSource, setShowSource] = useState(false)
  const [zoomed, setZoomed] = useState(false)
  const stageRef = useRef<HTMLDivElement>(null)
  const [availableWidth, setAvailableWidth] = useState(0)
  const [inlineStep, setInlineStep] = useState(0)
  const [relation,setRelation]=useState<number|null>(null)
  function traceEdge(end:boolean){
    const stage=lightboxStageRef.current
    if(!stage || relation===null)return
    const path=stage.querySelectorAll<SVGPathElement>("path.flowchart-link,path.relation,path.edge-thickness-normal")[relation]
    const matrix=path?.getScreenCTM()
    if(!matrix)return
    const point=path.getPointAtLength(end?path.getTotalLength():0).matrixTransform(matrix)
    const rect=stage.getBoundingClientRect()
    stage.scrollBy({left:point.x-rect.left-rect.width/2,top:point.y-rect.top-rect.height/2,behavior:"smooth"})
  }
  const [zoomScale, setZoomScale] = useState(1)
  const pinch = usePlotPinch(zoomScale, value => setZoomScale(clampZoom(value)), zoomed)
  const [copied, setCopied] = useState(false)
  const lightboxStageRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!zoomed) return
    const stage = lightboxStageRef.current
    if (!stage) return
    const handleWheel = (e: WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return
      if (e.cancelable) e.preventDefault()
      e.stopPropagation()
      setZoomScale((z) => clampZoom(z + (e.deltaY < 0 ? 0.15 : -0.15)))
    }
    stage.addEventListener("wheel", handleWheel, { passive: false })
    return () => stage.removeEventListener("wheel", handleWheel)
  }, [zoomed, svgHtml])
  const dragRef = useRef<{ active: boolean; startX: number; startY: number; scrollLeft: number; scrollTop: number }>({
    active: false,
    startX: 0,
    startY: 0,
    scrollLeft: 0,
    scrollTop: 0,
  })

  const svgDims = useMemo(() => (svgHtml ? extractMermaidSvgDims(svgHtml) : { width: 640, height: 360 }), [svgHtml])

  // Compute readable inline width:
  // - Tall vertical diagrams keep their natural readable width (min 440px when large, never squashed to ants)
  // - Wide horizontal diagrams preserve at least ~75% natural width so labels stay legible with smooth horizontal scroll
  // - Compact diagrams render near their natural size without giant stretching
  const inlineRenderWidth = useMemo(() => {
    const { width, height } = svgDims
    const isTall = height > width * 1.35
    if (isTall) {
      return Math.round(Math.max(Math.min(width * 1.08, 760), Math.min(width, 460)))
    }
    if (width > 760) {
      return Math.round(Math.max(680, Math.min(width, 4096)))
    }
    return Math.round(Math.max(Math.min(width * 1.06, 740), Math.min(width, 320)))
  }, [svgDims])

  useEffect(() => {
    const stage = stageRef.current
    if (!stage || typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver(([entry]) => setAvailableWidth(Math.floor(entry.contentRect.width)))
    observer.observe(stage)
    return () => observer.disconnect()
  }, [svgHtml, errorMsg])

  // Touch starts with the complete graph. Desktop retains its readable minimum.
  const minimumWidth = Math.round(inlineRenderWidth * Math.max(.72, 13 / (labelSize + 2)))
  const fit = Math.min(availableWidth || inlineRenderWidth, inlineRenderWidth)
  const baseWidth = useTouchWorkspace() ? fit : Math.max(minimumWidth, fit)
  const displayWidth = Math.round(baseWidth * (1 + inlineStep * .2))
  const scrollHint = availableWidth > 0 && displayWidth > availableWidth + 1

  const lightboxBaseWidth = useMemo(() => {
    const { width, height } = svgDims
    const isTall = height > width * 1.35
    if (isTall) {
      return Math.round(Math.max(540, Math.min(width * 1.25, 860)))
    }
    return Math.round(Math.max(620, Math.min(width * 1.15, 1120)))
  }, [svgDims])

  const clampZoom = (val: number) => Math.max(0.4, Math.min(3.0, Math.round(val * 100) / 100))

  useEffect(() => {
    if (!zoomed) return
    const trigger = document.activeElement
    lightboxStageRef.current?.closest('[role="dialog"]')?.querySelector("button")?.focus({preventScroll:true})
    setRelation(null)
    setZoomScale(1)
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault()
        setZoomed(false)
        return
      }
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === "+" || e.key === "=") {
        e.preventDefault()
        setZoomScale((z) => clampZoom(z + 0.2))
      } else if (e.key === "-") {
        e.preventDefault()
        setZoomScale((z) => clampZoom(z - 0.2))
      } else if (e.key === "0") {
        e.preventDefault()
        setZoomScale(1)
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => {
      window.removeEventListener("keydown", onKeyDown)
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({preventScroll:true})
    }
  }, [zoomed])

  useEffect(() => {
    const trimmed = chart.trim()
    if (!trimmed) {
      setSvgHtml("")
      setErrorMsg("图表内容为空")
      return
    }
    let cancelled = false
    setErrorMsg(null)

    const renderDiagram = async () => {
      try {
        // Mermaid measures in a temporary SVG outside the reader. Resolve the
        // actual glyphs first, then embed identical metrics in that SVG and its copies.
        const fontSize = labelSize + 2
        if (document.fonts) {
          await document.fonts.load(fontSize + "px " + diagramFont, trimmed).catch(() => [])
          await document.fonts.ready
        }
        if (cancelled) return
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: "base",
          look: "classic",
          themeVariables: {
            darkMode: isDark, background: paper, primaryColor: paper, primaryTextColor: ink,
            primaryBorderColor: accent, lineColor: accent, edgeLabelBackground: paper,
            fontSize: String(labelSize + 2) + "px",
          },
          suppressErrorRendering: true,
          fontSize: labelSize + 2,
          flowchart: { htmlLabels: true, nodeSpacing: 30, rankSpacing: 50, curve: "basis", padding: 12 },
          er: { fontSize: 14, entityPadding: 14 },
          sequence: { actorFontSize: 14, messageFontSize: 14 },
          fontFamily: diagramFont,
          themeCSS: `
            foreignObject div, foreignObject span, foreignObject p {
              font-family: ${diagramFont}; font-size: ${fontSize}px;
              line-height: 1.5; margin: 0; letter-spacing: normal;
              font-weight: 400; text-indent: 0; text-align: center;
            }
            g.node.default > rect.basic.label-container:not([rx]):not([ry]):not([style*=":"]) {
              rx: 7px; ry: 7px; filter: none;
            }
            .edgeLabel .labelBkg { background-color: ${paper}; }
            .edgeLabel p { color: ${ink}; background-color: ${paper}; }
          `,
        })
        // Pre-heal known silent visual glitches (e.g. flowchart ID["label"] inside stateDiagram-v2)
        const preHealed =
          /^stateDiagram(?:-v2)?\b/im.test(trimmed) && /\b[A-Za-z0-9_]+\s*\["[^"]+"\]/.test(trimmed)
            ? healMermaidSyntax(trimmed)
            : trimmed
        let effectiveChart = preHealed
        try {
          await mermaid.parse(effectiveChart)
        } catch {
          const healed = healMermaidSyntax(trimmed)
          if (healed && healed !== effectiveChart) {
            await mermaid.parse(healed)
            effectiveChart = healed
          } else {
            throw new Error("Mermaid 图表语法校验未通过")
          }
        }
        const uniqueId = `${renderId}-${Date.now().toString(36)}`
        const { svg } = await mermaid.render(uniqueId, effectiveChart)
        const safe = sanitizeMermaidSvg(svg)
        if (!cancelled) {
          setSvgHtml(safe)
          setErrorMsg(null)
        }
      } catch (err) {
        if (!cancelled) {
          setSvgHtml("")
          setErrorMsg(err instanceof Error ? err.message : "Mermaid 图表渲染失败")
        }
      }
    }

    void renderDiagram()
    return () => {
      cancelled = true
    }
  }, [chart, isDark, renderId, accent, paper, ink, labelSize])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(chart)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures
    }
  }

  const lightboxNode =
    zoomed && svgHtml ? (
      <div
        className="sn-v4-mermaid-lightbox"
        data-theme={isDark ? "dark" : "light"}
        role="dialog"
        aria-modal="true"
        aria-label={title ? `放大查看：${title}` : "放大查看结构图"}
        onClick={() => setZoomed(false)}
      >
        <div className="sn-v4-mermaid-lightbox-card" onClick={(e) => e.stopPropagation()}>
          <div className="sn-v4-mermaid-lightbox-head">
            <span className="sn-v4-mermaid-lightbox-title">
              <SafePlainMathContent content={title || "结构图"} as="span" />
            </span>
            <div className="sn-v4-mermaid-lightbox-tools">
              <button
                type="button"
                className="sn-v4-btn"
                aria-label="缩小"
                onClick={() => setZoomScale((z) => clampZoom(z - 0.2))}
              >
                -
              </button>
              <span className="sn-v4-mermaid-zoom-pct" data-testid="mermaid-zoom-pct">
                {Math.round(zoomScale * 100)}%
              </span>
              <button
                type="button"
                className="sn-v4-btn"
                aria-label="放大"
                onClick={() => setZoomScale((z) => clampZoom(z + 0.2))}
              >
                +
              </button>
              <button
                type="button"
                className="sn-v4-btn"
                onClick={() => {
                  const stage=lightboxStageRef.current
                  if(!stage)return
                  stage.scrollTo(0,0)
                  setZoomScale(Math.min((stage.clientWidth-48)/lightboxBaseWidth,(stage.clientHeight-48)*svgDims.width/(lightboxBaseWidth*svgDims.height),1))
                }}
              >
                适应
              </button>
              <button type="button" className="sn-v4-btn" onClick={()=>{setZoomScale(1);lightboxStageRef.current?.scrollTo(0,0)}}>复位</button>
              <button type="button" className="sn-v4-btn" onClick={() => setZoomed(false)}>
                关闭
              </button>
            </div>
          </div>
          {relation!==null && <div className="chart-pages">
            <button onClick={()=>traceEdge(false)}>定位起点</button>
            <span>连线 {relation+1}</span>
            <button onClick={()=>traceEdge(true)}>定位终点</button>
          </div>}
          <div
            onClick={event=>{
              const paths=Array.from(event.currentTarget.querySelectorAll("path.flowchart-link,path.relation,path.edge-thickness-normal"))
              const index=paths.indexOf(event.target as Element)
              paths.forEach((path,i)=>path.toggleAttribute("data-traced",i===index))
              setRelation(index<0?null:index)
            }}
            ref={(el) => {
              lightboxStageRef.current = el
              pinch.ref(el)
            }}
            data-plot-pinch={pinch["data-plot-pinch"]}
            className="sn-v4-mermaid-lightbox-stage"
            onMouseDown={(e) => {
              const stage = lightboxStageRef.current
              if (!stage) return
              dragRef.current = {
                active: true,
                startX: e.clientX,
                startY: e.clientY,
                scrollLeft: stage.scrollLeft,
                scrollTop: stage.scrollTop,
              }
            }}
            onMouseMove={(e) => {
              const stage = lightboxStageRef.current
              if (!stage || !dragRef.current.active) return
              stage.scrollLeft = dragRef.current.scrollLeft - (e.clientX - dragRef.current.startX)
              stage.scrollTop = dragRef.current.scrollTop - (e.clientY - dragRef.current.startY)
            }}
            onMouseUp={() => {
              dragRef.current.active = false
            }}
            onMouseLeave={() => {
              dragRef.current.active = false
            }}
          >
            <div
              className="sn-v4-mermaid-lightbox-canvas"
              style={{ width: `${Math.round(lightboxBaseWidth * zoomScale)}px` }}
              dangerouslySetInnerHTML={{ __html: svgHtml }}
            />
          </div>
        </div>
      </div>
    ) : null

  return (
    <section
      className="sn-v4-block sn-v4-mermaid"
      data-v4-component="MermaidDiagram"
      aria-label={title ? `结构图：${title}` : "Mermaid 结构图"}
    >
      <div className="sn-v4-block-head">
        <div className="sn-v4-block-title-row">
          <h4 className="sn-v4-block-title">
            <SafePlainMathContent content={title || "结构图"} as="span" />
          </h4>
        </div>
        <div className="sn-v4-block-actions sn-v4-ghost-actions">
          {svgHtml && <>
            <button type="button" className="sn-v4-ghost-btn" aria-label="减小图示比例" title="缩小图示"
              disabled={inlineStep <= -2} onClick={() => setInlineStep(s => s - 1)}><Minus size={15} /></button>
            <button type="button" className="sn-v4-ghost-btn" title="恢复原始比例" aria-label="恢复图示比例"
              disabled={!inlineStep} onClick={() => setInlineStep(0)}>{100 + inlineStep * 20}%</button>
            <button type="button" className="sn-v4-ghost-btn" aria-label="增加图示比例" title="增大图示"
              disabled={inlineStep >= 10} onClick={() => setInlineStep(s => s + 1)}><Plus size={15} /></button>
            <button type="button" className="sn-v4-ghost-btn" aria-label="放大" title="全屏查看"
              onClick={() => setZoomed(true)}><Maximize2 size={15} /></button>
          </>}
          <button
            type="button"
            className="sn-v4-ghost-btn"
            onClick={() => setShowSource((v) => !v)}
          >
            {showSource ? "隐藏源码" : "源码"}
          </button>
          <CopyMorphButton
            className="sn-v4-ghost-btn"
            label="复制"
            copiedLabel="已复制"
            copied={copied}
            onCopy={handleCopy}
          />
        </div>
      </div>

      {lightboxNode && typeof document !== "undefined" ? createPortal(lightboxNode, document.body) : lightboxNode}

      {errorMsg ? (
        <div className="sn-v4-degraded" role="note" data-mermaid-fallback="true">
          <p className="sn-v4-degraded-title">图表语法暂未通过校验（已局部降级）</p>
          <p className="sn-v4-degraded-msg">{errorMsg}</p>
          <pre className="sn-v4-source-pre">{chart}</pre>
        </div>
      ) : svgHtml ? (
        <>
          <WideTools always={scrollHint} className="sn-v4-mermaid-hint">
            <button type="button" className="sn-btn" onClick={()=>setZoomed(true)}>完整查看</button>
          </WideTools>
          <div
            ref={stageRef}
            className="sn-v4-mermaid-stage"
            role="img" tabIndex={0}
            aria-label={title || "Mermaid 图示"}
          >
            <div
              className="sn-v4-mermaid-svg-wrap"
              style={{ width: `${displayWidth}px` }}
              dangerouslySetInnerHTML={{ __html: svgHtml }}
            />
          </div>
        </>
      ) : (
        <div className="sn-v4-mermaid-loading" role="status">
          正在绘制结构图…
        </div>
      )}

      {showSource && !errorMsg && <pre className="sn-v4-source-pre">{chart}</pre>}
      {caption && (
        <p className="sn-v4-caption">
          <SafePlainMathContent content={caption} as="span" />
        </p>
      )}
    </section>
  )
}
