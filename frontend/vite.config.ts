import { brotliCompressSync, constants, gzipSync } from "node:zlib"
import { createHash } from "node:crypto"
import { stripTypeScriptTypes } from "node:module"
import { cpSync, readdirSync, readFileSync, writeFileSync } from "node:fs"
import { createRequire } from "node:module"
import { execFileSync } from "node:child_process"
import { dirname, resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import { defineConfig } from "vite"
import { sandboxVendorPlugin } from "./sandboxVendorPlugin.ts"

const require = createRequire(import.meta.url)
const pdfPackage = dirname(require.resolve("pdfjs-dist/package.json"))

function buildRevision() {
  try {
    const sha = execFileSync("git", ["rev-parse", "--verify", "HEAD"], {
      cwd: import.meta.dirname, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"],
    }).trim()
    if (/^[0-9a-f]{40,64}$/.test(sha)) {
      const dirty = execFileSync("git", ["status", "--porcelain", "--", "."], {
        cwd: import.meta.dirname, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"],
      }).trim()
      return sha.slice(0, 8) + (dirty ? "（本地修改）" : "")
    }
  } catch { /* Source archive without Git metadata. */ }
  return "未知"
}

// A single content-addressed bundle, fetched only when saving PDFs.
// Include the installed PDF.js worker, CMaps and fonts, never remote URLs.
function readerEngine(){
  const files:Record<string,string>={}
  for(const dir of ["cmaps","standard_fonts","wasm","build"]){
    for(const name of readdirSync(resolve(pdfPackage,dir))){
      if(dir==="build" && !["pdf.min.mjs","pdf.worker.min.mjs"].includes(name))continue
      if(dir==="wasm" && !name.endsWith(".wasm"))continue
      files[name]=readFileSync(resolve(pdfPackage,dir,name)).toString("base64")
    }
  }
  const body=JSON.stringify(files)
  return {body,hash:createHash("sha256").update(body).digest("hex")}
}
const engine=readerEngine()

export default defineConfig({
  define: { __READER_ENGINE__: JSON.stringify(engine.hash), __WORKSPACE_BUILD__: JSON.stringify(buildRevision()) },
  build: {rolldownOptions:{output:{codeSplitting:{includeDependenciesRecursively:false,groups:[
    {name:"diagram-grammars",test:/mermaid[\/]dist[\/]chunks[\/].*?(?:pie|radar|packet|info|treemap|gitGraph|architecture|journey|quadrant|timeline|mindmap|kanban|sankey|flowDiagram|classDiagram|sequenceDiagram|stateDiagram|erDiagram|ganttDiagram|requirementDiagram|c4Diagram|xychartDiagram|blockDiagram|pieDiagram|quadrantChartDiagram|gitGraphDiagram|journeyDiagram|timelineDiagram|mindmapDiagram|sankeyDiagram|kanbanDiagram|architectureDiagram|radarDiagram|packetDiagram|infoDiagram|treemapDiagram)-[A-Z0-9]+\.mjs$/}
  ]}}}},
  plugins: [
    tailwindcss(),
    sandboxVendorPlugin(),
    {
      name: "examnotebook-pdf-resources",
      apply: "build",
      writeBundle({ dir }, bundle) {
        if (!dir) return
        for (const name of Object.keys(bundle)) {
          if (!/^assets\/[\w.-]+-[\w-]{8}\.(?:m?js|css)$/.test(name)) continue
          const path = resolve(dir, name)
          const bytes = readFileSync(path)
          if (bytes.length < 4096) continue
          writeFileSync(path + ".gz", gzipSync(bytes))
          writeFileSync(path + ".br", brotliCompressSync(bytes, { params: { [constants.BROTLI_PARAM_QUALITY]: 4 } }))
        }
        // Embed only the public, network-free reader in the navigation fallback.
        const worker = resolve(dir, "sw.js")
        writeFileSync(resolve(dir,"assets/reader-"+engine.hash+".json"),engine.body)
        const offline = ["vault.js", "offlinePage.js","readerStore.ts","readerMap.ts","documentPinch.ts","readerPage.js"].map(file => {
          const source=readFileSync(resolve("src/workspace", file), "utf8").replace(/^export /gm, "").replace("__PINNED_PDF__",engine.hash)
          return file.endsWith(".ts") ? stripTypeScriptTypes(source) : source
        }).join("\n")
        writeFileSync(worker, readFileSync(worker, "utf8").replace("'__OFFLINE_SCRIPT__'", () => JSON.stringify(offline)), "utf8")
        for (const folder of ["cmaps", "standard_fonts"]) {
          cpSync(resolve(pdfPackage, folder), resolve(dir, "pdf-resources", folder), {
            recursive: true,
          })
        }
      },
    },
  ],
})
