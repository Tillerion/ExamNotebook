import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from "react"

// Keep the real controls in their thread (including split view and tab zoom).
// The browser top layer escapes clipping and handles focus restoration.
export function ChatSheet({ dismiss, ...props }: ComponentPropsWithoutRef<"dialog"> & { dismiss: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return <dialog {...props} ref={ref} onCancel={event => { event.preventDefault(); dismiss() }}
    onKeyDown={event => {
      if (event.key === "Enter" && event.target instanceof HTMLInputElement) event.preventDefault()
    }}
    onClick={event => {
      if (event.target !== event.currentTarget) return
      const rect = event.currentTarget.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dismiss()
    }} />
}
