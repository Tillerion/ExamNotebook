import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test } from "vitest"
import { clearAllSourceCache, setCachedSources } from "../sources/sourceCache"
import { SourceReader } from "../sources/SourceReader"
import type { WorkspaceTabZoomBoundaryProps } from "./tabInteractionContracts"
import { TabZoomBoundary } from "./TabZoomBoundary"
import {
  applyGenericZoomCommand,
  clampGenericZoom,
  computeGenericWheelZoom,
  computePinchTargetScale,
  computeTouchDistance,
  evaluatePinchGestureMove,
  GENERIC_ZOOM_DEFAULT,
  GENERIC_ZOOM_MAX,
  GENERIC_ZOOM_MIN,
  getSameHostTwoTouchPair,
  type PinchGestureState,
  shouldInterceptCtrlWheel,
  shouldProcessZoomCommand,
  snapScaleToLevels,
  stepGenericZoom,
} from "./tabZoomModel"

afterEach(() => {
  clearAllSourceCache()
})

describe("tabZoomModel production helpers", () => {
  test("clamps generic zoom strictly to 50%-200% and handles invalid inputs", () => {
    expect(GENERIC_ZOOM_MIN).toBe(0.5)
    expect(GENERIC_ZOOM_MAX).toBe(2)
    expect(GENERIC_ZOOM_DEFAULT).toBe(1)

    expect(clampGenericZoom(0.1)).toBe(0.5)
    expect(clampGenericZoom(0.49)).toBe(0.5)
    expect(clampGenericZoom(0.5)).toBe(0.5)
    expect(clampGenericZoom(1.254)).toBe(1.25)
    expect(clampGenericZoom(2)).toBe(2)
    expect(clampGenericZoom(3.4)).toBe(2)
    expect(clampGenericZoom(Number.NaN)).toBe(1)
    expect(clampGenericZoom(Number.POSITIVE_INFINITY)).toBe(1)
  })

  test("steps generic zoom in/out/reset with bounds and wheel conversion", () => {
    expect(stepGenericZoom(1, "in")).toBe(1.1)
    expect(stepGenericZoom(2, "in")).toBe(2)
    expect(stepGenericZoom(1, "out")).toBe(0.9)
    expect(stepGenericZoom(0.5, "out")).toBe(0.5)

    expect(applyGenericZoomCommand(1, "in")).toBe(1.1)
    expect(applyGenericZoomCommand(1.1, "out")).toBe(1)
    expect(applyGenericZoomCommand(1.8, "reset")).toBe(1)
    expect(applyGenericZoomCommand(1, "reset")).toBe(1)

    expect(computeGenericWheelZoom(1, -100, 0)).toBe(1.1)
    expect(computeGenericWheelZoom(1, 100, 0)).toBe(0.9)
    expect(computeGenericWheelZoom(1.95, -200, 0)).toBe(2)
    expect(computeGenericWheelZoom(0.55, 200, 0)).toBe(0.5)
    expect(computeGenericWheelZoom(1, -3, 1)).toBeGreaterThan(1)
  })

  test("enforces unique increasing command.id deduplication", () => {
    expect(shouldProcessZoomCommand(null, undefined)).toBe(false)
    expect(shouldProcessZoomCommand(null, { id: 0, action: "in" })).toBe(true)
    expect(shouldProcessZoomCommand(0, { id: 0, action: "in" })).toBe(false)
    expect(shouldProcessZoomCommand(1, { id: 1, action: "in" })).toBe(false)
    expect(shouldProcessZoomCommand(2, { id: 1, action: "reset" })).toBe(false)
    expect(shouldProcessZoomCommand(2, { id: 3, action: "reset" })).toBe(true)
  })

  test("never intercepts non-cancelable Ctrl+wheel, non-Ctrl wheel, or zero-delta wheel", () => {
    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: true,
        cancelable: true,
        defaultPrevented: false,
        deltaY: -100,
        deltaMode: 0,
      }),
    ).toBe(true)

    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: true,
        cancelable: false,
        defaultPrevented: false,
        deltaY: -100,
        deltaMode: 0,
      }),
    ).toBe(false)

    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: false,
        cancelable: true,
        defaultPrevented: false,
        deltaY: -100,
        deltaMode: 0,
      }),
    ).toBe(false)

    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: true,
        cancelable: true,
        defaultPrevented: true,
        deltaY: -100,
        deltaMode: 0,
      }),
    ).toBe(false)

    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: true,
        cancelable: true,
        defaultPrevented: false,
        deltaY: 0,
        deltaMode: 0,
      }),
    ).toBe(false)

    expect(
      shouldInterceptCtrlWheel({
        ctrlKey: true,
        altKey: true,
        cancelable: true,
        defaultPrevented: false,
        deltaY: -100,
        deltaMode: 0,
      }),
    ).toBe(false)
  })

  test("intercepts only when total active touches is 2 and both started in the same host", () => {
    const childA = { id: "childA", nodeType: 1 } as unknown as Node
    const childB = { id: "childB", nodeType: 1 } as unknown as Node
    const outside = { id: "outside", nodeType: 1 } as unknown as Node
    const nonNodeTarget = {} as unknown as EventTarget
    const hostA = {
      nodeType: 1,
      contains: (node: Node | null) =>
        node === hostA || node === childA || node === childB,
    } as unknown as Node

    const sameHost = getSameHostTwoTouchPair(
      [
        { identifier: 1, target: childA as unknown as EventTarget },
        { identifier: 2, target: childB as unknown as EventTarget },
      ],
      hostA,
    )
    expect(sameHost).not.toBeNull()
    expect(sameHost).toHaveLength(2)

    // Single touch -> null
    expect(
      getSameHostTwoTouchPair(
        [{ identifier: 1, target: childA as unknown as EventTarget }],
        hostA,
      ),
    ).toBeNull()

    // One inside + one outside -> null
    expect(
      getSameHostTwoTouchPair(
        [
          { identifier: 1, target: childA as unknown as EventTarget },
          { identifier: 2, target: outside as unknown as EventTarget },
        ],
        hostA,
      ),
    ).toBeNull()

    // Two inside + third touch outside -> null (do not capture browser gestures)
    expect(
      getSameHostTwoTouchPair(
        [
          { identifier: 1, target: childA as unknown as EventTarget },
          { identifier: 2, target: childB as unknown as EventTarget },
          { identifier: 3, target: outside as unknown as EventTarget },
        ],
        hostA,
      ),
    ).toBeNull()

    // Non-Node EventTarget -> null without throwing
    expect(
      getSameHostTwoTouchPair(
        [
          { identifier: 1, target: childA as unknown as EventTarget },
          { identifier: 2, target: nonNodeTarget },
        ],
        hostA,
      ),
    ).toBeNull()
  })

  test("evaluates shared pinch threshold, re-anchoring, and native level snapping", () => {
    expect(
      computeTouchDistance({ clientX: 0, clientY: 0 }, { clientX: 30, clientY: 40 }),
    ).toBe(50)
    expect(computePinchTargetScale(1, 100, 150)).toBeCloseTo(1.5, 4)
    expect(computePinchTargetScale(1.25, 0, 100)).toBe(1.25)

    const gesture: PinchGestureState = {
      idA: 1,
      idB: 2,
      startDist: 2,
      startScale: 1,
      activated: false,
    }
    // Re-anchors tiny initial distance once fingers separate
    expect(
      evaluatePinchGestureMove(
        gesture,
        { clientX: 0, clientY: 0 },
        { clientX: 100, clientY: 0 },
      ),
    ).toBeNull()
    expect(gesture.startDist).toBe(100)

    // Below 4% activation threshold stays inactive
    expect(
      evaluatePinchGestureMove(
        gesture,
        { clientX: 0, clientY: 0 },
        { clientX: 102, clientY: 0 },
      ),
    ).toBeNull()
    expect(gesture.activated).toBe(false)

    // Beyond threshold activates and returns target scale
    const target = evaluatePinchGestureMove(
      gesture,
      { clientX: 0, clientY: 0 },
      { clientX: 150, clientY: 0 },
    )
    expect(gesture.activated).toBe(true)
    expect(target).toBeCloseTo(1.5, 4)

    const pdfLevels = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5]
    expect(snapScaleToLevels(0.2, pdfLevels)).toBe(0.5)
    expect(snapScaleToLevels(1.2, pdfLevels)).toBe(1.25)
    expect(snapScaleToLevels(1.9, pdfLevels)).toBe(2)
    expect(snapScaleToLevels(4.0, pdfLevels)).toBe(2.5)

    const imageLevels = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]
    expect(snapScaleToLevels(0.1, imageLevels)).toBe(0.25)
    expect(snapScaleToLevels(2.6, imageLevels)).toBe(3)
    expect(snapScaleToLevels(5.0, imageLevels)).toBe(4)
  })
})

