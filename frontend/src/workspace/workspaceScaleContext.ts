import { createContext, useContext } from "react"
import type { UiScale } from "./preferences"

const WorkspaceScaleContext = createContext<UiScale>(1)

export const WorkspaceScaleProvider = WorkspaceScaleContext.Provider

export function useWorkspaceScale(): UiScale {
  return useContext(WorkspaceScaleContext)
}
