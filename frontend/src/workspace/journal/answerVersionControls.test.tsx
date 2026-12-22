// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  formatVersionStyleTag,
  REGENERATE_STYLE_OPTIONS,
  regenerateConversationMessage,
  switchMessageActiveVersion,
} from "./api"
import { AnswerRegenerateMenu, AnswerVersionSwitcher } from "./AnswerVersionControls"
import type { MessageVersionSnapshot, TurnStreamEvent } from "./types"

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => {
    root.unmount()
  })
  container.remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("AnswerRegenerateMenu (5-style regenerate popover)", () => {
  it("opens 5 compact regenerate styles and invokes onSelectStyle directly", () => {
    const onSelectStyle = vi.fn()
    act(() => {
      root.render(
        <AnswerRegenerateMenu
          messageId="msg-1"
          onSelectStyle={onSelectStyle}
        />,
      )
    })

    const trigger = container.querySelector('[data-testid="regen-trigger-msg-1"]') as HTMLButtonElement
    expect(trigger).not.toBeNull()
    expect(container.querySelector('[data-testid="regen-menu-msg-1"]')).toBeNull()

    act(() => {
      trigger.click()
    })

    const menu = container.querySelector('[data-testid="regen-menu-msg-1"]')
    expect(menu).not.toBeNull()
    const options = Array.from(menu!.querySelectorAll('[role="menuitem"]'))
    expect(options).toHaveLength(5)
    expect(REGENERATE_STYLE_OPTIONS.map((o) => o.id)).toEqual([
      "retry",
      "shorter",
      "detailed",
      "simpler",
      "rigorous",
    ])
    expect(options.map((el) => el.querySelector(".sn-regen-option-label")?.textContent)).toEqual([
      "直接重试",
      "更简短",
      "更详尽",
      "更直白",
      "更严谨",
    ])

    const simplerBtn = menu!.querySelector('[data-testid="regen-option-simpler"]') as HTMLButtonElement
    act(() => {
      simplerBtn.click()
    })

    expect(onSelectStyle).toHaveBeenCalledTimes(1)
    expect(onSelectStyle).toHaveBeenCalledWith("msg-1", "simpler")
    expect(container.querySelector('[data-testid="regen-menu-msg-1"]')).toBeNull()
  })

  it("closes popover on Escape key and outside click", () => {
    act(() => {
      root.render(
        <AnswerRegenerateMenu
          messageId="msg-esc"
          onSelectStyle={vi.fn()}
        />,
      )
    })
    const trigger = container.querySelector('[data-testid="regen-trigger-msg-esc"]') as HTMLButtonElement
    act(() => {
      trigger.click()
    })
    expect(container.querySelector('[data-testid="regen-menu-msg-esc"]')).not.toBeNull()

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))
    })
    expect(container.querySelector('[data-testid="regen-menu-msg-esc"]')).toBeNull()

    act(() => {
      trigger.click()
    })
    expect(container.querySelector('[data-testid="regen-menu-msg-esc"]')).not.toBeNull()
    act(() => {
      document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }))
    })
    expect(container.querySelector('[data-testid="regen-menu-msg-esc"]')).toBeNull()
  })
})

