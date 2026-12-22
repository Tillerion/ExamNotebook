(() => {
  const origin = __ORIGIN__
  const current = () => window === top && location.href === origin + "/"
  if (!current()) return false
  const token = __TOKEN__
  const max = 16 * 1024 * 1024
  let port, active = false, click = -Infinity, ksClick = -Infinity, format, reply
  let ksState = { available: false, bound: false, reason: "unknown", owner: null }
  let ksSeq = 0
  const ksPending = new Map()
  const blobs = new Map()
  const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL)
  // Gateway CSP disallows fetch(blob:) and fetch(data:). Keep local references only
  // until the app revokes its URL. Never make a second authenticated HTTP request.
  URL.createObjectURL = object => {
    const url = create(object)
    if (object instanceof Blob && object.size <= max) blobs.set(url, object)
    return url
  }
  URL.revokeObjectURL = url => { blobs.delete(url); revoke(url) }
  let heartbeat, expiry
  const available = () => current() && navigator.onLine && !!document.querySelector(".sn-workspace[data-android-settings]")
  function setKeystoreAttr(state) {
    ksState = state
    const mode = state.available ? "ready" : state.reason === "no-lockscreen" ? "no-lockscreen" : ""
    if (mode) document.documentElement.setAttribute("data-android-keystore", mode)
    else document.documentElement.removeAttribute("data-android-keystore")
    dispatchEvent(new Event("exam:android-keystore"))
  }
  function show(ready) {
    if (document.documentElement.hasAttribute("data-android-bound") !== ready) {
      document.documentElement.toggleAttribute("data-android-bound", ready)
      dispatchEvent(new Event("exam:android-bound"))
    }
    if (!ready) {
      document.documentElement.removeAttribute("data-android-keystore")
      dispatchEvent(new Event("exam:android-keystore"))
    }
  }
  function failPendingKeystore(code) {
    for (const entry of ksPending.values()) {
      clearTimeout(entry.timer)
      entry.reject(Object.assign(new Error(code), { code }))
    }
    ksPending.clear()
  }
  function decodeBase64(value) {
    const bin = atob(value)
    const bytes = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
    return bytes
  }
  function handleKeystoreMessage(text) {
    if (text.startsWith("!ks-state:")) {
      try {
        const parsed = JSON.parse(text.slice(10))
        setKeystoreAttr({
          available: !!parsed.available,
          bound: !!parsed.bound,
          reason: typeof parsed.reason === "string" ? parsed.reason : "unknown",
          owner: typeof parsed.owner === "string" ? parsed.owner : null,
        })
      } catch { /* Ignore malformed host state. */ }
      return true
    }
    if (text.startsWith("!ks-challenge-ok:")) {
      try {
        const parsed = JSON.parse(text.slice(17))
        const entry = ksPending.get(parsed.id)
        if (entry && entry.kind === "challenge") {
          ksPending.delete(parsed.id)
          clearTimeout(entry.timer)
          entry.resolve(String(parsed.challenge || ""))
        }
      } catch { /* Ignore malformed reply. */ }
      return true
    }
    if (text.startsWith("!ks-key:")) {
      try {
        const parsed = JSON.parse(text.slice(8))
        const entry = ksPending.get(parsed.id)
        if (entry && entry.kind === "bind") {
          ksPending.delete(parsed.id)
          clearTimeout(entry.timer)
          const raw = decodeBase64(String(parsed.dek || ""))
          crypto.subtle.importKey("raw", raw, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"])
            .then(key => entry.resolve({ key, owner: String(parsed.owner || "") }))
            .catch(() => entry.reject(Object.assign(new Error("CRYPTO_ERROR"), { code: "CRYPTO_ERROR" })))
            .finally(() => raw.fill(0))
        }
      } catch { /* Ignore malformed reply. */ }
      return true
    }
    if (text.startsWith("!ks-err:")) {
      try {
        const parsed = JSON.parse(text.slice(8))
        const entry = ksPending.get(parsed.id)
        if (entry) {
          ksPending.delete(parsed.id)
          clearTimeout(entry.timer)
          const code = typeof parsed.code === "string" ? parsed.code : "KEYSTORE_ERROR"
          entry.reject(Object.assign(new Error(code), { code }))
        }
      } catch { /* Ignore malformed error. */ }
      return true
    }
    return false
  }
  function sendKeystore(kind, prefix, payload, timeoutMs) {
    if (!current() || !port) return Promise.reject(Object.assign(new Error("NOT_BOUND"), { code: "NOT_BOUND" }))
    const id = ++ksSeq
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        ksPending.delete(id)
        reject(Object.assign(new Error("TIMEOUT"), { code: "TIMEOUT" }))
      }, timeoutMs)
      ksPending.set(id, { kind, resolve, reject, timer })
      port.postMessage(prefix + JSON.stringify({ ...payload, id }))
    })
  }
  function installKeystoreApi() {
    Object.defineProperty(window, "__examAndroidKeystore", {
      configurable: true,
      value: Object.freeze({
        state: () => ({ ...ksState }),
        requestChallenge: () => {
          if (performance.now() - ksClick > 15000)
            return Promise.reject(Object.assign(new Error("GESTURE_REQUIRED"), { code: "GESTURE_REQUIRED" }))
          return sendKeystore("challenge", "!ks-challenge:", {}, 10000)
        },
        unlockWithCode: (code, owner, mode) => {
          if (performance.now() - ksClick > 15000)
            return Promise.reject(Object.assign(new Error("GESTURE_REQUIRED"), { code: "GESTURE_REQUIRED" }))
          ksClick = -Infinity
          return sendKeystore("bind", "!ks-bind:", {
            code: String(code || ""),
            owner: String(owner || ""),
            mode: mode === "unlock" ? "unlock" : "ensure",
          }, 120000)
        },
        destroy: () => {
          if (current() && port) port.postMessage("!ks-destroy")
        },
        openOfflineReader: () => {
          if (current() && port && performance.now() - ksClick <= 5000) {
            ksClick = -Infinity
            port.postMessage("!ks-open-offline")
            return true
          }
          return false
        },
      }),
    })
  }
  function publish() {
    if (!port) return
    if (available()) port.postMessage("!workspace")
    else { show(false); port.postMessage("!recovery") }
  }
  function receive(event) {
    if (!current() || (event.source && event.source !== window) ||
        event.data !== token || event.ports.length !== 1) return
    removeEventListener("message", receive)
    port = event.ports[0]
    installKeystoreApi()
    port.onmessage = e => {
      if (typeof e.data === "string" && handleKeystoreMessage(e.data)) return
      if (e.data !== "!bound") return reply?.(e.data)
      if (port && available()) {
        show(true)
        clearTimeout(expiry)
        expiry = setTimeout(() => show(false), 20000)
        port.postMessage("!ready")
      }
    }
    for (const name of ["exam:android-settings","online","offline","pageshow"]) addEventListener(name, publish)
    publish()
    heartbeat = setInterval(publish, 8000)
  }
  addEventListener("message", receive)
  addEventListener("pagehide", () => {
    removeEventListener("message", receive)
    clearInterval(heartbeat)
    clearTimeout(expiry)
    failPendingKeystore("PAGE_CLOSED")
    Reflect.deleteProperty(window, "__examAndroidKeystore")
    port?.postMessage("!recovery")
    port?.close()
    port = null
    show(false)
    blobs.clear()
  }, {once:true})

  async function send(message) {
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(Error()), 10000)
      reply = result => { clearTimeout(timeout); result === "ok" ? resolve() : reject(Error()) }
      port.postMessage(message)
    })
  }
  async function load(url) {
    if (url.protocol === "blob:") {
      if (url.origin !== location.origin || !blobs.has(url.href)) throw Error()
      return blobs.get(url.href)
    }
    if (url.protocol === "data:") {
      if (url.href.length > max * 3 + 128) throw Error()
      const comma = url.href.indexOf(",")
      if (comma < 6 || comma > 96) throw Error()
      const head = url.href.slice(5, comma).toLowerCase()
      if (!/^(image\/png|image\/svg\+xml|application\/pdf|text\/markdown)(;charset=utf-8)?(;base64)?$/.test(head)) throw Error()
      const data = url.href.slice(comma + 1)
      const part = head.endsWith(";base64") ? Uint8Array.from(atob(data), c => c.charCodeAt(0)) : decodeURIComponent(data)
      return new Blob([part], {type:head.split(";")[0]})
    }
    if (url.origin !== location.origin || url.username || url.password || url.hash ||
        !["https:", "http:"].includes(url.protocol)) throw Error()
    const response = await fetch(url, {credentials:"omit", redirect:"error", mode:"same-origin", referrerPolicy:"no-referrer"})
    if (!response.ok || response.redirected || response.url !== url.href || !response.body ||
        Number(response.headers.get("content-length")) > max) throw Error()
    const reader = response.body.getReader(), parts = []
    let size = 0
    while (true) {
      const {value,done} = await reader.read()
      if (done) break
      if ((size += value.length) > max) { await reader.cancel(); throw Error() }
      parts.push(value)
    }
    return new Blob(parts,{type:response.headers.get("content-type") || ""})
  }
  async function transfer(a) {
    active = true
    try {
      const url = new URL(a.href), name = a.download
      const file = await load(url)
      if (!file.size || file.size > max) throw Error()
      const mime = file.type.split(";")[0].trim()
      const source = url.protocol === "data:" ? "data:" + mime : url.href
      await send(JSON.stringify({name,mime,source,size:file.size}))
      for (let i = 0; i < file.size; i += 24576) {
        const chunk = new Uint8Array(await file.slice(i,i+24576).arrayBuffer())
        await send(btoa(String.fromCharCode(...chunk)))
      }
      await send("done")
    } catch { port?.postMessage("cancel") }
    finally { active = false; reply = null }
  }
  addEventListener("click", event => {
    if (!current() || event.target.ownerDocument !== document) return
    if (event.isTrusted && event.target.closest?.("[data-android-ks-action]")) {
      ksClick = performance.now()
    }
    if (event.isTrusted && event.target.closest?.("button[data-android-switch]")) {
      if (port && !active && performance.now() - click > 30000 &&
          document.documentElement.hasAttribute("data-android-bound")) port.postMessage("!switch")
      return
    }
    const a = event.target.closest?.("a[download]")
    // Only explicit export controls can authorize the later synthetic anchor
    // click used after PDF compilation, map rendering, or conversation fetch.
    if (event.isTrusted) {
      format = event.target.closest?.("button[data-exam-export]")?.dataset.examExport
      click = a || format ? performance.now() : -Infinity
      if (a || format) port?.postMessage("!preparing")
    }
    if (!a || a.ownerDocument !== document) return
    event.preventDefault()
    if (!port || active || performance.now() - click > 30000) return
    click = -Infinity
    if (!event.isTrusted && (!format || !a.download.toLowerCase().endsWith("." + format))) {
      port.postMessage("cancel")
      return
    }
    void transfer(a)
  }, true)
  return true
})()
