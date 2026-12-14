import { useId, useState } from "react"
import { ChevronDown, Lightbulb } from "lucide-react"
import { SafeMarkdownContent } from "../markdown"
import { Button } from "../../components/ui/button"

export function StudyHint({ hint }: { hint: string }) {
  const [open, setOpen] = useState(false)
  const contentId = useId()
  return (
    <div className="sn-study-hint">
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
