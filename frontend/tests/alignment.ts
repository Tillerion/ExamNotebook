import {expect,type Page} from "@playwright/test"

export async function aligned(page:Page,label:string,selector=".reader-bar > *"){
  await page.evaluate(()=>document.fonts.ready)
  const centers=await page.locator(selector).evaluateAll(items=>items.filter(el=>el.getClientRects().length).map(el=>{
    const r=el.getBoundingClientRect()
    return +(r.top+r.height/2).toFixed(2)
  }))
  const delta=Math.max(...centers)-Math.min(...centers)
  console.log("ALIGN",label,JSON.stringify({centers,delta}))
  expect(centers.length,label).toBeGreaterThanOrEqual(2)
  expect.soft(delta,label).toBeLessThanOrEqual(2)
}
