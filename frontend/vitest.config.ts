import { defineConfig } from "vitest/config"
import { sandboxVendorPlugin } from "./sandboxVendorPlugin.ts"

export default defineConfig({
  plugins: [sandboxVendorPlugin()],
  test: {
    include: ["src/**/*.test.{ts,tsx}"],
  },
})
