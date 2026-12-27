export const ownerKey:string
export const packKey:string
export function forgetPack():void
export function parkPack():void
export function bindPack(owner:string,signal?:AbortSignal):Promise<string | null | undefined>
type Pack = {
  course:string
  cards:{id:string; front:string; back:string; updated_at:string; rating?:1|2|3; request_id?:string}[]
  note:null | {id:string; title:string; markdown:string; updated_at:string; dirty?:boolean; request_id?:string}
}
export function unlockPack(password:string|CryptoKey, binding:string, course:string, signal?:AbortSignal):Promise<{
  key:CryptoKey; data:Pack; save:()=>Promise<void>; check:()=>void
}>
