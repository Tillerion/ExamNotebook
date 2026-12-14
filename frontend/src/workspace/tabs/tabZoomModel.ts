import type {
  WorkspaceTabZoomAction,
  WorkspaceTabZoomCommand,
} from "./tabInteractionContracts"

export const GENERIC_ZOOM_MIN = 0.5
export const GENERIC_ZOOM_MAX = 2
export const GENERIC_ZOOM_DEFAULT = 1
export const GENERIC_ZOOM_STEP = 0.1
export const PINCH_ACTIVATION_THRESHOLD = 0.04
export const MIN_PINCH_ANCHOR_DISTANCE = 4

export interface WheelCheckInput {
  ctrlKey: boolean
  altKey?: boolean
  metaKey?: boolean
  cancelable: boolean
  defaultPrevented: boolean
  deltaY: number
  deltaMode: number
}

export interface PinchGestureState {
  idA: number
  idB: number
  startDist: number
  startScale: number
  activated: boolean
}

export function clampRawGenericZoom(value: number): number {
  if (!Number.isFinite(value)) return GENERIC_ZOOM_DEFAULT
  return Math.min(GENERIC_ZOOM_MAX, Math.max(GENERIC_ZOOM_MIN, value))
}

export function clampGenericZoom(value: number): number {
  const clamped = clampRawGenericZoom(value)
  return Math.round(clamped * 100) / 100
}

export function stepGenericZoom(
  current: number,
  direction: "in" | "out",
): number {
  const base = clampGenericZoom(current)
  const delta = direction === "in" ? GENERIC_ZOOM_STEP : -GENERIC_ZOOM_STEP
  return clampGenericZoom(base + delta)
}

export function applyGenericZoomCommand(
  current: number,
  action: WorkspaceTabZoomAction,
): number {
  if (action === "in") return stepGenericZoom(current, "in")
  if (action === "out") return stepGenericZoom(current, "out")
  return GENERIC_ZOOM_DEFAULT
}

export function shouldProcessZoomCommand(
  lastProcessedId: number | null,
  command: WorkspaceTabZoomCommand | undefined,
): command is WorkspaceTabZoomCommand {
  if (!command || !Number.isFinite(command.id)) {
    return false
  }
  return lastProcessedId === null || command.id > lastProcessedId
}

export function wheelDeltaToPixels(deltaY: number, deltaMode: number): number {
  if (!Number.isFinite(deltaY)) return 0
  if (deltaMode === 1) return deltaY * 33
  if (deltaMode === 2) return deltaY * 400
  return deltaY
}

export function computeGenericWheelZoom(
  current: number,
  deltaY: number,
  deltaMode: number,
): number {
  const px = wheelDeltaToPixels(deltaY, deltaMode)
  return clampGenericZoom(clampRawGenericZoom(current) - px * 0.001)
}

export function shouldInterceptCtrlWheel(event: WheelCheckInput): boolean {
  if (!event.ctrlKey || event.altKey || event.metaKey) {
    return false
  }
  // Never intercept a Ctrl+wheel event that cannot be canceled, because browser page-zoom would also run.
  if (!event.cancelable || event.defaultPrevented) {
    return false
  }
  const px = wheelDeltaToPixels(event.deltaY, event.deltaMode)
  return Number.isFinite(px) && px !== 0
}

/**
 * Returns the active two-touch pair only when total active touches is exactly 2
 * and both touches originated inside the given content host.
 * If a third touch exists anywhere (even outside the host), returns null so browser gestures are not captured.
 */
export function getSameHostTwoTouchPair<
  T extends { target: EventTarget | null },
>(touches: ArrayLike<T>, host: Node): [T, T] | null {
  if (touches.length !== 2) {
    return null
  }
  const first = touches[0]
  const second = touches[1]
  if (
    !first?.target ||
    !second?.target ||
    typeof (first.target as Node).nodeType !== "number" ||
    typeof (second.target as Node).nodeType !== "number"
  ) {
    return null
  }
  if (!host.contains(first.target as Node) || !host.contains(second.target as Node)) {
    return null
  }
  return [first, second]
}

export function computeTouchDistance(
  p1: { clientX: number; clientY: number },
  p2: { clientX: number; clientY: number },
): number {
  const dx = p2.clientX - p1.clientX
  const dy = p2.clientY - p1.clientY
  return Math.hypot(dx, dy)
}

export function computePinchTargetScale(
  startScale: number,
  startDistance: number,
  currentDistance: number,
): number {
  if (
    !Number.isFinite(startScale) ||
    startScale <= 0 ||
    !Number.isFinite(startDistance) ||
    startDistance <= 0 ||
    !Number.isFinite(currentDistance) ||
    currentDistance <= 0
  ) {
    return Number.isFinite(startScale) && startScale > 0
      ? startScale
      : GENERIC_ZOOM_DEFAULT
  }
  return startScale * (currentDistance / startDistance)
}

export function evaluatePinchGestureMove(
  gesture: PinchGestureState,
  pA: { clientX: number; clientY: number },
  pB: { clientX: number; clientY: number },
): number | null {
  const currentDist = computeTouchDistance(pA, pB)
  if (gesture.startDist < MIN_PINCH_ANCHOR_DISTANCE) {
    if (currentDist >= MIN_PINCH_ANCHOR_DISTANCE) {
      gesture.startDist = currentDist
    }
    return null
  }
  if (!gesture.activated) {
    if (Math.abs(currentDist / gesture.startDist - 1) < PINCH_ACTIVATION_THRESHOLD) {
      return null
    }
    gesture.activated = true
  }
  return computePinchTargetScale(
    gesture.startScale,
    gesture.startDist,
    currentDist,
  )
}

/**
 * Snap continuous pinch target scale to discrete reader levels using geometric midpoints.
 */
export function snapScaleToLevels(
  targetScale: number,
  levels: readonly number[],
): number {
  if (levels.length === 0) return GENERIC_ZOOM_DEFAULT
  if (!Number.isFinite(targetScale) || targetScale <= levels[0]) {
    return levels[0]
  }
  const last = levels[levels.length - 1]
  if (targetScale >= last) {
    return last
  }
  for (let i = 0; i < levels.length - 1; i += 1) {
    const low = levels[i]
    const high = levels[i + 1]
    const midpoint = Math.sqrt(low * high)
    if (targetScale < midpoint) {
      return low
    }
  }
  return last
}
/** One standard wheel notch changes the view by twelve percent. */
export function wheelZoomFactor(deltaPx: number): number {
  return Math.exp(-deltaPx * Math.log(1.12) / 120)
}
