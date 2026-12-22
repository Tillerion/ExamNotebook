import type { TestInfo } from "@playwright/test"
import {execFileSync} from "node:child_process"
import {existsSync,readFileSync} from "node:fs"
import {join} from "node:path"
import {fileURLToPath} from "node:url"
export function seedRows(info: TestInfo, sql: string, parameters: unknown[]) {
  const sandbox = info.config.metadata.storageSandbox as string
  const configRoot = join(sandbox, "workspace-config")
  const location = join(configRoot, "workspace-location.json")
  const root = existsSync(location) ? JSON.parse(readFileSync(location, "utf-8")).path : join(configRoot, "workspace")
  const database = join(root, "workspace.sqlite3")
  execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url)), [
    "-c", "import json,sqlite3,sys; data=json.load(sys.stdin); db=sqlite3.connect(sys.argv[1]); db.execute(data[0],data[1]); db.commit()",
    database,
  ], { input: JSON.stringify([sql, parameters]), env: { ...process.env, PYTHONUTF8: "1" } })
}
