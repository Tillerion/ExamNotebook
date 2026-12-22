import type { ReactNode, RefObject } from "react"

export type WorkspaceSnapEdge = "left" | "right" | "top" | "bottom"

export type WorkspaceTabDrop =
  | {
      notebookId: string
      kind: "reorder"
      tabId: string
      targetTabId: string
      placement: "before" | "after"
    }
  | {
      notebookId: string
      kind: "snap"
      tabId: string
      edge: WorkspaceSnapEdge
      targetPane?: 0 | 1
    }

export interface WorkspaceTabDragLayerProps {
  rootRef: RefObject<HTMLDivElement | null>
  notebookId: string | null
  enabled: boolean
  splitEnabled: boolean
  onDrop: (drop: WorkspaceTabDrop) => void
}

export type WorkspaceTabZoomAction = "in" | "out" | "reset"

export interface WorkspaceTabZoomCommand {
  id: number
  action: WorkspaceTabZoomAction
}

export interface WorkspaceTabZoomBoundaryProps {
  messagesOnly?: boolean
  tabId: string
  enabled: boolean
  command?: WorkspaceTabZoomCommand
  children: ReactNode
}
