import { WorkspaceImage } from "../../cloud/Media"
import { useLayoutEffect, useRef } from "react"
import { X } from "lucide-react"

interface Props {
  image: { url: string; filename: string }
  onClose: () => void
}

export function ChatImagePreview({ image, onClose }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog
      ref={ref}
      className="sn-chat-img-lightbox"
      aria-label={image.filename}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onKeyDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <button
        type="button"
        className="sn-chat-img-lightbox-close"
        aria-label="关闭大图"
        onClick={onClose}
      >
        <X size={18} />
      </button>
      <WorkspaceImage src={image.url} alt={image.filename} className="sn-chat-img-lightbox-img" />
    </dialog>
  )
}
