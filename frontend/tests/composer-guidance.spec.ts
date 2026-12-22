import { expect, test, type Page, type APIRequestContext } from "@playwright/test"

test.use({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block",
  launchOptions: { args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] } })
test.beforeEach(async ({page,baseURL}) => {
  await page.route("**/*", route => new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort())
})

async function course(page: Page, request: APIRequestContext, origin: string, title: string) {
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const create = async (url: string, title: string) => {
    const result = await request.post(url, { headers, data: { title } })
    expect(result.ok()).toBeTruthy()
    return result.json()
  }
  const {id} = await create("/api/v1/notebooks", title)
  const path = "/api/v1/notebooks/" + id
  const chat = await create(path + "/conversations", "测试对话")
  const button = (name: string) => page.getByRole("button", { name, exact: true })
  const select = async () => {
    await button("切换课程").click()
    await button(title).click()
  }
  const trigger = page.getByTestId("composer-sources-trigger")
  const open = async () => {
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator('[data-conversation-row-id="' + chat.id + '"]').click()
    await expect(button("发送")).toBeEnabled()
  }
  return { select, button, path, open, trigger, headers }
}

test("新课四行 Markdown 建索引、自动勾选、重开与明确清空", async ({page, request, baseURL}, info) => {
  const first = await course(page, request, baseURL!, "四行资料")
  const other = await course(page, request, baseURL!, "另一门课程")
  const { select, button, open, trigger, path } = first
  const shoot = (name: string) => page.screenshot({animations:"disabled",path: info.outputPath(name + ".png")})
  const sent: string[] = []
  page.on("request", r => { if (r.method() === "POST" && r.url().includes("/turn")) sent.push(r.method()) })
  await page.goto("/")
  await select()
  // Keep the upload response visible until the picker opens. Do not rewrite index states.
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let uploaded = false
  await page.route(baseURL + path + "/sources", async route => {
    if (route.request().method() === "POST") uploaded = true
    else if (uploaded) await gate
    await route.fallback()
  })
  const result = page.waitForResponse(r => r.url().endsWith(path + "/sources") && r.request().method() === "POST")
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "四行.md", mimeType: "text/markdown", buffer: Buffer.from("# 关系模式\n候选码唯一。\n主键非空。\n检查约束。"),
  })
  const source = await (await result).json()
  console.log("upload", source.index_status)
  try {
    await open()
    await trigger.click()
    await expect(page.getByText(/正在建立索引/)).toBeVisible()
    await shoot("1-indexing")
  } finally { release() }
  const box = page.getByRole("checkbox", {name:/四行.md/})
  await expect(box).toBeChecked({timeout:10000})
  expect((await (await request.get(path + "/sources")).json())[0].index_status).toBe("ready")
  await shoot("2-auto")
  await page.reload()
  await select()
  await open()
  await trigger.click()
  await expect(box).toBeChecked()
  await shoot("3-reopen")
  await button("清空").click()
  await expect(box).not.toBeChecked()
  await shoot("4-clear")
  await button("关闭资料选择菜单").click()
  await other.select()
  await select()
  await open()
  await expect(trigger).not.toHaveAttribute("data-count", "1")
  const input = page.getByLabel("输入课程问题")
  await input.fill("保留这条问题")
  await button("发送").click()
  await expect(page.getByRole("alert")).toContainText("尚未勾选")
  await shoot("5-return")
  await button("选入已就绪资料").click()
  await expect(trigger).toHaveAttribute("data-count","1")
  await expect(input).toHaveValue("保留这条问题")
  await expect(trigger).toContainText("仅限")
  await shoot("6-selected")
  expect(sent).toEqual([])
})

