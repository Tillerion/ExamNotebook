import { forwardRef, useEffect, useState, type ComponentPropsWithoutRef } from "react"
import { apiFetch, remote } from "./client"

const exportTypes = new Set(["application/pdf", "text/markdown", "image/png", "image/svg+xml"])

export function saveBlob(blob: Blob, filename: string) {
  const anchor = document.createElement("a")
  const url = URL.createObjectURL(blob)
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  try {
    anchor.click()
  } finally {
    anchor.remove()
    // The browser may still be reading after the dialog that started the save closes.
    window.setTimeout(() => URL.revokeObjectURL(url), 30_000)
  }
}

export async function download(path: string, filename?: string) {
  try {
    const response = await apiFetch(path)
    if (!response.ok) throw Error()
    const header = response.headers.get("Content-Disposition") ?? ""
    const name = header.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    const target = filename || (name && decodeURIComponent(name)) || header.match(/filename="([^"]+)"/)?.[1] || "download"
    const blob = await response.blob()
    const mime = blob.type.split(";", 1)[0].trim().toLowerCase()
    saveBlob(blob.slice(0, blob.size, exportTypes.has(mime) ? mime : "application/octet-stream"), target)
  } catch { window.alert("下载失败，请检查连接和访问权限。") }
}

export const WorkspaceLink = forwardRef<HTMLAnchorElement, ComponentPropsWithoutRef<"a">>(
  ({href, onClick, ...props}, ref) => {
    if (!remote || !href?.startsWith("/api/v1/")) return <a ref={ref} {...props} href={href} onClick={onClick} />
    return <a ref={ref} {...props} href="#" onClick={event=>{
      event.preventDefault()
      onClick?.(event)
      void download(href, typeof props.download === "string" ? props.download : undefined)
    }} />
  })

export const WorkspaceImage = forwardRef<HTMLImageElement, ComponentPropsWithoutRef<"img">>(
  ({src, ...props},ref) => {
    const [asset,setAsset] = useState<{src:string;url:string}>()
    const authorized = remote && src?.startsWith("/api/v1/")
    useEffect(()=>{
      if (!src || !authorized) return
      const controller = new AbortController()
      let url: string | undefined
      void apiFetch(src,{signal:controller.signal}).then(async response=>{
        if (!response.ok) throw Error()
        const blob = await response.blob()
        if (!controller.signal.aborted) {
          url = URL.createObjectURL(blob)
          setAsset({src,url})
        }
      }).catch(()=>{ if (!controller.signal.aborted) setAsset({src,url:"data:,"}) })
      return ()=>{ controller.abort(); if (url) URL.revokeObjectURL(url) }
    },[src,authorized])
    return <img ref={ref} {...props} src={authorized ? (asset && asset.src === src ? asset.url : undefined) : src} />
  })
