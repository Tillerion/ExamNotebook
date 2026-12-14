import { expect, type Page } from "@playwright/test"

// A reader or background indexer can still hold the workspace lease.
// Only retry an explicit busy refusal after checking that nothing switched.
export async function confirmMigration(page: Page, target: string, sources: string) {
  const current = page.getByTestId("storage-current-path")
  const original = await current.innerText()
  const submit = async () => {
    await page.getByRole("button", { name: "迁移数据目录", exact: true }).click()
    const done = page.waitForResponse(r =>
      r.request().method() === "PUT" && r.url().endsWith("/api/v1/settings/storage"))
    await page.getByRole("button", { name: "确认并开始迁移", exact: true }).click()
    return done
  }
  let response = await submit()
  if (response.status() === 409) {
    expect((await response.json()).detail.code).toBe("workspace_busy")
    await expect(page.getByText("工作区正被其他请求占用，请稍后再试迁移。")).toBeVisible()
    await expect(current).toHaveText(original)
    await expect(page.getByLabel("目标数据目录")).toHaveValue(target)
    await expect.poll(async () => {
      const rows: {index_status:string}[] = await (await page.request.get(sources)).json()
      return rows.map(row => row.index_status).filter(s => s === "indexing" || s === "not_indexed")
    }, {timeout: 20000}).toEqual([])
    response = await submit()
  }
  expect(response.status()).toBe(200)
  await expect(page.getByText("数据目录已完成迁移并切换，旧目录文件已保留。")).toBeVisible()
}
