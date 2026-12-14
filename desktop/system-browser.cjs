// Only the two bundled offline renderers need a browser. Keep CLI tools untouched.
const path = require("node:path")
const root = path.resolve(__dirname, "..")
const entries = ["interactive_html/scripts/verify_html.mjs", "visual_render/render_visuals.mjs"]
const index = entries.findIndex(entry => path.resolve(root, "backend/workspace/forge/skills", entry) === process.argv[1])
const executablePath = process.env.EXAMNOTEBOOK_DESKTOP_BROWSER
if (index === 0 && !executablePath) {
  // html_verifier maps no report to "skipped", retaining the static checks.
  console.error("未检测到本机 Edge 或 Chrome")
  process.exit(0)
}
if (index >= 0 && executablePath) {
  const { chromium } = require(path.join(root, "frontend/node_modules/playwright-core"))
  const launch = chromium.launch.bind(chromium)
  chromium.launch = options => launch({ ...options, executablePath })
}
