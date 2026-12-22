import { expect, test } from "vitest"
import { activeFusionNav, fusionLayout } from "./fusion"

test("Fusion breakpoints preserve wide mouse desktops", () => {
  expect([320,390,639,640,768,1023,1024,1180,1280,1440].map(w=>fusionLayout(w,false,true)))
    .toEqual(["phone","phone","phone","portrait","portrait","portrait","tablet","tablet","tablet","tablet"])
  expect(fusionLayout(390,false)).toBe("desktop")
  expect(fusionLayout(1440,true)).toBe("tablet")
})

test("Fusion nav highlights actual section for source reader, Forge subpages and tablet split", () => {
  expect(activeFusionNav({ mobilePane: "sources", leftRailTab: "sources", activeTabKind: "conversation", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("sources")
  expect(activeFusionNav({ mobilePane: "sources", leftRailTab: "conversations", activeTabKind: "conversation", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("main")
  expect(activeFusionNav({ mobilePane: "studio", leftRailTab: "sources", activeTabKind: "conversation", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("studio")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "studio", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("studio")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "conversation", forgePreviewVisible: true, dualSplitHasConversation: false })).toBe("studio")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "source", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("sources")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "reader-empty", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("sources")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "source", forgePreviewVisible: false, dualSplitHasConversation: true })).toBe("main")
  expect(activeFusionNav({ mobilePane: "main", leftRailTab: "sources", activeTabKind: "conversation", forgePreviewVisible: false, dualSplitHasConversation: false })).toBe("main")
})
