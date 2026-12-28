import {test,expect} from "@playwright/test"

for (const growOther of [false, true]) {
  test("满额时只保存一篇不复活旧稿 " + (growOther ? "副篇也有新改动" : "副篇已暂存"), async ({ page, baseURL, request }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const post = async (path: string, data: object) => {
      const res = await request.post(path, { headers, data })
      expect(res.status()).toBe(201)
      return res.json()
    }
    const title = growOther ? "满额甲" : "满额乙"
    const other = title + "对照"
    await post("/api/v1/notebooks", { title: other })
    const { id } = await post("/api/v1/notebooks", { title })
    const path = "/api/v1/notebooks/" + id + "/notes"
    const side = await post(path, { title: "副篇", markdown: "SECOND" })
    const main = await post(path, { title: "主篇", markdown: "START" })
    const button = (name: string) => page.getByRole("button", { name, exact: true })
    const choose = async (name: string) => {
      await button("切换课程").click()
      await button(name).click()
    }
    const open = () => page.getByRole("tab", { name: "笔记列表", exact: true }).click()
    const select = (name: string) => page.getByRole("complementary", { name: "笔记列表" }).getByText(name, { exact: true }).click()
    const editor = page.getByTestId("note-markdown-editor").locator(".cm-content")
    const replace = async (text: string) => {
      await editor.press("Control+a")
      await page.keyboard.insertText(text)
      await expect(editor).toHaveText(text)
    }
    const save = async (version: string) => {
      const response = page.waitForResponse(r => r.url().endsWith(path + "/" + main.id) && r.request().method() === "PATCH")
      await button("保存").click()
      const res = await response
      expect(res.request().postDataJSON().expected_updated_at).toBe(version)
      expect(res.status()).toBe(200)
      await expect(button("保存")).toBeDisabled()
      return res.json()
    }
    await page.setViewportSize({ width: 1440, height: 920 })
    await page.goto("/")
    await choose(title)
    await open()
    await select("副篇")
    await replace("SECOND-PARK")
    await select("主篇")
    await replace("START-OLD-94")
    const cached = () => page.evaluate(k => JSON.parse(sessionStorage.getItem(k) ?? "null"), "edit:note:" + id)
    await expect.poll(cached).toMatchObject({ draftMarkdown: "START-OLD-94", parked: { [side.id]: { draftMarkdown: "SECOND-PARK" } } })
    // Fill only this isolated page's native quota, allowing smaller replacements.
    await page.evaluate(() => {
      for (let n = 2 ** 22; n >= 1; n >>= 1) {
        try { sessionStorage.setItem("test-padding", (sessionStorage.getItem("test-padding") ?? "") + "x".repeat(n)) }
        catch (e) { if (!(e instanceof DOMException && e.name === "QuotaExceededError")) throw e }
      }
    })
    if (growOther) {
      await select("副篇")
      await replace("SECOND-PARK" + "x".repeat(1500))
      await select("主篇")
    }
    const text = "START·新输入-42-" + "w".repeat(70)
    await replace(text)
    await expect(page.getByRole("alert").filter({ hasText: "未能暂存" })).toBeVisible()
    const saved = await save(main.updated_at)
    await expect.poll(async () => {
      const snapshot = await cached()
      const sibling = snapshot?.selectedNoteId === side.id ? snapshot : snapshot?.parked[side.id]
      return [snapshot?.parked[main.id], snapshot?.selectedNoteId === main.id && !!snapshot.draftBase,
        sibling?.draftMarkdown, sibling?.draftBase.updated_at]
    }).toEqual([undefined, false, "SECOND-PARK", side.updated_at])
    const messages: string[] = []
    page.on("dialog", async d => { messages.push(d.message()); await d.accept() })
    await choose(other)
    await choose(title)
    await open()
    await select("主篇")
    await expect(editor).toHaveText(text)
    expect(messages[0]).toContain(growOther ? "放弃" : "保留在当前窗口")
    await select("副篇")
    await expect(editor).toHaveText("SECOND-PARK")
    await select("主篇")
    await replace(text + "续写")
    await save(saved.updated_at)
    await page.reload()
    await choose(title)
    await open()
    await select("主篇")
    await expect(editor).toHaveText(text + "续写")
    await select("副篇")
    await expect(editor).toHaveText("SECOND-PARK")
  })
}

