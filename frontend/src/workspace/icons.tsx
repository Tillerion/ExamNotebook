import type { CSSProperties } from "react"
import {
  Activity,
  Archive,
  ArrowUp,
  BarChart3,
  BookOpen,
  Bookmark,
  Brain,
  ChevronDown,
  ChevronRight,
  Clock,
  FileBarChart2,
  FileCode2,
  FileSpreadsheet,
  FileText,
  Folder,
  FolderOpen,
  Globe,
  FolderPlus,
  GripVertical,
  Headphones,
  Image as ImageIcon,
  LayoutGrid,
  LibraryBig,
  Layers,
  ListChecks,
  Maximize2,
  MessageSquare,
  MessagesSquare,
  Moon,
  MoreVertical,
  NotebookPen,
  Palette,
  PanelLeft,
  PanelRight,
  Pencil,
  Pin,
  Plus,
  Presentation,
  RefreshCw,
  RotateCcw,
  ScrollText,
  SlidersHorizontal,
  Square,
  Sun,
  Upload,
  X,
  XCircle,
  ZoomIn,
  ZoomOut,
  Download,
} from "lucide-react"
import type { SourceKind } from "./sources/types"
import type { StudioItemKind } from "./studio/studioModel"

interface IconProps {
  size?: number
  className?: string
  style?: CSSProperties
}

function lucideProps(size: number, className?: string, color?: string, style?: CSSProperties) {
  return {
    size,
    strokeWidth: 1.8,
    "aria-hidden": true as const,
    className: className ? `sn-icon ${className}` : "sn-icon",
    style: {
      "--sn-icon-base": `${size}px`,
      ...(color ? { color } : {}),
      ...style,
    } as CSSProperties,
  }
}

export function IconChevronDown({ size = 14, className, style }: IconProps) {
  return <ChevronDown {...lucideProps(size, className, undefined, style)} />
}

export function IconChevronRight({ size = 14, className, style }: IconProps) {
  return <ChevronRight {...lucideProps(size, className, undefined, style)} />
}

export function IconPlus({ size = 15, className, style }: IconProps) {
  return <Plus {...lucideProps(size, className, undefined, style)} />
}

export function IconArrowUp({ size = 15, className, style }: IconProps) {
  return <ArrowUp {...lucideProps(size, className, undefined, style)} />
}

export function IconStop({ size = 13, className, style }: IconProps) {
  return <Square fill="currentColor" {...lucideProps(size, className, undefined, style)} />
}

export function IconEdit({ size = 15, className, style }: IconProps) {
  return <Pencil {...lucideProps(size, className, undefined, style)} />
}

export function IconArchive({ size = 15, className, style }: IconProps) {
  return <Archive {...lucideProps(size, className, undefined, style)} />
}

export function IconRestore({ size = 15, className, style }: IconProps) {
  return <RotateCcw {...lucideProps(size, className, undefined, style)} />
}

export function IconSettings({ size = 16, className, style }: IconProps) {
  return <SlidersHorizontal {...lucideProps(size, className, undefined, style)} />
}

export function IconPanelLeft({ size = 16, className, style }: IconProps) {
  return <PanelLeft {...lucideProps(size, className, undefined, style)} />
}

export function IconPanelRight({ size = 16, className, style }: IconProps) {
  return <PanelRight {...lucideProps(size, className, undefined, style)} />
}

export function IconClose({ size = 14, className, style }: IconProps) {
  return <X {...lucideProps(size, className, undefined, style)} />
}

export function IconMore({ size = 16, className, style }: IconProps) {
  return <MoreVertical {...lucideProps(size, className, undefined, style)} />
}

export function IconPin({
  size = 13,
  filled = false,
  className,
  style,
}: IconProps & { filled?: boolean }) {
  return (
    <Pin
      fill={filled ? "currentColor" : "none"}
      {...lucideProps(size, className, undefined, style)}
    />
  )
}

export function IconPalette({ size = 15, className, style }: IconProps) {
  return <Palette {...lucideProps(size, className, "#8b5cf6", style)} />
}

export function IconFolder({ size = 18, className, style }: IconProps) {
  return <Folder {...lucideProps(size, className, "#d97706", style)} />
}

export function IconFolderPlus({ size = 16, className, style }: IconProps) {
  return <FolderPlus {...lucideProps(size, className, "#d97706", style)} />
}

export function IconFolderNotes({ size = 17, className, style }: IconProps) {
  return <FolderOpen {...lucideProps(size, className, "#0d9488", style)} />
}

export function IconWorkspace({ size = 18, className, style }: IconProps) {
  return <LayoutGrid {...lucideProps(size, className, "#2563eb", style)} />
}

export function IconStudio({ size = 18, className, style }: IconProps) {
  return <LayoutGrid {...lucideProps(size, className, "#7c3aed", style)} />
}

export function IconBookOpen({ size = 15, className, style }: IconProps) {
  return <BookOpen {...lucideProps(size, className, "#0284c7", style)} />
}

export function IconNote({ size = 15, className, style }: IconProps) {
  return <NotebookPen {...lucideProps(size, className, "#0d9488", style)} />
}

export function IconChat({ size = 15, className, style }: IconProps) {
  return <MessageSquare {...lucideProps(size, className, "#2563eb", style)} />
}

