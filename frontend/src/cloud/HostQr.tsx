import QRCode from "./qr/index.js"

// desktopControls already binds this to the current top-level origin.
// Match personal_host.node and HostMode, including the exact canonical URL.
export function phoneAddress(value: string) {
  try {
    const url = new URL(value)
    const labels = url.hostname.split(".")
    if (url.protocol === "https:" && url.port === "8443" && value === url.origin + "/" &&
        url.hostname.length <= 253 && url.hostname.endsWith(".ts.net") && labels.length >= 4 &&
        labels.every(part => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part))) return value
  } catch { /* No code for incomplete addresses. */ }
}

export function HostQr({url}: {url: string}) {
  const address = phoneAddress(url)
  if (!address) return null
  const qr = new QRCode(0, 0) // automatic version, medium error correction
  qr.addData(address)
  qr.make()
  const side = qr.getModuleCount()
  const size = side + 8 // four modules of quiet space on each side
  let path = ""
  for (let y = 0; y < side; y++) {
    for (let x = 0; x < side; x++) {
      if (qr.isDark(y, x)) path += "M" + (x + 4) + " " + (y + 4) + "h1v1h-1z"
    }
  }
  return <svg role="img" aria-label="手机连接二维码" width="196" height="196"
    viewBox={"0 0 " + size + " " + size} shapeRendering="crispEdges">
    <rect width={size} height={size} fill="#fff"/>
    <path d={path} fill="#000"/>
  </svg>
}
