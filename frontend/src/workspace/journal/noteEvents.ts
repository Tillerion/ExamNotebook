export const NOTES_UPDATED_EVENT = "examnotebook:notes-updated"

export function dispatchNotesUpdated(notebookId: string) {
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent(NOTES_UPDATED_EVENT, { detail: { notebookId } }),
    )
  }
}