export function IconChats({ size = 15, className, style }: IconProps) {
  return <MessagesSquare {...lucideProps(size, className, "#2563eb", style)} />
}

export function IconSun({ size = 15, className, style }: IconProps) {
  return <Sun {...lucideProps(size, className, "#f59e0b", style)} />
}

export function IconMoon({ size = 15, className, style }: IconProps) {
  return <Moon {...lucideProps(size, className, "#6366f1", style)} />
}

export function IconDownload({ size = 15, className, style }: IconProps) {
  return <Download {...lucideProps(size, className, undefined, style)} />
}

export function IconZoomIn({ size = 15, className, style }: IconProps) {
  return <ZoomIn {...lucideProps(size, className, undefined, style)} />
}

export function IconZoomOut({ size = 15, className, style }: IconProps) {
  return <ZoomOut {...lucideProps(size, className, undefined, style)} />
}

export function IconFitWindow({ size = 15, className, style }: IconProps) {
  return <Maximize2 {...lucideProps(size, className, undefined, style)} />
}

export function IconRefresh({ size = 14, className, style }: IconProps) {
  return <RefreshCw {...lucideProps(size, className, undefined, style)} />
}

export function IconUpload({ size = 15, className, style }: IconProps) {
  return <Upload {...lucideProps(size, className, undefined, style)} />
}

export function IconDragGrip({ size = 14, className, style }: IconProps) {
  return <GripVertical {...lucideProps(size, className, undefined, style)} />
}

const SOURCE_KIND_COLORS: Record<SourceKind, string> = {
  pdf: "var(--sn-icon-red, #dc2626)",
  markdown: "var(--sn-icon-blue, #6366f1)",
  document: "var(--sn-icon-blue, #2563eb)",
  presentation: "var(--sn-icon-amber, #ea580c)",
  spreadsheet: "var(--sn-icon-green, #16a34a)",
  image: "var(--sn-icon-green, #0d9488)",
  text: "#64748b",
}

export function SourceKindIcon({
  kind,
  size = 16,
  className,
  style,
}: {
  kind: SourceKind
  size?: number
  className?: string
  style?: CSSProperties
}) {
  const cls = `sn-file-icon sn-file-icon-${kind}${className ? ` ${className}` : ""}`
  const color = SOURCE_KIND_COLORS[kind] ?? "#64748b"
  const props = lucideProps(size, cls, color, style)
  switch (kind) {
    case "pdf":
      return <FileText {...props} />
    case "image":
      return <ImageIcon {...props} />
    case "spreadsheet":
      return <FileSpreadsheet {...props} />
    case "presentation":
      return <Presentation {...props} />
    case "document":
      return <ScrollText {...props} />
    case "markdown":
      return <FileCode2 {...props} />
    case "text":
    default:
      return <FileText {...props} />
  }
}

export function StudioKindIcon({
  kind,
  size = 16,
  className,
  style,
}: {
  kind: StudioItemKind
  size?: number
  className?: string
  style?: CSSProperties
}) {
  const cls = `sn-studio-icon sn-studio-icon-${kind}${className ? ` ${className}` : ""}`
  switch (kind) {
    case "course-overview":
      return <LibraryBig {...lucideProps(size, cls, "var(--sn-icon-blue, #0284c7)", style)} />
    case "course-memories":
      return <Clock {...lucideProps(size, cls, "var(--sn-icon-purple, #8b5cf6)", style)} />
    case "workspace-status":
      return <Activity {...lucideProps(size, cls, "var(--sn-icon-green, #0d9488)", style)} />
    case "forge-library":
      return <FolderOpen {...lucideProps(size, cls, "var(--sn-icon-blue, #2563eb)", style)} />
    case "exam-paper":
      return <FileText {...lucideProps(size, cls, "var(--sn-icon-blue, #2563eb)", style)} />
    case "mistakes":
      return <XCircle {...lucideProps(size, cls, "var(--sn-icon-red, #dc2626)", style)} />
    case "bookmarks":
      return <Bookmark {...lucideProps(size, cls, "var(--sn-icon-amber, #d97706)", style)} />
    case "analytics":
      return <BarChart3 {...lucideProps(size, cls, "var(--sn-icon-green, #16a34a)", style)} />
    case "quiz":
      return <ListChecks {...lucideProps(size, cls, "var(--sn-quiz-icon, #6856a8)", style)} />
    case "report":
      return <FileBarChart2 {...lucideProps(size, cls, "var(--sn-icon-red, #db2777)", style)} />
    case "flashcards":
      return <Layers {...lucideProps(size, cls, "var(--sn-card-icon, #a56817)", style)} />
    case "slides":
      return <Presentation {...lucideProps(size, cls, "var(--sn-icon-purple, #c026d3)", style)} />
    case "audio":
      return <Headphones {...lucideProps(size, cls, "var(--sn-icon-blue, #4f46e5)", style)} />
    case "study-book":
      return <BookOpen {...lucideProps(size, cls, "var(--sn-icon-green, #059669)", style)} />
    case "interactive-html":
      return <Globe {...lucideProps(size, cls, "var(--sn-icon-blue, #0891b2)", style)} />
    case "mindmap":
    default:
      return <Brain {...lucideProps(size, cls, "var(--sn-icon-purple, #7c3aed)", style)} />
  }
}
