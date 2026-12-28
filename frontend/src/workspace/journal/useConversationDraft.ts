import { rememberPending } from "../../cloud/drafts"
import { storage as scopedStorage } from "../../cloud/client"
import { useCallback, useEffect, useState, useSyncExternalStore, type SetStateAction } from "react"

import { listPendingAttachments } from "./api"
import type { ChatAttachmentMeta } from "./types"

function readDraft(key: string): string {
  if (!key) return ""
  try {
    return scopedStorage("sessionStorage").getItem(key) ?? ""
  } catch {
    return ""
  }
}

// scopedStorage("sessionStorage") changes in this document do not emit a storage event.
// Only signal transitions between empty and non-empty, never share draft data.
const draftChange = "sn:conversation-draft-change"
function subscribeToDrafts(update: () => void) {
  window.addEventListener(draftChange, update)
  return () => window.removeEventListener(draftChange, update)
}

export function useHasConversationDraft(notebookId: string, conversationId: string) {
  const suffix = notebookId + ":" + conversationId
  return useSyncExternalStore(subscribeToDrafts, () =>
    Boolean(readDraft("sn.draft:" + suffix).trim() || readDraft("sn.pending:" + suffix)))
}

function persistDraft(key: string, value: string) {
  const changed = Boolean(readDraft(key).trim()) !== Boolean(value.trim())
  rememberPending(key, value)
  if (value) scopedStorage("sessionStorage").setItem(key, value)
  else scopedStorage("sessionStorage").removeItem(key)
  rememberPending(key, "")
  if (changed) window.dispatchEvent(new Event(draftChange))
}

export type DraftRecipient =
  | { provider: "hub"; providerId: string; model: string; revision?: string }
  | { provider: "responses"; model?: string }

// A tab can hold a different unsent draft from another tab of the same conversation.
export function loadDraftRecipient(notebookId: string, conversationId: string): DraftRecipient | null {
  try {
    const suffix = notebookId + ":" + conversationId
    const legacy = legacySubmission(suffix)
    if (!readDraft(`sn.draft:${notebookId}:${conversationId}`) &&
        !readDraft(`sn.pending:${notebookId}:${conversationId}`) && !legacy?.attachment_ids?.length) return null
    const data = JSON.parse(readDraft(`sn.recipient:${notebookId}:${conversationId}`) || "null")
    // An old tab could show a subscription primary without disclosing a backup.
    // Require a fresh choice after upgrading, even if it saved a concrete slug.
    if (legacy?.provider === "responses") return { provider: "responses" }
    if (legacy?.provider === "hub" && typeof legacy.provider_id === "string") {
      return { provider: "hub", providerId: legacy.provider_id, model: legacy.model ?? "" }
    }
    if (data?.provider === "responses") return {
      provider: "responses", model: typeof data.model === "string" && data.model || undefined,
    }
    if (data?.provider === "hub" && typeof data.providerId === "string" && data.providerId &&
        typeof data.model === "string" && data.model) {
      return {
        provider: "hub", providerId: data.providerId, model: data.model,
        revision: typeof data.revision === "string" ? data.revision : undefined,
      }
    }
  } catch {
    // Keep the existing text draft readable.
  }
  return null
}

export function saveDraftRecipient(notebookId: string, conversationId: string, recipient: DraftRecipient | null) {
  const key = `sn.recipient:${notebookId}:${conversationId}`
  try {
    if (recipient) scopedStorage("sessionStorage").setItem(key, JSON.stringify(recipient))
    else scopedStorage("sessionStorage").removeItem(key)
  } catch {
    // Keep the in-memory selection when storage is unavailable.
  }
}

export function useConversationDraft(notebookId: string | null, conversationId: string | null) {
  const key = notebookId && conversationId ? `sn.draft:${notebookId}:${conversationId}` : ""
  const [draft, setDraft] = useState(() => ({ key, text: readDraft(key) }))
  const scoped = draft.key === key
  const value = scoped ? draft.text : ""

  useEffect(() => {
    setDraft((current) => current.key === key ? current : { key, text: readDraft(key) })
  }, [key])

  useEffect(() => {
    if (!scoped || !key) return
    try {
      persistDraft(key, value)
    } catch {
      // Editing remains available when browser storage is unavailable.
    }
  }, [key, scoped, value])

  const setValue = useCallback((action: SetStateAction<string>) => {
    setDraft((current) => {
      const previous = current.key === key ? current.text : ""
      return { key, text: typeof action === "function" ? action(previous) : action }
    })
  }, [key])

  return [value, setValue] as const
}

// Earlier tabs cleared sn.pending before POST. A 409 leaves the unresolved
// receipt in this tab. Only offer IDs still pending in this conversation,
// through the same explicit confirmation as an ordinary restored draft.
function legacySubmission(suffix: string) {
  try {
    const raw = readDraft("sn.turn:" + suffix)
    if (!raw) return null
    const receipt = JSON.parse(raw)
    const input = JSON.parse(receipt.signature)
    const draft = readDraft("sn.draft:" + suffix).trim()
    if (input.recipients || (draft && draft !== input.question)) return null
    return {
      provider: input.provider,
      provider_id: input.provider_id,
      model: typeof input.model === "string" ? input.model : undefined,
      attachment_ids: Array.isArray(input.attachment_ids) ? input.attachment_ids.filter((id: unknown) =>
        typeof id === "string" && /^[a-f0-9-]{36}$/i.test(id)) : [],
    }
  } catch {
    return null
  }
}

type AttachmentRecovery = "ready" | "loading" | "confirm" | "missing" | "error"

// Use the existing tab lifetime. Only opaque IDs go into scopedStorage("sessionStorage"), never filenames or bytes.
export function useDraftAttachments(notebookId: string, conversationId: string) {
  const key = `sn.pending:${notebookId}:${conversationId}`
  const [items, setItems] = useState<ChatAttachmentMeta[]>([])
  const [recovery, setRecovery] = useState<AttachmentRecovery>("loading")
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    setItems([])
    const stored = readDraft(key) || legacySubmission(notebookId + ":" + conversationId)?.attachment_ids.join(",")
    if (!stored) {
      setRecovery("ready")
      return
    }
    const controller = new AbortController()
    const ids = stored.split(",")
    setRecovery("loading")
    void listPendingAttachments(notebookId, conversationId, ids, controller.signal).then(restored => {
      if (controller.signal.aborted) return
      setItems(restored)
      setRecovery(restored.length === ids.length ? "confirm" : "missing")
    }).catch(() => {
      if (!controller.signal.aborted) setRecovery("error")
    })
    return () => controller.abort()
  }, [key, notebookId, conversationId, attempt])

  const changeItems = useCallback((next: ChatAttachmentMeta[]) => {
    setItems(next)
    if (!next.length) setRecovery("ready")
    try {
      persistDraft(key, next.map(item => item.id).join(","))
    } catch {
      // Storage can be disabled. Keep the current in-memory draft usable.
    }
  }, [key])

  return {
    items, changeItems, setItems, recovery,
    confirm: () => {
      changeItems(items)
      setRecovery("ready")
    },
    retry: () => setAttempt(value => value + 1),
  }
}
