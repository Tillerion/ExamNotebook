import {GraphicPreview} from "../WideViewer"
import { useMemo, useState } from "react"
import { CopyMorphButton } from "../motion"
import { sanitizeStaticSvg } from "./safeSvg"

export interface SafeSvgPreviewProps {
  code: string
}

export function SafeSvgPreview({ code }: SafeSvgPreviewProps) {
  const result = useMemo(() => sanitizeStaticSvg(code), [code])
  const [showSource, setShowSource] = useState(false)
  const [copied, setCopied] = useState(false)

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures in restricted environments
    }
  }

  if (!result.ok) {
    return (
      <div className="sn-svg-preview is-fallback" data-svg-status="blocked">
        <div className="sn-svg-preview-head">
          <span className="sn-svg-preview-badge">SVG · 安全降级</span>
          <span className="sn-svg-preview-reason">{result.reason}</span>
          <CopyMorphButton
            className="sn-code-action-btn"
            label="复制源码"
            copiedLabel="已复制"
            copied={copied}
            onCopy={handleCopy}
          />
        </div>
        <pre className="sn-svg-source-pre">
          <code>{code}</code>
        </pre>
      </div>
    )
  }

  return (
    <div className="sn-svg-preview" data-svg-status="rendered">
      <div className="sn-svg-preview-head">
        <span className="sn-svg-preview-badge">SVG 矢量预览</span>
        <div className="sn-svg-preview-actions">
          <button
            type="button"
            className="sn-code-action-btn"
            aria-expanded={showSource}
            onClick={() => setShowSource((v) => !v)}
          >
            {showSource ? "收起源码" : "查看源码"}
          </button>
          <CopyMorphButton
            className="sn-code-action-btn"
            label="复制源码"
            copiedLabel="已复制"
            copied={copied}
            onCopy={handleCopy}
          />
        </div>
      </div>

      <GraphicPreview>
        <div
          className="sn-svg-preview-stage"
          role="img"
          aria-label="已安全校验的 SVG 静态图形"
          dangerouslySetInnerHTML={{ __html: result.svg }}
        />
      </GraphicPreview>

      {showSource && (
        <pre className="sn-svg-source-pre">
          <code>{code}</code>
        </pre>
      )}
    </div>
  )
}