describe("TabZoomBoundary SSR contract", () => {
  test("renders children with matching WorkspaceTabZoomBoundaryProps markers", () => {
    const props: WorkspaceTabZoomBoundaryProps = {
      tabId: "notes",
      enabled: true,
      command: { id: 1, action: "in" },
      children: createElement("div", { className: "child-marker" }, "内容"),
    }
    const html = renderToStaticMarkup(createElement(TabZoomBoundary, props))
    expect(html).toContain('data-tab-zoom-id="notes"')
    expect(html).toContain('data-tab-zoom-enabled="true"')
    expect(html).toContain('data-tab-zoom-mode="generic"')
    expect(html).toContain("child-marker")
    expect(html).toContain("内容")
  })

  test("renders SourceReader image and markdown inside TabZoomBoundary cleanly", () => {
    setCachedSources("nb-zoom", [
      {
        id: "img-1",
        notebook_id: "nb-zoom",
        filename: "pic.png",
        mime: "image/png",
        size: 120,
        sha256: "aaa",
        created_at: "2026-11-25T10:00:00Z",
        version: 1,
        index_status: "not_indexed",
        kind: "image",
      },
      {
        id: "md-1",
        notebook_id: "nb-zoom",
        filename: "note.md",
        mime: "text/markdown",
        size: 120,
        sha256: "bbb",
        created_at: "2026-11-25T10:00:00Z",
        version: 1,
        index_status: "not_indexed",
        kind: "markdown",
      },
    ])

    const imgHtml = renderToStaticMarkup(
      createElement(TabZoomBoundary, {
        tabId: "source:img-1",
        enabled: true,
        children: createElement(SourceReader, {
          notebookId: "nb-zoom",
          sourceId: "img-1",
        }),
      }),
    )
    expect(imgHtml).toContain("pic.png")
    expect(imgHtml).toContain("适应窗口")

    const mdHtml = renderToStaticMarkup(
      createElement(TabZoomBoundary, {
        tabId: "source:md-1",
        enabled: false,
        children: createElement(SourceReader, {
          notebookId: "nb-zoom",
          sourceId: "md-1",
        }),
      }),
    )
    expect(mdHtml).toContain('data-tab-zoom-enabled="false"')
    expect(mdHtml).toContain("note.md")
  })
})
