import { useEffect, useId, useRef, type ReactNode } from "react"

export function ForgeActionDialog({
  title, onClose, children,
}: {
  title: string
  onClose: () => void
  children: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])

  return (
    <dialog ref={dialog} className="sn-forge-action-dialog" aria-labelledby={heading}
      onCancel={(event) => { event.preventDefault(); onClose() }}>
      <div className="sn-forge-action-body">
        <h2 id={heading}>{title}</h2>
        {children}
      </div>
    </dialog>
  )
}
