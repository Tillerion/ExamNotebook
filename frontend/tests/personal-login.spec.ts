import { test, expect } from "@playwright/test"
import { join } from "node:path"

test.use({serviceWorkers:"block",launchOptions:{args:["--disable-background-networking","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]}})
for (const mode of ["strict","personal","unknown","desktop"]) {
  test("登录模式 " + mode, async ({page,baseURL}, info) => {
    const personal = mode === "desktop" || mode === "personal"
    if (mode === "personal") await page.setViewportSize({width:390,height:844})
    if (mode === "desktop") await page.addInitScript(() => {
      Object.assign(window, {
        __examHost:{id:"a".repeat(32),online:true,url:location.origin+"/"},
        chrome:{...Reflect.get(window,"chrome"),webview:{postMessage:(s:string)=>Reflect.set(window,"sent",s)}}
      })
    })
    let user
    await page.route("**/*",async route=>{
      const url = new URL(route.request().url())
      if (url.origin !== baseURL) return route.abort()
      if (url.pathname === "/") {
        const response=await route.fetch()
        return route.fulfill({response,body:(await response.text()).replace("<head>",
          '<head><meta name="exam-cloud" content="1"><meta name="exam-profile" content="'+(personal?"personal":mode)+'">')})
      }
      if (url.pathname.endsWith("/auth/refresh")) return route.fulfill({status:204})
      if (url.pathname.endsWith("/auth/login")) {
        user=route.request().postDataJSON().username
        return route.fulfill({status:401,json:{}})
      }
      return route.continue()
    })
    await page.goto("/")
    await expect(page.locator("[name=password]")).toBeVisible()
    await expect(page.locator("[name=name]")).toHaveCount(personal?0:1)
    const reset=page.getByRole("button",{name:"重置远程访问密码"})
    await expect(reset).toHaveCount(mode==="desktop"?1:0)
    if (mode==="desktop") {
      await reset.click()
      expect(await page.evaluate(()=>Reflect.get(window,"sent"))).toBe("a".repeat(32)+":reset-password")
    }
    await page.screenshot({path:join(process.env.READER_EVIDENCE || info.outputDir,mode+"-login.png")})
    if (!personal) await page.locator("[name=name]").fill("alice")
    await page.locator("[name=password]").fill("synthetic")
    await page.getByRole("button",{name:"登录",exact:true}).click()
    await expect(page.getByRole("alert")).toBeVisible()
    expect(user).toBe(personal?"owner":"alice")
  })
}
