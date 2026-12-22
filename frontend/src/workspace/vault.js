// Shared with the network-free navigation fallback. Never persist a password or key.
export const ownerKey = "exam.offline.binding.v1"
export const packKey = "exam.offline.pack.v1"

export function forgetPack() {
  try {
    localStorage.removeItem(ownerKey)
    localStorage.removeItem(packKey)
  } catch { /* Storage blocked. Unlock requires both records. */ }
}

// Preserve the ciphertext and its original salt when a different workspace
// visits this origin. Only the matching authenticated workspace may unpark it.
export function parkPack() {
  const binding=localStorage.getItem(ownerKey)
  if(binding && !binding.startsWith("locked:") && localStorage.getItem(packKey))
    localStorage.setItem(ownerKey,"locked:"+binding)
}

export async function bindPack(owner,signal) {
  if (!owner) throw Error("无法核对暂存包归属")
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(owner))
  signal?.throwIfAborted()
  const id = Array.from(new Uint8Array(digest)).join(".")
  const stored=localStorage.getItem(ownerKey)
  const binding=stored?.replace(/^locked:/,"")
  if (binding?.startsWith(id+"/")) {
    if(stored!==binding)localStorage.setItem(ownerKey,binding)
    return binding
  }
  if(localStorage.getItem(packKey)){
    parkPack()
    throw Error("无法确认暂存包归属，已保留原包。请回原工作区同步，旧包可在离线页用原口令取回内容。")
  }
  const next=id+"/v2-"+crypto.randomUUID()
  localStorage.setItem(ownerKey,next)
  return next
}

export async function unlockPack(password, binding, course, signal) {
  // The offline page may have rendered its unlock form before a tab switch.
  // Only pre-workspace packs support password recovery while parked.
  if(binding?.startsWith("locked:") && binding.includes("/v2-")) throw Error("暂存包已锁定，请回原工作区")
  const encoder = new TextEncoder()
  const check = () => {
    signal?.throwIfAborted()
    if (!binding || binding !== localStorage.getItem(ownerKey) ||
        localStorage.getItem(packKey) !== previous) throw Error("暂存包已变化，请重新打开")
  }
  let previous = localStorage.getItem(packKey)
  check()
  if (!previous && !course) throw Error("本设备无可用暂存包")
  let key=password
  if(typeof password==="string"){
    if (password.trim().length < 12) throw Error("独立离线口令至少 12 个字符")
    const material = await crypto.subtle.importKey("raw", encoder.encode(password), "PBKDF2", false, ["deriveKey"])
    key = await crypto.subtle.deriveKey({
      name:"PBKDF2", salt:encoder.encode(location.origin + "/" + binding.replace(/^locked:/,"")), iterations:600000, hash:"SHA-256"
    }, material, {name:"AES-GCM", length:256}, false, ["encrypt","decrypt"])
  }
  const data = previous ? JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({
    name:"AES-GCM", iv:new Uint8Array(JSON.parse(previous).iv)
  }, key, Uint8Array.from(atob(JSON.parse(previous).body), c => c.charCodeAt(0))))) :
    {course, cards:[], note:null}
  check()
  if (!data.course || (course && course !== data.course)) throw Error("请回原课程同步或先清除此设备的暂存包")
  async function save() {
    const iv = crypto.getRandomValues(new Uint8Array(12))
    const bytes = new Uint8Array(await crypto.subtle.encrypt({name:"AES-GCM",iv}, key, encoder.encode(JSON.stringify(data))))
    let binary = ""
    for (let i=0; i<bytes.length; i+=8192) binary += String.fromCharCode(...bytes.subarray(i,i+8192))
    const next = JSON.stringify({iv:[...iv], body:btoa(binary)})
    check()
    localStorage.setItem(packKey, next)
    previous = next
  }
  return {data, save, check, key}
}
