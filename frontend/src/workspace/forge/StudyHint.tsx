import { useId, useState, type ReactNode } from "react"
import { ChevronDown, Lightbulb } from "lucide-react"
import { SafeMarkdownContent } from "../markdown"
import { Button } from "../../components/ui/button"

export function StudyHint({ hint, extraAction }: { hint: string; extraAction?: ReactNode }) {
  const [open, setOpen] = useState(false)
  const contentId = useId()
  return (
    <div className="sn-study-hint">
      <div className="sn-study-hint-bar">
        <Button
          type="button"
          size="sm"
          variant="outline"
          aria-expanded={open}
          aria-controls={contentId}
          onClick={() => setOpen((value) => !value)}
        >
          <Lightbulb size={14} /> 提示{" "}
          <ChevronDown
            size={13}
            aria-hidden="true"
            className="sn-chevron-rot"
            data-open={open ? "true" : "false"}
          />
        </Button>
        {extraAction}
      </div>
      <div
        id={contentId}
        className="sn-disclosure-grid"
        data-open={open ? "true" : "false"}
        aria-hidden={!open}
      >
        <div className="sn-disclosure-inner">
          <div className="sn-study-hint-content">
            {open && <SafeMarkdownContent content={hint} />}
          </div>
        </div>
      </div>
    </div>
  )
}