for (const old of [true, false]) {
  test("笔记暂存拒写时切课保护最新正文 " + (old ? "有旧稿" : "无旧稿"), async ({ page, baseURL, request }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const create = async (title: string) => {
      const response = await request.post("/api/v1/notebooks", { headers, data: { title } })
      expect(response.status()).toBe(201)
      return (await response.json()).id as string
    }
    const title = old ? "暂存甲" : "暂存乙"
    const other = title + "对照"
    await create(other)
    const id = await create(title)
    const path = "/api/v1/notebooks/" + id + "/notes"
    await request.post(path, { headers, data: { title: "记录", markdown: "原文" } })
    const choose = async (name: string) => {
      await page.getByRole("button", { name: "切换课程", exact: true }).click()
      await page.getByRole("button", { name, exact: true }).click()
    }
    const open = () => page.getByRole("tab", { name: "笔记列表", exact: true }).click()
    const editor = page.getByTestId("note-markdown-editor").locator(".cm-content")
    const append = async (text: string) => {
      await editor.press("Control+End")
      await page.keyboard.insertText(text)
      await expect(editor).toContainText(text)
    }
    const key = "edit:note:" + id
    const cached = () => page.evaluate(k => JSON.parse(sessionStorage.getItem(k) ?? "null")?.draftMarkdown ?? null, key)
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await choose(title)
    await open()
    await expect(editor).toHaveText("原文")
    if (old) await append("旧稿")
    await expect.poll(cached).toBe(old ? "原文旧稿" : null)
    const restore = await page.evaluateHandle(k => {
      const write = Storage.prototype.setItem
      Storage.prototype.setItem = function (name, value) {
        if (this === sessionStorage && name === k) throw new DOMException("full", "QuotaExceededError")
        write.call(this, name, value)
      }
      return () => { Storage.prototype.setItem = write }
    }, key)
    await append("最新")
    const warnings: string[] = []
    page.on("dialog", async dialog => {
      warnings.push(dialog.message())
      if (warnings.length === 1) await dialog.dismiss()
      else await dialog.accept()
    })
    await choose(other)
    expect(warnings[0]).toMatch(/暂存.*放弃/)
    expect(warnings[0]).not.toContain("保留在当前窗口")
    await expect(page.getByRole("alert").filter({ hasText: "暂存" })).toBeVisible()
    await append("续写")
    expect(await cached()).toBe(old ? "原文旧稿" : null)
    if (old) await restore.evaluate(reset => reset())
    await choose(other)
    await choose(title)
    await open()
    await expect(editor).toHaveText(old ? "原文旧稿最新续写" : "原文")
    expect(warnings[1]).toContain(old ? "保留在当前窗口" : "放弃")
    expect((await (await request.get(path)).json())[0].markdown).toBe("原文")
  })
}