describe("AnswerVersionSwitcher (< 1 / 2 >)", () => {
  const sampleVersions: MessageVersionSnapshot[] = [
    {
      version_index: 0,
      style: "original",
      content_json: { text: "原版内容" },
      created_at: "2026-12-16T10:00:00Z",
    },
    {
      version_index: 1,
      style: "simpler",
      content_json: { text: "直白版内容" },
      created_at: "2026-12-16T10:01:00Z",
    },
  ]

  it("renders nothing when message has fewer than 2 versions", () => {
    act(() => {
      root.render(
        <AnswerVersionSwitcher
          messageId="msg-single"
          versions={[sampleVersions[0]]}
          activeVersionIndex={0}
          onSelectVersion={vi.fn()}
        />,
      )
    })
    expect(container.querySelector('[data-testid="version-switcher-msg-single"]')).toBeNull()
  })

  it("displays < 2 / 2 > with style tag and switches prev/next versions", () => {
    const onSelectVersion = vi.fn()
    act(() => {
      root.render(
        <AnswerVersionSwitcher
          messageId="msg-multi"
          versions={sampleVersions}
          activeVersionIndex={1}
          onSelectVersion={onSelectVersion}
        />,
      )
    })

    const counter = container.querySelector('[data-testid="version-counter-msg-multi"]')
    expect(counter?.textContent?.trim()).toBe("2 / 2")
    const tag = container.querySelector(".sn-version-style-tag")
    expect(tag?.textContent).toBe("更直白")
    expect(formatVersionStyleTag("original")).toBe("原版")
    expect(formatVersionStyleTag("rigorous")).toBe("更严谨")

    const prevBtn = container.querySelector('button[aria-label="上一版本"]') as HTMLButtonElement
    const nextBtn = container.querySelector('button[aria-label="下一版本"]') as HTMLButtonElement
    expect(prevBtn.disabled).toBe(false)
    expect(nextBtn.disabled).toBe(true)

    act(() => {
      prevBtn.click()
    })
    expect(onSelectVersion).toHaveBeenCalledWith("msg-multi", 0)
  })
})

describe("regenerate and active-version HTTP client contracts", () => {
  it("PATCHes active-version endpoint with workspace action header", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: "m-2",
          conversation_id: "c-1",
          position: 2,
          role: "assistant",
          content_json: { text: "原版内容" },
          active_version_index: 0,
          versions: [],
          created_at: "2026-12-16T10:00:00Z",
          status: "complete",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    )
    vi.stubGlobal("fetch", fetchMock)

    await switchMessageActiveVersion("nb-1", "c-1", "m-2", 0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe("/api/v1/notebooks/nb-1/conversations/c-1/messages/m-2/active-version")
    expect(init.method).toBe("PATCH")
    expect(init.headers["X-ExamNotebook-Action"]).toBe("workspace")
    expect(JSON.parse(init.body)).toEqual({ version_index: 0 })
  })

  it("POSTs regenerate endpoint and streams delta + completed events in-place", async () => {
    const runId = "11111111-2222-3333-4444-555555555555"
    const sseBody = [
      `event: status`,
      `data: ${JSON.stringify({ run_id: runId, stage: "answering" })}`,
      ``,
      `event: delta`,
      `data: ${JSON.stringify({ run_id: runId, text: "更直白的讲解" })}`,
      ``,
      `event: completed`,
      `data: ${JSON.stringify({
        run_id: runId,
        messages: [
          {
            id: "u-1",
            conversation_id: "c-1",
            position: 1,
            role: "user",
            content_json: { text: "解释贝叶斯" },
            created_at: "2026-12-16T10:00:00Z",
            status: "complete",
          },
          {
            id: "a-1",
            conversation_id: "c-1",
            position: 2,
            role: "assistant",
            content_json: { text: "更直白的讲解" },
            active_version_index: 1,
            versions: [
              {
                version_index: 0,
                style: "original",
                content_json: { text: "初版讲解" },
                created_at: "2026-12-16T10:00:00Z",
              },
              {
                version_index: 1,
                style: "simpler",
                content_json: { text: "更直白的讲解" },
                created_at: "2026-12-16T10:01:00Z",
              },
            ],
            created_at: "2026-12-16T10:00:00Z",
            status: "complete",
          },
        ],
      })}`,
      ``,
      ``,
    ].join("\n")

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(sseBody, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    )
    vi.stubGlobal("fetch", fetchMock)

    const seen: TurnStreamEvent[] = []
    const controller = new AbortController()
    const outcome = await regenerateConversationMessage({
      notebookId: "nb-1",
      conversationId: "c-1",
      messageId: "a-1",
      input: { run_id: runId, style: "simpler", provider: "hub", response_format: "v4" },
      signal: controller.signal,
      onEvent: (evt) => seen.push(evt),
    })

    expect(outcome).toEqual({ outcome: "terminal" })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe("/api/v1/notebooks/nb-1/conversations/c-1/messages/a-1/regenerate")
    expect(init.method).toBe("POST")
    expect(JSON.parse(init.body)).toMatchObject({ run_id: runId, style: "simpler" })
    expect(seen.map((e) => e.event)).toEqual(["status", "delta", "completed"])
  })
})
