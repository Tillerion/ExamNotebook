import { useCallback, useRef, useState, type SetStateAction } from "react"

// Edits and explicit clears both invalidate in-flight previews, even a null-to-null clear.
export function usePreviewDraft<T>() {
  const [draft, setDraft] = useState<T | null>(null)
  const revision = useRef(0)
  const updateDraft = useCallback((next: SetStateAction<T | null>) => {
    revision.current++
    setDraft(next)
  }, [])
  const beginPreview = useCallback(() => {
    const expected = ++revision.current
    return (result: T) => {
      if (revision.current !== expected) return false
      setDraft(result)
      return true
    }
  }, [])
  return [draft, updateDraft, beginPreview] as const
}
