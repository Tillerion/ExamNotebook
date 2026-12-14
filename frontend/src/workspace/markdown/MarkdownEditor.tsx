import { useEffect, useMemo, useState } from "react"
import CodeMirror from "@uiw/react-codemirror"
import { markdown } from "@codemirror/lang-markdown"
import { EditorView } from "@codemirror/view"
import { GFM } from "@lezer/markdown"
import { markdownLivePreview } from "./markdownLivePreview"
import "./markdownEditor.css"

const markdownLanguage = markdown({ extensions: GFM })
const rawExtensions = [markdownLanguage, EditorView.lineWrapping]
const previewExtensions = [...rawExtensions, markdownLivePreview]
const sourceSetup = {
  lineNumbers: true, foldGutter: true, highlightActiveLine: true,
  highlightSelectionMatches: true, autocompletion: false,
}
const liveSetup = { ...sourceSetup, lineNumbers: false, foldGutter: false, highlightActiveLine: false }

interface MarkdownEditorProps {
  value: string
  onChange: (next: string) => void
  onSaveShortcut?: () => void
  disabled?: boolean
  previewEnabled?: boolean
  label?: string
  testId?: string
}

function readWorkspaceDarkMode(): boolean {
  if (typeof document === "undefined") return false
  if (document.documentElement.getAttribute("data-theme") === "dark") return true
  const ws = document.querySelector(".sn-workspace")
  return ws?.getAttribute("data-theme") === "dark"
}

export default function MarkdownEditor({
  value,
  onChange,
  onSaveShortcut,
  disabled = false,
  previewEnabled = true,
  label = "Markdown 正文",
  testId = "source-markdown-editor",
}: MarkdownEditorProps) {
  const [isDark, setIsDark] = useState(() => readWorkspaceDarkMode())
  const [showSource, setShowSource] = useState(false)
  const live = previewEnabled && !showSource
  const extensions = useMemo(() => [
    ...(live ? previewExtensions : rawExtensions),
    EditorView.contentAttributes.of({ "aria-label": label }),
  ], [live, label])

  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return
    const sync = () => setIsDark(readWorkspaceDarkMode())
    sync()
    const obs = new MutationObserver(sync)
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] })
    const ws = document.querySelector(".sn-workspace")
    if (ws) {
      obs.observe(ws, { attributes: true, attributeFilter: ["data-theme"] })
    }
    return () => obs.disconnect()
  }, [])

  return (
    <div
      className={`sn-reader-cm-wrap${live ? " is-live-preview" : ""}`}
      data-testid={testId}
      onKeyDown={(e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
          e.preventDefault()
          if (onSaveShortcut) {
            e.stopPropagation()
            onSaveShortcut()
          }
        }
      }}
    >
      {previewEnabled && <div className="sn-reader-edit-display" role="group" aria-label="Markdown 编辑显示">
        <button type="button" className={`sn-reader-btn${!showSource ? " is-active" : ""}`}
          aria-pressed={!showSource} onClick={() => setShowSource(false)}>实时排版</button>
        <button type="button" className={`sn-reader-btn${showSource ? " is-active" : ""}`}
          aria-pressed={showSource} onClick={() => setShowSource(true)}>Markdown 源码</button>
      </div>}
      <CodeMirror
        className="sn-reader-code-mirror"
        value={value}
        theme={isDark ? "dark" : "light"}
        editable={!disabled}
        extensions={extensions}
        basicSetup={live ? liveSetup : sourceSetup}
        onChange={onChange}
      />
    </div>
  )
}
