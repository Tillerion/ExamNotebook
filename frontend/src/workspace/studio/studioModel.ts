export type StudioItemKind =
  | "course-overview"
  | "course-memories"
  | "workspace-status"
  | "forge-library"
  | "exam-paper"
  | "quiz"
  | "mistakes"
  | "flashcards"
  | "report"
  | "mindmap"
  | "interactive-html"
  | "bookmarks"
  | "analytics"
  | "slides"
  | "audio"
  | "study-book"

export interface StudioNotebookSnapshot {
  id: string
  title: string
  description: string
  subject_category?: string
  exam_date?: string
  archived: boolean
  created_at: string
  updated_at: string
}

export interface StudioItem {
  id: string
  notebookId: string
  kind: StudioItemKind
  title: string
  subtitle: string
  iconKind: StudioItemKind
}

export const STUDIO_DRAG_MIME = "application/x-examnotebook-studio-item"

export function formatStudioTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const yyyy = date.getFullYear()
  const mm = String(date.getMonth() + 1).padStart(2, "0")
  const dd = String(date.getDate()).padStart(2, "0")
  const hh = String(date.getHours()).padStart(2, "0")
  const min = String(date.getMinutes()).padStart(2, "0")
  return `${yyyy}-${mm}-${dd} ${hh}:${min}`
}

export function buildCourseStudioItems(
  notebook: StudioNotebookSnapshot | null,
): StudioItem[] {
  if (!notebook || notebook.archived) {
    return []
  }
  return [
    {
      id: "exam-paper",
      notebookId: notebook.id,
      kind: "exam-paper",
      title: "模拟试卷",
      subtitle: "全真标准卷 / 训练卷 · 多轮提示词微调",
      iconKind: "exam-paper",
    },
    {
      id: "quiz",
      notebookId: notebook.id,
      kind: "quiz",
      title: "交互测验",
      subtitle: "即时刷题 · 模拟小测 · 错题重刷",
      iconKind: "quiz",
    },
    {
      id: "mistakes",
      notebookId: notebook.id,
      kind: "mistakes",
      title: "错题本",
      subtitle: "自动收录 · 重刷正确计数 · 手动移出",
      iconKind: "mistakes",
    },
    {
      id: "flashcards",
      notebookId: notebook.id,
      kind: "flashcards",
      title: "FSRS 闪卡盒",
      subtitle: "间隔重复复习 · 问答与挖空制卡",
      iconKind: "flashcards",
    },
    {
      id: "report",
      notebookId: notebook.id,
      kind: "report",
      title: "精选报告",
      subtitle: "考点精讲 · 公式速查 · 专题对比",
      iconKind: "report",
    },
    {
      id: "mindmap",
      notebookId: notebook.id,
      kind: "mindmap",
      title: "交互思维导图",
      subtitle: "节点追问 · 缩放折叠 · 导出 SVG/PNG",
      iconKind: "mindmap",
    },
    {
      id: "interactive-html",
      notebookId: notebook.id,
      kind: "interactive-html",
      title: "交互式网页",
      subtitle: "离线沙箱 · 动态模拟 · 交互讲义",
      iconKind: "interactive-html",
    },
    {
      id: "slides",
      notebookId: notebook.id,
      kind: "slides",
      title: "教学 PPT",
      subtitle: "16:9 放映 · .pptx + 高清 PDF 双导出",
      iconKind: "slides",
    },
    {
      id: "audio",
      notebookId: notebook.id,
      kind: "audio",
      title: "音频概览",
      subtitle: "双人播客 · 同步文稿 · 多引擎配音",
      iconKind: "audio",
    },
    {
      id: "study-book",
      notebookId: notebook.id,
      kind: "study-book",
      title: "精讲教材",
      subtitle: "按章渐进精讲 · 例题快检 · 活页装订",
      iconKind: "study-book",
    },
    {
      id: "bookmarks",
      notebookId: notebook.id,
      kind: "bookmarks",
      title: "收藏夹",
      subtitle: "阅读划词摘录与原件回跳",
      iconKind: "bookmarks",
    },
    {
      id: "analytics",
      notebookId: notebook.id,
      kind: "analytics",
      title: "学习数据分析",
      subtitle: "Pandas 正确率走势 · 薄弱点一键补强",
      iconKind: "analytics",
    },
    {
      id: "course-memories",
      notebookId: notebook.id,
      kind: "course-memories",
      title: "学情与路径",
      subtitle: "三层学情简报 · 概念图谱与冲刺路径",
      iconKind: "course-memories",
    },
    {
      id: "course-overview",
      notebookId: notebook.id,
      kind: "course-overview",
      title: "课程概览",
      subtitle: `${notebook.archived ? "已归档" : "进行中"} · ${formatStudioTimestamp(notebook.updated_at)}`,
      iconKind: "course-overview",
    },
    {
      id: "workspace-status",
      notebookId: notebook.id,
      kind: "workspace-status",
      title: "课程检查",
      subtitle: "来源索引、制作进度和模型配置",
      iconKind: "workspace-status",
    },
    {
      id: "forge-library",
      notebookId: notebook.id,
      kind: "forge-library",
      title: "已生成内容",
      subtitle: "浏览和归类本课成果",
      iconKind: "forge-library",
    },
  ]
}

export interface StudioDragPayload {
  notebookId: string
  itemId: string
}

export function serializeStudioDragPayload(
  item: Pick<StudioItem, "notebookId" | "id">,
): string {
  return JSON.stringify({
    notebookId: item.notebookId,
    itemId: item.id,
  } satisfies StudioDragPayload)
}

export function parseStudioDragPayload(
  raw: string,
  expectedNotebookId: string | null,
  scopedItems: readonly StudioItem[],
): StudioItem | null {
  if (!raw || !expectedNotebookId) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== "object") return null
    const record = parsed as Record<string, unknown>
    if (
      typeof record.notebookId !== "string" ||
      typeof record.itemId !== "string"
    ) {
      return null
    }
    if (record.notebookId !== expectedNotebookId) {
      return null
    }
    return (
      scopedItems.find(
        (item) =>
          item.id === record.itemId && item.notebookId === expectedNotebookId,
      ) ?? null
    )
  } catch {
    return null
  }
}
