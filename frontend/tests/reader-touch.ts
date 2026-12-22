import {expect,type Page,type Locator} from "@playwright/test"

export async function gesture(page:Page,host:Locator,kind:"pinch"|"shrink"|"pan"|"swipe",moving?:()=>Promise<void>){
  const cdp=await page.context().newCDPSession(page)
  const box=(await host.boundingBox())!
  const x=Math.min(box.x+box.width*.5,page.viewportSize()!.width/2)
  const y=Math.min(box.y+box.height*.5,page.viewportSize()!.height*.62)
  try{
    for(let i=0;i<=8;i++){
      await page.waitForTimeout(30)
      const d=35+(kind==="shrink"?8-i:i)*7
      const touchPoints=kind==="pinch"||kind==="shrink"?[{x:x-d,y,id:1},{x:x+d,y,id:2}]:[{x:x+60-i*15,y,id:1}]
      await cdp.send("Input.dispatchTouchEvent",{type:i?"touchMove":"touchStart",touchPoints})
    }
    await page.waitForTimeout(90)
    await moving?.()
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
  }finally{await cdp.detach()}
  // Chrome discards the next synthetic tap during post-fling click suppression.
  await page.waitForTimeout(400)
}

export async function measure(page:Page,area:Locator,label:string,min=.8){
  const data=await area.evaluate(el=>{
    const rect=el.getBoundingClientRect(),h=visualViewport!.height
    let top=Math.max(0,rect.top),bottom=Math.min(h,rect.bottom)
    for(let p=el.parentElement;p;p=p.parentElement){
      if(getComputedStyle(p).overflowY==="visible")continue
      const r=p.getBoundingClientRect()
      top=Math.max(top,r.top);bottom=Math.min(bottom,r.bottom)
    }
    return {top,bottom,h,ratio:(bottom-top)/h,width:visualViewport!.width}
  })
  console.log("VIEW",label,JSON.stringify(data))
  expect(data.ratio).toBeGreaterThanOrEqual(min)
}

export async function pinchPdf(page:Page,stage:Locator,zoomShot?:string){
  const slot=stage.locator(".sn-reader-page-slot").first()
  await expect(slot).toHaveAttribute("data-rendered","true",{timeout:15000})
  const width=async()=>Math.round((await slot.boundingBox())!.width)
  const original=await width()
  await gesture(page,stage,"pinch")
  await expect.poll(width).toBeGreaterThan(original*1.15)
  if(zoomShot){
    await expect(slot).toHaveAttribute("data-rendered","true")
    await page.screenshot({animations:"disabled",path:zoomShot})
  }
  await stage.dblclick({position:{x:55,y:110}})
  await expect.poll(width).toBeLessThanOrEqual(page.viewportSize()!.width+1)
  await expect.poll(async()=>Math.round((await slot.boundingBox())!.y-(await stage.boundingBox())!.y)).toBeGreaterThanOrEqual(-1)
}
