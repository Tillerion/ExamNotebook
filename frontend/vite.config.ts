import { cpSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import { defineConfig } from "vite"
import { sandboxVendorPlugin } from "./sandboxVendorPlugin.ts"

const require = createRequire(import.meta.url)
const pdfPackage = dirname(require.resolve("pdfjs-dist/package.json"))

export default defineConfig({
  plugins: [
    tailwindcss(),
    sandboxVendorPlugin(),
    {
      name: "examnotebook-pdf-resources",
      apply: "build",
      writeBundle({ dir }) {
        if (!dir) return
        for (const folder of ["cmaps", "standard_fonts"]) {
          cpSync(resolve(pdfPackage, folder), resolve(dir, "pdf-resources", folder), {
            recursive: true,
          })
        }
      },
    },
  ],
})
