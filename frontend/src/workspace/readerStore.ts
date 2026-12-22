// Also compiled into the network-free service worker document. No auth client imports.
export const readerBinding = "exam.reader.v1"
export const readerLock = "exam-reader-v1"
export const readerPrefix = "exam-reader-v1-"
export type Resource = { url:string; tag:string; key:string; size:number; digest:string }
export type CourseIndex = {
  owner:string; course:string; version:string; catalog:ArrayBuffer; resources:Resource[]
  accessed:number; saved:number; bytes:number; engine?:string; engineBytes?:number; auth?:"keystore"|"passphrase"
}
export type Catalog = { title:string; items:{url:string; title:string}[] }

export function currentBinding() {
  try { return localStorage.getItem(readerBinding) || "" } catch { return "" }
}
export function assertBinding(owner:string) {
  if (!owner || owner !== currentBinding()) throw new DOMException("缓存已锁定","AbortError")
}

export async function indexAction<T>(action:(store:IDBObjectStore)=>IDBRequest<T>):Promise<T> {
  const db = await new Promise<IDBDatabase>((resolve,reject)=>{
    const request = indexedDB.open(readerLock,1)
    request.onupgradeneeded=()=>request.result.createObjectStore("index")
    request.onsuccess=()=>resolve(request.result)
    request.onerror=()=>reject(request.error)
  })
  try {
    return await new Promise<T>((resolve,reject)=>{
      const tx=db.transaction("index","readwrite")
      const req=action(tx.objectStore("index"))
      tx.oncomplete=()=>resolve(req.result)
      tx.onabort=()=>reject(tx.error)
    })
  } finally { db.close() }
}
export async function readerRows(owner:string):Promise<CourseIndex[]> {
  assertBinding(owner)
  return indexAction(s=>s.getAll()).then(rows=>{
    assertBinding(owner)
    return rows.filter(row=>row.owner===owner && row.version)
  })
}

export const readerText = new TextEncoder()
export async function readerHash(data:BufferSource) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256",data))
  return Array.from(bytes,x=>x.toString(16).padStart(2,"0")).join("")
}
export async function readerSecret(password:string, owner:string) {
  assertBinding(owner)
  if(password.trim().length<12) throw Error("独立口令至少 12 个字符")
  const raw = await crypto.subtle.importKey("raw",readerText.encode(password),"PBKDF2",false,["deriveKey"])
  return crypto.subtle.deriveKey({name:"PBKDF2",salt:readerText.encode(location.origin+"/"+owner),
    iterations:600000,hash:"SHA-256"},raw,{name:"AES-GCM",length:256},false,["encrypt","decrypt"])
}
export async function seal(key:CryptoKey, label:string, data:BufferSource):Promise<ArrayBuffer> {
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const encrypted = await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:readerText.encode(label)},key,data)
  // Pack 12-byte IV + ciphertext directly into one buffer without an intermediate Blob copy.
  const out = new Uint8Array(12 + encrypted.byteLength)
  out.set(iv, 0)
  out.set(new Uint8Array(encrypted), 12)
  return out.buffer
}
export function unseal(key:CryptoKey,label:string,bytes:ArrayBuffer) {
  const view = new Uint8Array(bytes)
  return crypto.subtle.decrypt({name:"AES-GCM",iv:view.subarray(0,12),additionalData:readerText.encode(label)},key,view.subarray(12))
}
export async function readCatalog(row:CourseIndex,key:CryptoKey):Promise<Catalog> {
  assertBinding(row.owner)
  const data=await unseal(key,row.owner+"/"+row.course+"/"+row.version,row.catalog)
  assertBinding(row.owner)
  return JSON.parse(new TextDecoder().decode(data))
}
export async function readBody(row:CourseIndex, resource:Resource, key:CryptoKey) {
  assertBinding(row.owner)
  const hit=await caches.match(resource.key,{cacheName:readerPrefix+row.owner})
  if (!hit) throw Error("缓存已被系统清理，请联网更新")
  const buffer=await hit.arrayBuffer()
  if (await readerHash(buffer)!==resource.digest) throw Error("缓存校验失败，请联网更新")
  const data=await unseal(key,row.owner+"/"+row.course+"/"+resource.url+"/"+resource.tag,buffer)
  assertBinding(row.owner)
  return data
}
