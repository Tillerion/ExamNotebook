import { createContext, useContext } from "react"

// Park only expensive renderers. The owner keeps edits, selection and task subscriptions.
export const PaneActive = createContext(true)
export const usePaneActive = () => useContext(PaneActive)
