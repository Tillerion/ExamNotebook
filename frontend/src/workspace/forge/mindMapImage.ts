// The plugin returns canvas.toDataURL and FileReader.readAsDataURL, both base64.
// Decode locally. Never navigate to the data URL or pass it through fetch/CSP.
const limit = 16 * 1024 * 1024 // Android ExportFile.LIMIT
export async function mindMapImage(value: string, format: "png" | "svg") {
  const type = format === "png" ? "image/png" : "image/svg+xml"
  const prefix = "data:" + type + ";base64,"
  const invalid = new Error("导出图片格式异常，请重试。")
  if (typeof value !== "string" || !value.startsWith(prefix)) throw invalid
  const encoded = value.slice(prefix.length)
  if (encoded.length > 4 * Math.ceil(limit / 3)) throw Error("图片超过 16 MiB，请缩小导图或切换格式。")
  if (!encoded || encoded.length % 4 || /[^A-Za-z0-9+/=]/.test(encoded)) throw invalid
  let raw: string
  try { raw = atob(encoded) } catch { throw invalid }
  if (!raw || raw.length > limit || btoa(raw) !== encoded) throw invalid
  const bytes = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i)
  const blob = new Blob([bytes], { type })
  if (format === "png") {
    if (!raw.startsWith("\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") ||
        !raw.endsWith("\x00\x00\x00\x00IEND\xaeB\x60\x82")) throw invalid
    const header = new DataView(bytes.buffer)
    const pixels = header.getUint32(16) * header.getUint32(20)
    if (!pixels || pixels > 268435456) throw invalid
    const bitmap = await createImageBitmap(blob)
    bitmap.close()
  } else {
    const xml = new TextDecoder("utf-8", { fatal: true }).decode(bytes)
    if (/<!DOCTYPE/i.test(xml)) throw invalid
    const doc = new DOMParser().parseFromString(xml, "image/svg+xml")
    const root = doc.documentElement
    if (root.localName !== "svg" || root.namespaceURI !== "http://www.w3.org/2000/svg" ||
        !root.childElementCount || doc.querySelector("parsererror, script") ||
        Array.from(doc.querySelectorAll("*")).some(node => Array.from(node.attributes).some(attr =>
          /^on/i.test(attr.localName) || (attr.localName === "href" && /^\s*javascript:/i.test(attr.value))))) throw invalid
  }
  return blob
}
