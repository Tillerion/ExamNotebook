import { useRef } from "react"
import { createNote as postNote } from "./api"
import type { CreateNoteInput } from "./types"

// Scope retries to one draft, including an explicit "save as copy" attempt.
// Closing the editor must not leave note text in browser storage.
export function useNoteCreation() {
  const pending = useRef<{
    notebookId: string
    input: CreateNoteInput
    requestId: string
  } | null>(null)

  function resetCreation() {
    pending.current = null
  }

  async function createNote(notebookId: string, input: CreateNoteInput, signal?: AbortSignal) {
    let attempt = pending.current
    if (!attempt || attempt.notebookId !== notebookId ||
        attempt.input.title !== input.title || attempt.input.markdown !== input.markdown) {
      attempt = { notebookId, input, requestId: crypto.randomUUID() }
      pending.current = attempt
    }
    const note = await postNote(notebookId, { ...input, request_id: attempt.requestId }, signal)
    if (pending.current === attempt) resetCreation()
    return note
  }

  return { createNote, resetCreation }
}
