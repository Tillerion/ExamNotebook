/**
 * V2-6d Offline zero-network Chromium visual rasterizer & 16:9 slide PDF exporter.
 * Reuses local frontend/node_modules (echarts, mermaid, katex, playwright-core) with zero CDN access.
 */

import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../../../../..");
const frontendNodeModules = path.join(repoRoot, "frontend", "node_modules");
const require = createRequire(path.join(repoRoot, "frontend", "package.json"));

function loadChromium() {
  try {
    return require("playwright-core").chromium;
  } catch {
    return require("@playwright/test").chromium;
  }
}

const jobPath = process.argv[2];
if (!jobPath || !fs.existsSync(jobPath)) {
  console.error("Missing job JSON path");
  process.exit(2);
}

const job = JSON.parse(fs.readFileSync(jobPath, "utf8"));
const items = Array.isArray(job.items) ? job.items : [];
const outputDir = String(job.output_dir || "");
const pdfHtmlPath = job.pdf_html_path ? String(job.pdf_html_path) : "";
const pdfOutPath = job.pdf_out_path ? String(job.pdf_out_path) : "";

const echartsJs = path.join(frontendNodeModules, "echarts", "dist", "echarts.min.js");
const mermaidJs = path.join(frontendNodeModules, "mermaid", "dist", "mermaid.min.js");
const katexJs = path.join(frontendNodeModules, "katex", "dist", "katex.min.js");
const katexCss = path.join(frontendNodeModules, "katex", "dist", "katex.min.css");

function isDarkColor(hex) {
  const clean = String(hex || "").replace("#", "").trim();
  if (clean.length !== 6) return false;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return Number.isFinite(r) && (0.299 * r + 0.587 * g + 0.114 * b) < 128;
}

function buildChartOption(rawSpec, bgColor = "#ffffff", accentColor = "#1d4ed8") {
  let parsed = rawSpec;
  if (typeof rawSpec === "string") {
    parsed = JSON.parse(rawSpec, (key, value) => {
      if (["__proto__", "prototype", "constructor"].includes(key)) throw new Error("Invalid chart key");
      return value;
    });
  }
  if (!parsed || typeof parsed !== "object") {
    throw new Error("Invalid chart JSON");
  }
  const dark = isDarkColor(bgColor);
  const fg = dark ? "#f1f5f9" : "#0f172a";
  const muted = dark ? "#cbd5e1" : "#334155";
  const gridLine = dark ? "#334155" : "#e2e8f0";
  const basePalette = dark
    ? [accentColor || "#38bdf8", "#818cf8", "#34d399", "#fbbf24", "#f472b6", "#fb7185"]
    : [accentColor || "#1d4ed8", "#0284c7", "#059669", "#d97706", "#7c3aed", "#dc2626"];
  const palette = Array.from(new Set(basePalette));
  // Support both native ECharts option AND ExamNotebook shorthand ({type, title, labels/xAxis, series:[{name, values/data}]})
  if (Array.isArray(parsed.series) && !parsed.xAxis && !parsed.radar && (parsed.labels || parsed.categories)) {
    const chartType = parsed.type || "bar";
    const labels = parsed.labels || parsed.categories || [];
    if (chartType === "pie") {
      const s0 = parsed.series[0] || {};
      const vals = s0.data || s0.values || [];
      return {
        animation: false,
        backgroundColor: bgColor,
        color: palette,
        title: parsed.title ? { text: parsed.title, left: "center", textStyle: { fontSize: 15, color: fg, fontWeight: 600 } } : undefined,
        tooltip: { show: false },
        legend: { bottom: 6, textStyle: { fontSize: 12, color: muted } },
        series: [{
          type: "pie",
          radius: ["38%", "66%"],
          data: labels.map((name, i) => ({ name, value: vals[i] ?? 0 })),
          label: { fontSize: 12, color: fg },
        }],
      };
    }
    return {
      animation: false,
      backgroundColor: bgColor,
      color: palette,
      title: parsed.title ? { text: parsed.title, left: "center", textStyle: { fontSize: 15, color: fg, fontWeight: 600 } } : undefined,
      legend: { bottom: 4, textStyle: { fontSize: 12, color: muted } },
      grid: { left: 56, right: 24, top: parsed.title ? 48 : 24, bottom: 48, containLabel: true },
      xAxis: { type: "category", data: labels, axisLabel: { color: muted, fontSize: 12 }, axisLine: { lineStyle: { color: gridLine } } },
      yAxis: { type: "value", axisLabel: { color: muted, fontSize: 12 }, splitLine: { lineStyle: { color: gridLine } } },
      series: parsed.series.map((s) => ({
        name: s.name || "",
        type: s.type || chartType,
        data: s.data ?? s.values ?? [],
        smooth: chartType === "line" ? Boolean(s.smooth ?? true) : false,
        barMaxWidth: 38,
      })),
    };
  }
  return {
    backgroundColor: bgColor,
    ...parsed,
    animation: false,
  };
}

