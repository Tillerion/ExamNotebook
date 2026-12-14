/**
 * V2-6a Headless Chromium Automated Verification Script for Forge Interactive HTML.
 * Uses local frontend/node_modules/playwright-core (zero extra Python Playwright install).
 *
 * Usage: node verify_html.mjs <path-to-bundled-html-file>
 * Prints single JSON report to stdout.
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "../../../../../..");
const require = createRequire(import.meta.url);

function loadPlaywright() {
  const candidates = [
    path.join(REPO_ROOT, "frontend/node_modules/playwright-core"),
    path.join(REPO_ROOT, "frontend/node_modules/playwright"),
  ];
  for (const modPath of candidates) {
    if (fs.existsSync(modPath)) {
      return require(modPath);
    }
  }
  throw new Error("Local playwright-core not found under frontend/node_modules");
}

async function run() {
  const htmlPath = process.argv[2];
  if (!htmlPath || !fs.existsSync(htmlPath)) {
    throw new Error(`HTML file not found: ${htmlPath}`);
  }
  const htmlContent = fs.readFileSync(htmlPath, "utf-8");
  const { chromium } = loadPlaywright();

  const report = {
    passed: false,
    checked_at: new Date().toISOString(),
    page_errors: [],
    console_errors: [],
    blocked_requests: [],
    katex_errors: 0,
    empty_visual_count: 0,
    desktop_overflow_px: 0,
    mobile_overflow_px: 0,
    interactions_tested: 0,
    interactions_changed: 0,
    issues: [],
    summary: "",
  };

  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({
      viewport: { width: 1280, height: 820 },
      offline: true,
    });
    const page = await context.newPage();

    // Hard-block all outbound network requests
    await page.route("**/*", (route) => {
      const url = route.request().url();
      if (url.startsWith("data:") || url.startsWith("blob:") || url === "about:blank") {
        return route.continue();
      }
      report.blocked_requests.push(url.slice(0, 160));
      return route.abort("blockedbyclient");
    });

    page.on("pageerror", (err) => {
      const msg = String(err?.message || err);
      const stackLine = String(err?.stack || "")
        .split("\n")
        .slice(1, 3)
        .map((s) => s.trim())
        .filter(Boolean)
        .join(" | ");
      const combined = stackLine ? `${msg} (${stackLine})` : msg;
      report.page_errors.push(combined.slice(0, 320));
    });
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        const text = msg.text().slice(0, 260);
        if (!text.includes("ERR_BLOCKED_BY_CLIENT")) {
          report.console_errors.push(text);
        }
      }
    });

    await page.setContent(htmlContent, { waitUntil: "load", timeout: 15000 });
    await page.waitForTimeout(450);

    // 1. Desktop structure, KaTeX, visual element sizing & overflow check
    const desktopAudit = await page.evaluate(() => {
      const bodyTextLen = (document.body?.innerText || "").trim().length;
      const katexErrors = document.querySelectorAll(".katex-error").length;
      // Detect raw unrendered $$ LaTeX leaked into visible non-code text (e.g. broken by unescaped `<`)
      let unrenderedMathLeaks = 0;
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (!parent || parent.closest("script, style, code, pre, textarea, .katex")) continue;
        const txt = node.nodeValue || "";
        if (txt.includes("$$") && /\\[a-zA-Z]+/.test(txt)) {
          unrenderedMathLeaks += 1;
        }
      }
      const overflowPx = Math.max(
        0,
        Math.round(document.documentElement.scrollWidth - window.innerWidth),
      );
      let emptyVisuals = 0;
      const visuals = document.querySelectorAll("canvas, svg");
      for (const el of visuals) {
        // Ignore tiny inline icon SVGs inside buttons or KaTeX
        if (el.closest(".katex, button")) continue;
        const style = window.getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden") continue;
        const rect = el.getBoundingClientRect();
        if (rect.width < 12 || rect.height < 12) {
          emptyVisuals += 1;
          continue;
        }
        if (el.tagName.toLowerCase() === "svg") {
          const shapeCount = el.querySelectorAll("path, rect, circle, ellipse, line, polygon, polyline").length;
          if (shapeCount === 0) {
            emptyVisuals += 1;
          }
        }
      }
      return { bodyTextLen, katexErrors, unrenderedMathLeaks, overflowPx, emptyVisuals };
    });

    report.katex_errors = desktopAudit.katexErrors + desktopAudit.unrenderedMathLeaks;
    report.empty_visual_count = desktopAudit.emptyVisuals;
    report.desktop_overflow_px = desktopAudit.overflowPx;

    if (desktopAudit.bodyTextLen < 40) {
      report.issues.push(`页面正文内容过少（仅 ${desktopAudit.bodyTextLen} 字符），可能未正确渲染`);
    }
    if (desktopAudit.katexErrors > 0) {
      report.issues.push(`存在 ${desktopAudit.katexErrors} 处 KaTeX 数学公式解析错误 (.katex-error)`);
    }
    if (desktopAudit.unrenderedMathLeaks > 0) {
      report.issues.push(`存在 ${desktopAudit.unrenderedMathLeaks} 处未渲染的原始 $$ LaTeX 源码（请检查公式中是否误写了未转义的 < 符号，需改为 \\lt）`);
    }
    if (desktopAudit.emptyVisuals > 0) {
      report.issues.push(`发现 ${desktopAudit.emptyVisuals} 个空白或零尺寸的 SVG/Canvas 主图形容器（初始未绘制出任何图形元素）`);
    }
    if (desktopAudit.overflowPx > 80) {
      report.issues.push(`桌面端（1280px）存在严重横向溢出 ${desktopAudit.overflowPx}px`);
    } else if (desktopAudit.overflowPx > 16) {
      report.warnings = report.warnings || [];
      report.warnings.push(`桌面端轻微横向溢出 ${desktopAudit.overflowPx}px`);
    }

    // 2. Interactive controls smoke test (sliders, buttons, selects, radios)
    const snapshotDom = async () =>
      page.evaluate(() => {
        const text = (document.body?.innerText || "").slice(0, 6000);
        const canvasSig = Array.from(document.querySelectorAll("canvas"))
          .slice(0, 3)
          .map((c) => {
            try {
              return c.toDataURL().slice(0, 120);
            } catch {
              return `${c.width}x${c.height}`;
            }
          })
          .join("|");
        const svgSig = Array.from(document.querySelectorAll("svg"))
          .filter((s) => !s.closest(".katex, button"))
          .slice(0, 3)
          .map((s) => s.innerHTML.slice(0, 400))
          .join("|");
        return `${text}::${canvasSig}::${svgSig}`;
      });

    // Test up to 2 range sliders
    const sliders = page.locator('input[type="range"]');
    const sliderCount = Math.min(2, await sliders.count());
    for (let i = 0; i < sliderCount; i += 1) {
      const slider = sliders.nth(i);
      if (!(await slider.isVisible().catch(() => false))) continue;
      const before = await snapshotDom();
      const changed = await slider.evaluate((el) => {
        const min = Number(el.min || 0);
        const max = Number(el.max || 100);
        const cur = Number(el.value || min);
        const mid = min + (max - min) * 0.72;
        const next = Math.abs(cur - mid) < 0.01 ? min + (max - min) * 0.25 : mid;
        el.value = String(next);
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return true;
      }).catch(() => false);
      if (changed) {
        report.interactions_tested += 1;
        await page.waitForTimeout(160);
        const after = await snapshotDom();
        if (after !== before) report.interactions_changed += 1;
      }
    }

    // Test up to 3 visible buttons (presets, step, quiz submit, tabs)
    const buttons = page.locator("button:not([disabled])");
    const btnCount = await buttons.count();
    let clicked = 0;
    for (let i = 0; i < btnCount && clicked < 3; i += 1) {
      const btn = buttons.nth(i);
      if (!(await btn.isVisible().catch(() => false))) continue;
      const before = await snapshotDom();
      await btn.click({ timeout: 2500 }).catch(() => {});
      clicked += 1;
      report.interactions_tested += 1;
      await page.waitForTimeout(160);
      const after = await snapshotDom();
      if (after !== before) report.interactions_changed += 1;
    }

    // 3. Dark theme postMessage smoke check
    await page.evaluate(() => {
      window.postMessage({ type: "forge-theme", theme: "dark" }, "*");
    });
    await page.waitForTimeout(120);

    // 4. Mobile 390px horizontal overflow check
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(200);
    const mobileOverflow = await page.evaluate(() =>
      Math.max(0, Math.round(document.documentElement.scrollWidth - window.innerWidth)),
    );
    report.mobile_overflow_px = mobileOverflow;
    if (mobileOverflow > 80) {
      report.issues.push(`移动端窄屏（390px）存在严重横向溢出 ${mobileOverflow}px`);
    } else if (mobileOverflow > 24) {
      report.warnings = report.warnings || [];
      report.warnings.push(`移动端窄屏轻微横向溢出 ${mobileOverflow}px`);
    }

    if (report.interactions_tested >= 3 && report.interactions_changed === 0) {
      report.issues.push(`交互控件无响应（测试了 ${report.interactions_tested} 个控件均未引起任何 DOM/SVG/Canvas 状态变化，请检查事件绑定或脚本是否被截断）`);
    }
    if (report.blocked_requests.length > 0) {
      report.issues.push(`页面尝试发起 ${report.blocked_requests.length} 次外网请求（已拦截）：${report.blocked_requests[0]}`);
    }
    if (report.page_errors.length > 0) {
      report.issues.push(`页面运行时脚本错误：${report.page_errors[0]}`);
    }
    if (report.console_errors.length > 0) {
      report.issues.push(`控制台错误：${report.console_errors[0]}`);
    }

    report.passed = report.issues.length === 0;
    report.summary = report.passed
      ? `质检通过（测试 ${report.interactions_tested} 处交互、${report.interactions_changed} 处状态响应，0 报错，桌面/窄屏无溢出）`
      : `发现 ${report.issues.length} 项问题：${report.issues.slice(0, 2).join("；")}`;
  } finally {
    await browser.close();
  }

  process.stdout.write(JSON.stringify(report));
}

run().catch((err) => {
  const fail = {
    passed: false,
    checked_at: new Date().toISOString(),
    page_errors: [String(err?.message || err)],
    console_errors: [],
    blocked_requests: [],
    katex_errors: 0,
    empty_visual_count: 0,
    desktop_overflow_px: 0,
    mobile_overflow_px: 0,
    interactions_tested: 0,
    interactions_changed: 0,
    issues: [`Playwright 质检执行异常：${String(err?.message || err)}`],
    summary: "Playwright 质检执行异常",
  };
  process.stdout.write(JSON.stringify(fail));
  process.exit(1);
});
