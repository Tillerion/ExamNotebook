import { expect, it } from "vitest"
import { groupSourceItems } from "./sourceGroups"
import type { SourceFolder, SourceItem } from "./types"

const folders = [
  { id: "math", name: "数学讲义" },
  { id: "notes", name: "笔记", system_kind: "notes" },
  { id: "empty", name: "空文件夹" },
] as SourceFolder[]
const sources = [
  { id: "root", filename: "练习.md", folder_id: "deleted" },
  { id: "one", filename: "第一章.md", folder_id: "math" },
  { id: "two", filename: "第二章.pdf", folder_id: "math" },
  { id: "three", filename: "导数.md", folder_id: "notes" },
] as SourceItem[]

it("keeps course folder order and places orphaned files below the folders", () => {
  const groups = groupSourceItems(sources, folders)
  expect(groups.map(({ label, items }) => [label, items.map(({ id }) => id)])).toEqual([
    ["数学讲义", ["one", "two"]],
    ["笔记", ["three"]],
    ["未分类资料", ["root"]],
  ])
})

it("searches file and folder names while retaining full folder membership for selection", () => {
  const [matchesFile] = groupSourceItems(sources, folders, " PDF ")
  expect(matchesFile.visibleItems.map(({ id }) => id)).toEqual(["two"])
  expect(matchesFile.items.map(({ id }) => id)).toEqual(["one", "two"])
  expect(groupSourceItems(sources, folders, "数学")[0].visibleItems).toHaveLength(2)
  expect(groupSourceItems(sources, folders, "没有匹配")).toEqual([])
})