const results = {};
const chromium = loadChromium();
const browser = await chromium.launch({ headless: true });

try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 720 },
    deviceScaleFactor: 2,
  });

  // Libraries are injected from local, trusted bundles. Documents never need file access.
  await context.route("**/*", (route) => {
    const url = route.request().url();
    if (
      (pdfHtmlPath && !items.length && url === pathToFileURL(pdfHtmlPath).href) ||
      url.startsWith("data:") ||
      url.startsWith("blob:") ||
      url.startsWith("about:")
    ) {
      return route.continue();
    }
    return route.abort("blockedbyclient");
  });

  if (items.length > 0 && outputDir) {
    fs.mkdirSync(outputDir, { recursive: true });
    const page = await context.newPage();
    // A single invisible element must not consume the entire batch deadline.
    page.setDefaultTimeout(5000);
    await page.setContent(
      `<!doctype html><html><head><meta charset="utf-8"><style>
      * { box-sizing: border-box; }
      body { margin: 0; padding: 16px; background: #ffffff; font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Segoe UI", sans-serif; color: #0f172a; }
      #stage { display: inline-block; background: #ffffff; }
      </style></head><body><div id="stage"></div></body></html>`,
      { waitUntil: "domcontentloaded" },
    );

    let echartsLoaded = false;
    let mermaidLoaded = false;
    let katexLoaded = false;

    for (const item of items) {
      const id = String(item.id || "");
      const kind = String(item.kind || "");
      const code = String(item.code || "");
      const width = Math.max(240, Math.min(1280, Number(item.width) || 820));
      const height = Math.max(120, Math.min(900, Number(item.height) || 440));
      const bg = String(item.background || "#ffffff");
      const accent = String(item.accent || "#1d4ed8");
      const accentSoft = String(item.accent_soft || "#dbeafe");
      const outPath = path.join(outputDir, `${id}.png`);

      try {
        if (kind === "chart" || kind === "echarts") {
          if (!echartsLoaded && fs.existsSync(echartsJs)) {
            await page.addScriptTag({ path: echartsJs });
            echartsLoaded = true;
          }
          const option = buildChartOption(code, bg, accent);
          if (item.handout) {
            // The 840px plot is printed at approximately 16 cm.
            option.textStyle = { fontFamily: "Microsoft YaHei, sans-serif", fontSize: 18 };
            if (option.title?.textStyle) option.title.textStyle.fontSize = 21;
            if (option.legend?.textStyle) option.legend.textStyle.fontSize = 18;
            if (option.xAxis?.axisLabel) Object.assign(option.xAxis.axisLabel, {
              fontSize: 18, width: 128, overflow: "break", lineHeight: 21,
            });
            if (option.yAxis?.axisLabel) option.yAxis.axisLabel.fontSize = 18;
          }
          if (item.mono && Array.isArray(option.series)) {
            option.color = ["#111111", "#626262", "#989898", "#393939"];
            option.series.forEach((series, i) => {
              const line = ["solid", "dashed", "dotted"][i % 3];
              series.lineStyle = { ...series.lineStyle, type: line, width: 2.5 };
              series.symbol = ["circle", "rect", "triangle", "diamond"][i % 4];
              series.showSymbol = true;
              if (series.type === "bar" || series.type === "pie") {
                series.label = { show: true, formatter: series.type === "pie" ? "{b}: {c}" : "{c}" };
              }
            });
          }
          await page.evaluate(({ opt, w, h, bgColor }) => {
            const stage = document.getElementById("stage");
            stage.style.background = bgColor;
            stage.innerHTML = `<div id="chartBox" style="width:${w}px;height:${h}px;background:${bgColor};"></div>`;
            const el = document.getElementById("chartBox");
            const chart = window.echarts.init(el, null, { renderer: "canvas", width: w, height: h });
            chart.setOption(opt);
          }, { opt: option, w: width, h: height, bgColor: bg });
          await page.waitForTimeout(80);
          await page.locator("#chartBox").screenshot({ path: outPath });
          results[id] = { ok: true, path: outPath };
        } else if (kind === "mermaid") {
          if (!mermaidLoaded && fs.existsSync(mermaidJs)) {
            await page.addScriptTag({ path: mermaidJs });
            mermaidLoaded = true;
          }
          const darkMode = isDarkColor(bg);
          const rendered = await page.evaluate(async ({ src, w, bgColor, isDark, acc, accSoft, fgColor }) => {
            const stage = document.getElementById("stage");
            stage.style.background = bgColor;
            stage.innerHTML = `<div id="mermaidBox" style="display:inline-block;max-width:${w}px;padding:18px 22px;background:${bgColor};"></div>`;
            window.mermaid.initialize({
              startOnLoad: false,
              securityLevel: "strict",
              theme: "base",
              themeVariables: isDark
                ? {
                    background: bgColor,
                    primaryColor: "#172b47",
                    primaryTextColor: "#f8fafc",
                    primaryBorderColor: acc,
                    lineColor: acc,
                    secondaryColor: "#1e293b",
                    tertiaryColor: "#0f172a",
                    edgeLabelBackground: "#131f33",
                    fontSize: "16px",
                    fontFamily: "Microsoft YaHei, PingFang SC, Segoe UI, sans-serif",
                  }
                : {
                    background: bgColor,
                    primaryColor: accSoft,
                    primaryTextColor: fgColor,
                    primaryBorderColor: acc,
                    lineColor: acc,
                    secondaryColor: "#f8fafc",
                    tertiaryColor: "#ffffff",
                    edgeLabelBackground: bgColor,
                    fontSize: "16px",
                    fontFamily: "Microsoft YaHei, PingFang SC, Segoe UI, sans-serif",
                  },
              flowchart: { useMaxWidth: true, htmlLabels: true, nodeSpacing: 34, rankSpacing: 44, curve: "basis", padding: 14 },
            });
            const box = document.getElementById("mermaidBox");
            const out = await window.mermaid.render("m_" + Math.random().toString(36).slice(2), src);
            box.innerHTML = out.svg;
            const svg = box.querySelector("svg");
            if (!svg) return false;
            svg.style.maxWidth = `${w - 36}px`;
            svg.style.height = "auto";
            return true;
          }, { src: code, w: width, bgColor: bg, isDark: darkMode, acc: accent, accSoft: accentSoft, fgColor: String(item.color || "#0f172a") });
          if (!rendered) throw new Error("Mermaid rendered empty SVG");
          await page.waitForTimeout(60);
          await page.locator("#mermaidBox").screenshot({ path: outPath });
          results[id] = { ok: true, path: outPath };
        } else if (kind === "svg") {
          await page.evaluate(async ({ svgMarkup, w, h, bgColor }) => {
            const stage = document.getElementById("stage");
            stage.style.background = bgColor;
            // Chromium can decode a zero-sized viewBox as an empty image with a
            // fallback size. Inspect the detached XML only, never mount its nodes.
            const root = new DOMParser().parseFromString(svgMarkup, "image/svg+xml").documentElement;
            const view = root.viewBox?.baseVal;
            if (root.localName !== "svg" ||
                (root.hasAttribute("viewBox") && !(view?.width > 0 && view.height > 0)) ||
                ["width", "height"].some(key => parseFloat(root.getAttribute(key)) <= 0)) {
              throw new Error("Invalid SVG viewport");
            }
            const img = new Image();
            img.id = "svgBox";
            // A viewBox alone supplies a ratio, but no width for the shrink-to-fit stage.
            // Keep SVG in image mode and let Chromium resolve its intrinsic ratio.
            img.style.width = w + "px";
            img.style.display = "block";
            img.style.background = bgColor;
            img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svgMarkup);
            stage.replaceChildren(img);
            const timer = setTimeout(() => img.removeAttribute("src"), 5000);
            try {
              await img.decode();
            } finally {
              clearTimeout(timer);
            }
            const height = img.getBoundingClientRect().height;
            if (height > h) {
              img.style.width = (w * h / height) + "px";
              img.style.height = h + "px";
            }
            const box = img.getBoundingClientRect();
            if (!(box.width >= 1 && box.height >= 1 && box.width <= w && box.height <= h)) {
              throw new Error("Invalid SVG dimensions");
            }
          }, { svgMarkup: code, w: width, h: height, bgColor: bg });
          await page.locator("#svgBox").screenshot({ path: outPath });
          results[id] = { ok: true, path: outPath };
        } else if (kind === "formula") {
          if (!katexLoaded && fs.existsSync(katexJs) && fs.existsSync(katexCss)) {
            await page.addStyleTag({ path: katexCss });
            await page.addScriptTag({ path: katexJs });
            katexLoaded = true;
          }
          await page.evaluate(({ tex, fg, bgColor }) => {
            const stage = document.getElementById("stage");
            stage.style.background = bgColor;
            stage.innerHTML = `<div id="mathBox" style="display:inline-block;padding:12px 18px;font-size:24px;color:${fg};background:${bgColor};"></div>`;
            const box = document.getElementById("mathBox");
            window.katex.render(tex, box, { displayMode: true, throwOnError: false, strict: "ignore", trust: false });
          }, { tex: code, fg: String(item.color || "#0f172a"), bgColor: bg });
          await page.waitForTimeout(40);
          await page.locator("#mathBox").screenshot({ path: outPath, omitBackground: bg === "transparent" });
          results[id] = { ok: true, path: outPath };
        } else {
          results[id] = { ok: false, error: `Unsupported kind: ${kind}` };
        }
      } catch (err) {
        results[id] = { ok: false, error: String(err && err.message ? err.message : err) };
      }
      // Only acknowledge complete screenshots, even if a later item stalls.
      if (results[id].ok) console.log("__VIS_DONE__:" + JSON.stringify(id));
    }
    await page.close();
  }

  let pdfOk = false;
  let pdfError = "";
  if (pdfHtmlPath && pdfOutPath && fs.existsSync(pdfHtmlPath)) {
    try {
      const pdfPage = await context.newPage();
      await pdfPage.setViewportSize({ width: 1280, height: 720 });
      await pdfPage.goto(pathToFileURL(pdfHtmlPath).href, { waitUntil: "load" });
      await pdfPage.waitForTimeout(300);
      await pdfPage.pdf({
        path: pdfOutPath,
        width: "13.333in",
        height: "7.5in",
        printBackground: true,
        margin: { top: "0", right: "0", bottom: "0", left: "0" },
      });
      await pdfPage.close();
      pdfOk = fs.existsSync(pdfOutPath);
    } catch (err) {
      pdfError = String(err && err.message ? err.message : err);
    }
  }

  console.log("__VIS_JSON__:" + JSON.stringify({ results, pdf_ok: pdfOk, pdf_error: pdfError }));
} finally {
  await browser.close();
}