for(const width of [1440,1180,390])for(const theme of ["light","dark"])
test("笔记分栏与草稿 "+width+" "+theme,async({page,baseURL,request},info)=>{
  const phone=width===390
  const desktop=width===1440
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="课堂"+theme+width
  const size={width,height:desktop?900:phone?844:800}
  await page.setViewportSize(size)
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),theme)
  const path=async(name:string)=>{
    const {id}=await(await request.post("/api/v1/notebooks",{headers,data:{title:name}})).json()
    return "/api/v1/notebooks/"+id+"/notes"
  }
  const a=await path(title),b=await path(title+"乙")
  for(let i=0;i<(phone?22:3);i++)
    expect((await request.post(a,{headers,data:{title:"章节"+i,markdown:"正文"+i}})).ok()).toBe(true)
  await request.post(b,{headers,data:{title:"另一本",markdown:"另一本正文"}})
  const writes:string[]=[]
  page.on("request",req=>{if(req.method()!=="GET"&&req.url().includes("/notes"))writes.push(req.url())})
  const button=(name:string)=>page.getByRole("button",{name,exact:true}).first()
  const course=async(name:string)=>{
    await button("切换课程").click()
    await button(name).click()
  }
  const open=async()=>{
    if(phone)await button("切换课程").click()
    await (desktop?page.getByRole("tab",{name:"笔记列表",exact:true}):button("笔记")).click()
  }
  const rail=page.getByRole("complementary",{name:"笔记列表"})
  const item=(n:number)=>rail.getByText("章节"+n,{exact:true})
  const input=page.getByLabel("标题",{exact:true})
  const editor=page.getByTestId("note-markdown-editor").locator(".cm-content")
  await page.goto(desktop?"/":"/?preview=fusion")
  if(!desktop)await page.route("**/notebooks/*/conversations*",async route=>{
    await new Promise(resolve=>setTimeout(resolve,450))
    await route.continue()
  })
  await course(title)
  await open()
  await expect(rail).toBeVisible()
  if(desktop)await expect(page.locator(".sn-notes-rail .sn-journal-rail")).toHaveCount(1)
  if(phone)await expect(editor).not.toBeVisible()
  await item(0).scrollIntoViewIfNeeded()
  const scroll=()=>rail.locator(".sn-journal-list-wrap").evaluate(el=>el.scrollTop)
  const top=await scroll()
  await page.screenshot({path:info.outputPath("list.png")})
  await item(0).click()
  await expect(editor).toContainText("正文0")
  await input.fill("甲草稿")
  await editor.click()
  await page.keyboard.press("Control+End")
  await page.keyboard.insertText("续写")
  await page.screenshot({path:info.outputPath("editor.png")})
  if(phone){
    expect((await page.getByTestId("note-markdown-editor").boundingBox())!.height).toBeGreaterThan(400)
    await button("返回列表").click()
    expect(top).toBeGreaterThan(0)
    expect(await scroll()).toBeCloseTo(top,0)
  }
  await item(1).click()
  await expect(editor).toContainText("正文1")
  await input.fill("乙草稿")
  if(phone){await page.waitForTimeout(150);await page.goBack()}
  await item(0).click()
  await expect(input).toHaveValue("甲草稿")
  await expect(editor).toContainText("续写")
  if(desktop){
    await page.getByRole("tab",{name:/^来源/}).first().click()
    await expect(input).toHaveValue("甲草稿")
    await open()
    const bounds=(await editor.boundingBox())!
    await page.mouse.move(bounds.x+20,bounds.y+20)
    await page.keyboard.down("Control")
    await page.mouse.wheel(0,-160)
    await page.keyboard.up("Control")
    await expect(page.locator('.sn-tab-zoom-boundary:has(.sn-notes-panel)')).toHaveAttribute("data-tab-zoom","1.16")
    await expect(input).toHaveValue("甲草稿")
    await page.setViewportSize({width:740,height:800})
    await expect(input).toHaveValue("甲草稿")
    await page.setViewportSize(size)
    await expect(rail).toBeVisible()
    page.on("dialog",dialog=>dialog.accept())
    await page.route("**"+b,async route=>{
      await new Promise(resolve=>setTimeout(resolve,400))
      await route.continue()
    })
    await course(title+"乙")
    await open()
    await expect(input).toHaveValue("另一本")
    await input.fill("另一课草稿")
    await course(title)
    await open()
    await expect(input).toHaveValue("甲草稿")
    // Return to A while B is still loading. Let the old request settle after
    // A has remounted and check both the active value and the parked note.
    const late=page.waitForRequest(req=>new URL(req.url()).pathname===b&&req.method()==="GET")
    await course(title+"乙")
    await open()
    await late
    await course(title)
    await open()
    await page.waitForTimeout(500)
    await expect(input).toHaveValue("甲草稿")
    await expect(editor).toContainText("续写")
    await page.reload()
    await course(title)
    await open()
    await expect(input).toHaveValue("甲草稿")
    await item(1).click()
    await expect(input).toHaveValue("乙草稿")
    await rail.getByRole("button",{name:"新建笔记"}).click()
    await input.fill("新笔记草稿")
    await item(0).click()
    await expect(input).toHaveValue("甲草稿")
    await rail.getByRole("button",{name:"继续新笔记"}).click()
    await expect(input).toHaveValue("新笔记草稿")
    await item(1).click()
    await expect(input).toHaveValue("乙草稿")
  }
  expect(writes).toEqual([])
})