for (const status of ["failed","no_text","ready"]) {
  test("资料状态与不自动选择偏好 " + status, async ({page,request,baseURL},info) => {
    const {select,button,open,path,headers,trigger} = await course(page,request,baseURL!, "状态" + status)
    const upload = await request.post(path + "/sources", {headers, multipart:{file:{
      name:"示例.md", mimeType:"text/markdown", buffer:Buffer.from("# 示例资料"),
    }}})
    const source = await upload.json()
    await page.route(baseURL + path + "/sources", route => route.fulfill({json:[{...source,index_status:status}]}))
    await page.route(baseURL + "/api/v1/settings/learning", async route => {
      const response = await route.fetch()
      await route.fulfill({response,json:{...await response.json(),new_conversation_source_policy:"none"}})
    })
    await page.goto("/")
    await select()
    await open()
    await trigger.click()
    await expect(page.getByText(status === "ready" ? /尚未勾选/ : /解析失败或没有可读文本/)).toBeVisible()
    await button("关闭资料选择菜单").click()
    await page.getByLabel("输入课程问题").fill("测试问题")
    await button("发送").click()
    await expect(page.getByRole("alert")).toContainText(status === "ready" ? "尚未勾选" : "解析失败或没有可读文本")
    await expect(button("选入已就绪资料")).toHaveCount(status === "ready" ? 1 : 0)
    await page.screenshot({animations:"disabled",path:info.outputPath(status + ".png")})
  })
}

for (const profile of ["local","personal","strict","denied","personal-denied","invalid"]) {
  test("联网引导 " + profile, async ({page,request,baseURL},info) => {
    const {select,button,open,trigger} = await course(page,request,baseURL!, "联网" + profile)
    const denied = profile.endsWith("denied")
    const personal = profile.startsWith("personal")
    const local = profile === "local" || profile === "invalid"
    if (profile === "invalid") {
      await page.route(baseURL + "/api/v1/providers", async route => {
        const response = await route.fetch()
        const body = await response.json()
        body.slots = [...body.slots.filter((slot:{slot:string}) => slot.slot !== "web_search"),
          {slot:"web_search",config:{invalid:true}}]
        await route.fulfill({response,json:body})
      })
    }
    if (!local) {
      await page.route(baseURL + "/", async route => {
        const response = await route.fetch()
        await route.fulfill({response, body:(await response.text()).replace("<head>", '<head><meta name="exam-cloud" content="1">')})
      })
      await page.route(baseURL + "/api/v1/auth/refresh", route => route.fulfill({json:{access_token:"fixture",expires_in:3600}}))
      await page.route(baseURL + "/auth/me", route => route.fulfill({json:{name:"owner",
        profile:personal ? "personal" : "strict", allow_web_search:denied ? 0 : 1,
        capabilities:personal ? ["learning","models"] : []}}))
    }
    await page.goto("/")
    await select()
    await open()
    const toggle = page.getByTestId("composer-web-trigger")
    const menu = page.getByRole("region", {name:"联网搜索"})
    if (profile === "local") {
      await toggle.click()
      await expect(menu).toContainText("仅限资料时不可联网")
      await page.screenshot({animations:"disabled",path:info.outputPath("only.png")})
      await toggle.click()
    }
    await trigger.click()
    await page.getByRole("radio",{name:"智能混合"}).click()
    await button("关闭资料选择菜单").click()
    if (denied) {
      await expect(button("联网检索已禁用")).toBeDisabled()
      await expect(toggle).toHaveCount(0)
      if (personal) {
        await page.setViewportSize({width:390,height:844})
        await expect(button("发送")).toBeInViewport({ratio:1})
        await expect(button("联网检索已禁用")).toBeInViewport({ratio:1})
      }
      await button("查看联网受限原因").click()
      await expect(menu).toBeInViewport({ratio:1})
      await expect(menu.getByRole("button")).toHaveCount(0)
    } else await toggle.click()
    await expect(menu).toContainText(denied ? "管理员已关闭" : profile === "invalid" ? "配置已失效" : "尚未配置")
    await page.screenshot({animations:"disabled",path:info.outputPath(profile + ".png")})
    const manage = button("前往默认模型 → 联网搜索")
    if (local) {
      await manage.click()
      await expect(page.locator('[data-slot="web_search"]')).toBeInViewport()
      await expect(page.getByTestId("settings-tab-slots")).toHaveAttribute("aria-selected","true")
      await page.screenshot({animations:"disabled",path:info.outputPath("target.png")})
    } else {
      await expect(manage).toHaveCount(0)
      if (personal) await expect(menu).toContainText("电脑端切换到单机")
      else {
        await expect(menu).toContainText("联系管理员")
        await expect(button("常驻开启")).toHaveCount(0)
      }
      if (!denied) await expect(button("仅本轮")).toBeDisabled()
    }
  })
}
