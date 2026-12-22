export type FusionNavSection = "sources" | "main" | "studio"

export function fusionLayout(width: number, coarse: boolean, preview = false) {
  if (!coarse && !preview) return "desktop"
  if (width < 640) return "phone"
  if (width < 1024) return "portrait"
  return "tablet"
}

export function activeFusionNav(params: {
  mobilePane: FusionNavSection
  leftRailTab: "sources" | "conversations"
  activeTabKind?: string | null
  forgePreviewVisible: boolean
  dualSplitHasConversation: boolean
}): FusionNavSection {
  if (params.mobilePane === "studio") return "studio"
  if (params.mobilePane === "sources") {
    return params.leftRailTab === "conversations" ? "main" : "sources"
  }
  if (params.forgePreviewVisible) return "studio"
  if (params.dualSplitHasConversation) return "main"
  if (params.activeTabKind === "studio") return "studio"
  if (params.activeTabKind === "source" || params.activeTabKind === "reader-empty") return "sources"
  return "main"
}
