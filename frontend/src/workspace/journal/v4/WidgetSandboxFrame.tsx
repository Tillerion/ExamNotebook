import { allowRemoteSandbox, remote, subscribe } from "../../../cloud/client"
import { Code2, Maximize2, Minimize2, RotateCcw } from "lucide-react"
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react"
import { SafePlainMathContent } from "../SafeMarkdownContent"
import type { V4SandboxLib, V4WidgetPart } from "./types"

export const SANDBOX_PERMISSIONS = "allow-scripts"
export const SANDBOX_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none';"

const MIN_FRAME_HEIGHT = 80
const MAX_FRAME_HEIGHT = 3200

const VOID_HTML_TAGS = new Set([
  "area",
  "base",
  "br",
  "col",
  "embed",
  "hr",
  "img",
  "input",
  "link",
  "meta",
  "param",
  "source",
  "track",
  "wbr",
])

export interface LoadedSandboxLibs {
  katexCss?: string
  katexJs?: string
  echartsJs?: string
  threeJs?: string
}

export interface SandboxThemeSnapshot {
  theme: "light" | "dark"
  accent: string
  accentFill: string
  bg: string
  surface: string
  text: string
  muted: string
  border: string
  labelSize?: number
  reducedMotion: boolean
}

function shouldUseHostedSandboxFrame(): boolean {
  if (typeof window === "undefined" || typeof navigator === "undefined") return false
  if (/jsdom/i.test(navigator.userAgent)) return false
  return window.location.protocol === "http:" || window.location.protocol === "https:"
}

export function getWidgetSandboxHostUrl(
  isRemote: boolean = remote,
  sandboxAllowed: boolean = allowRemoteSandbox(),
): string | null {
  if (!sandboxAllowed) return null
  return isRemote ? "/sandbox/frame" : "/api/v1/sandbox/frame"
}

export function readSandboxThemeSnapshot(): SandboxThemeSnapshot {
  if (typeof document === "undefined") {
    return {
      theme: "light",
      accent: "#145c52",
      accentFill: "#145c52",
      bg: "#ffffff",
      surface: "#f7f8f7",
      text: "#16211e",
      muted: "#4a5954",
      border: "#d7ddd9",
      reducedMotion: false,
    }
  }
  const ws = document.querySelector(".sn-workspace")
  const isDark =
    document.documentElement.getAttribute("data-theme") === "dark" ||
    ws?.getAttribute("data-theme") === "dark"
  const styleTarget = (ws instanceof HTMLElement ? ws : document.documentElement)
  const cs = typeof getComputedStyle === "function" ? getComputedStyle(styleTarget) : null
  const getVar = (name: string, fallback: string) => {
    const val = cs?.getPropertyValue(name)?.trim()
    return val || fallback
  }
  const reducedMotion =
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches

  return {
    theme: isDark ? "dark" : "light",
    accent: getVar("--sn-accent", isDark ? "#56cbb8" : "#145c52"),
    accentFill: getVar("--sn-accent-fill", isDark ? "#167365" : "#145c52"),
    bg: getVar("--sn-paper", isDark ? "#161b20" : "#ffffff"),
    labelSize: Math.min(24, Math.max(10, Math.round((parseFloat(getVar("--sn-study-size", "17.5")) || 17.5) * .8))),
    surface: isDark ? "#1d242b" : "#f7f8f7",
    text: isDark ? "#edf1f4" : "#16211e",
    muted: isDark ? "#a1aeb8" : "#4a5954",
    border: isDark ? "#313940" : "#d7ddd9",
    reducedMotion,
  }
}

/**
 * Strip trailing incomplete tags and close unclosed open HTML tags during streaming preview.
 */
export function processPartialHtml(html: string): string {
  if (!html) return ""
  let cleaned = html.replace(/<[^>]*$/, "")
  const stack: string[] = []
  const tagRe = /<\/?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?(\/?)>/g
  let m: RegExpExecArray | null
  while ((m = tagRe.exec(cleaned)) !== null) {
    const full = m[0]
    const tagName = m[1].toLowerCase()
    const selfClosing = m[2] === "/" || VOID_HTML_TAGS.has(tagName)
    if (full.startsWith("</")) {
      const idx = stack.lastIndexOf(tagName)
      if (idx !== -1) stack.splice(idx)
    } else if (!selfClosing) {
      stack.push(tagName)
    }
  }
  for (let i = stack.length - 1; i >= 0; i -= 1) {
    cleaned += `</${stack[i]}>`
  }
  return cleaned
}

function sanitizeWidgetHtmlMarkup(html: string): string {
  return html
    .replace(/<meta\b[^>]*>/gi, "")
    .replace(/<base\b[^>]*>/gi, "")
    .replace(/<link\b[^>]*>/gi, "")
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
    .replace(/<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi, "")
}

function escapeCloseTag(content: string, tag: "style" | "script"): string {
  const re = new RegExp(`</(${tag})`, "gi")
  return content.replace(re, "<\\/$1")
}

function serializeSafeJson(value: unknown): string {
  return JSON.stringify(value ?? {}).replace(/</g, "\\u003c")
}

export async function loadOfflineSandboxLibs(
  libs: readonly V4SandboxLib[],
): Promise<LoadedSandboxLibs> {
  const result: LoadedSandboxLibs = {}
  const tasks: Promise<void>[] = []

  if (libs.includes("katex")) {
    tasks.push(
      import("virtual:study-sandbox-katex").then((mod) => {
        result.katexCss = mod.katexCss
        result.katexJs = mod.katexJs
      }),
    )
  }
  if (libs.includes("echarts")) {
    tasks.push(
      import("virtual:study-sandbox-echarts").then((mod) => {
        result.echartsJs = mod.echartsJs
      }),
    )
  }
  if (libs.includes("three")) {
    tasks.push(
      import("virtual:study-sandbox-three").then((mod) => {
        result.threeJs = mod.threeJs
      }),
    )
  }

  await Promise.all(tasks)
  return result
}

function buildBaseThemeCss(theme: SandboxThemeSnapshot): string {
  const isDark = theme.theme === "dark"
  const trackBg = isDark ? "rgba(255, 255, 255, 0.18)" : "#e5e7eb"
  const thumbBg = isDark ? "#f8fafc" : "#ffffff"
  const thumbBorder = isDark ? "rgba(255, 255, 255, 0.38)" : "rgba(15, 23, 42, 0.18)"
  const btnHoverBg = isDark ? "rgba(255, 255, 255, 0.08)" : "rgba(15, 23, 42, 0.05)"
  const kpiBg = isDark ? "rgba(255, 255, 255, 0.055)" : "#f6f7f9"
  const kpiBorder = isDark ? "rgba(255, 255, 255, 0.07)" : "rgba(15, 23, 42, 0.05)"
  return `
    :root {
      --sn-bg: ${theme.bg};
      --sn-surface: ${theme.surface};
      --sn-text: ${theme.text};
      --sn-muted: ${theme.muted};
      --sn-border: ${theme.border};
      --sn-accent: ${theme.accent};
      --sn-accent-fill: ${theme.accentFill};
      color-scheme: ${theme.theme};
    }
    *, *::before, *::after { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      height: auto;
      min-height: 0;
      background: var(--sn-bg);
      color: var(--sn-text);
      font-family: "Google Sans Text", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
      font-size: var(--sn-widget-size, 14px);
      line-height: 1.55;
      font-variant-numeric: tabular-nums;
      overflow-x: hidden;
      -webkit-font-smoothing: antialiased;
    }
    #sn-widget-root {
      padding: 16px 18px 18px;
      width: 100%;
      display: flow-root;
    }
    :where(h1, h2, h3, h4) {
      margin: 0 0 6px;
      font-weight: 700;
      letter-spacing: -0.015em;
      color: var(--sn-text);
    }
    button, input, select { font: inherit; color: inherit; }
    :where(button) {
      appearance: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      padding: 6px 13px;
      border-radius: 9px;
      border: 1px solid var(--sn-border);
      background: var(--sn-surface);
      color: var(--sn-text);
      font-size: 13px;
      font-weight: 500;
      line-height: 1.3;
      cursor: pointer;
      transition: background-color 120ms ease, border-color 120ms ease, transform 80ms ease;
    }
    :where(button):hover:not(:disabled) {
      background: ${btnHoverBg};
      border-color: var(--sn-accent);
    }
    :where(button):active:not(:disabled) {
      transform: translateY(0.5px);
    }
    :where(button):disabled {
      opacity: 0.45;
      cursor: not-allowed;
    }
    :where(input[type="range"]) {
      -webkit-appearance: none;
      appearance: none;
      width: 100%;
      height: 24px;
      background: transparent;
      accent-color: var(--sn-accent-fill);
      cursor: pointer;
      margin: 2px 0;
    }
    :where(input[type="range"])::-webkit-slider-runnable-track {
      height: 7px;
      border-radius: 999px;
      background: ${trackBg};
    }
    :where(input[type="range"])::-webkit-slider-thumb {
      -webkit-appearance: none;
      appearance: none;
      width: 20px;
      height: 20px;
      border-radius: 50%;
      background: ${thumbBg};
      border: 1.5px solid ${thumbBorder};
      box-shadow: 0 1px 5px rgba(0, 0, 0, 0.22);
      margin-top: -6.5px;
      transition: transform 110ms ease, border-color 110ms ease, box-shadow 110ms ease;
    }
    :where(input[type="range"]):hover::-webkit-slider-thumb {
      transform: scale(1.07);
      border-color: var(--sn-accent);
    }
    :where(input[type="range"]):focus-visible {
      outline: none;
    }
    :where(input[type="range"]):focus-visible::-webkit-slider-thumb {
      box-shadow: 0 0 0 3px color-mix(in srgb, var(--sn-accent) 28%, transparent), 0 1px 5px rgba(0, 0, 0, 0.22);
      border-color: var(--sn-accent);
    }
    :where(input[type="range"])::-moz-range-track {
      height: 7px;
      border-radius: 999px;
      background: ${trackBg};
    }
    :where(input[type="range"])::-moz-range-thumb {
      width: 20px;
      height: 20px;
      border-radius: 50%;
      background: ${thumbBg};
      border: 1.5px solid ${thumbBorder};
      box-shadow: 0 1px 5px rgba(0, 0, 0, 0.22);
    }
    :where(input[type="number"], input[type="text"], select) {
      padding: 6px 10px;
      border-radius: 9px;
      border: 1px solid var(--sn-border);
      background: var(--sn-surface);
      color: var(--sn-text);
      font-size: 13px;
    }
    :where(canvas, svg) {
      max-width: 100%;
    }
    .sn-slider-row {
      display: flex;
      flex-direction: column;
      gap: 4px;
      margin: 10px 0;
    }
    .sn-slider-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
    }
    .sn-slider-label {
      font-size: 13px;
      font-weight: 600;
      color: var(--sn-text);
    }
    .sn-slider-val {
      font-size: 15px;
      font-weight: 700;
      color: var(--sn-accent);
      font-variant-numeric: tabular-nums;
    }
    .sn-slider-ticks {
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: var(--sn-muted);
      margin-top: -2px;
    }
    .sn-kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      gap: 10px;
    }
    .sn-kpi-grid:has(> :nth-child(4):last-child) {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .sn-kpi-grid:has(> :nth-child(6):last-child) {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
    .sn-kpi-grid-2 {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
    }
    .sn-kpi-grid-3 {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
    }
    @media (max-width: 460px) {
      .sn-kpi-grid:has(> :nth-child(6):last-child),
      .sn-kpi-grid-3 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
    }
    .sn-kpi {
      padding: 12px 14px;
      border-radius: 12px;
      background: ${kpiBg};
      border: 1px solid ${kpiBorder};
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .sn-kpi-label {
      font-size: 12px;
      font-weight: 500;
      color: var(--sn-muted);
    }
    .sn-kpi-value {
      font-size: 22px;
      font-weight: 750;
      letter-spacing: -0.025em;
      line-height: 1.2;
      color: var(--sn-text);
    }
    .sn-card {
      padding: 13px 15px;
      border-radius: 12px;
      background: ${kpiBg};
      border: 1px solid ${kpiBorder};
    }
    .sn-takeaway {
      margin-top: 12px;
      padding: 10px 13px;
      border-radius: 10px;
      background: ${kpiBg};
      border: 1px solid ${kpiBorder};
      font-size: 13px;
      line-height: 1.55;
      color: var(--sn-text);
    }
    ${
      theme.reducedMotion
        ? "*, *::before, *::after { animation-duration: 0.001ms !important; transition-duration: 0.001ms !important; }"
        : ""
    }
  `
}

export function buildPreviewSandboxHtml(params: {
  widgetId: string
  style: string
  html: string
  theme: SandboxThemeSnapshot
}): string {
  const safeStyle = escapeCloseTag(params.style, "style")
  const safeHtml = sanitizeWidgetHtmlMarkup(processPartialHtml(params.html))

  return `<!doctype html>
<html lang="zh-CN" data-theme="${params.theme.theme}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <meta http-equiv="Content-Security-Policy" content="${SANDBOX_CSP}" />
  <style id="sn-base-theme">${buildBaseThemeCss(params.theme)}</style>
  <style id="sn-widget-style">${safeStyle}</style>
</head>
<body data-theme="${params.theme.theme}">
  <div id="sn-widget-root">${safeHtml}</div>
  <script>
    (function () {
      var WIDGET_ID = ${JSON.stringify(params.widgetId)};
      var root = document.getElementById("sn-widget-root");
      var styleEl = document.getElementById("sn-widget-style");

      function morphChildren(targetParent, sourceParent) {
        var targetNodes = Array.prototype.slice.call(targetParent.childNodes);
        var sourceNodes = Array.prototype.slice.call(sourceParent.childNodes);
        var maxLen = Math.max(targetNodes.length, sourceNodes.length);
        for (var i = 0; i < maxLen; i++) {
          var existing = targetNodes[i];
          var incoming = sourceNodes[i];
          if (!incoming) {
            if (existing) targetParent.removeChild(existing);
            continue;
          }
          if (!existing) {
            targetParent.appendChild(incoming.cloneNode(true));
            continue;
          }
          if (existing.nodeType !== incoming.nodeType || existing.nodeName !== incoming.nodeName) {
            targetParent.replaceChild(incoming.cloneNode(true), existing);
            continue;
          }
          if (existing.nodeType === 3) {
            if (existing.nodeValue !== incoming.nodeValue) existing.nodeValue = incoming.nodeValue;
            continue;
          }
          if (existing.nodeType === 1) {
            var oldAttrs = existing.attributes;
            for (var a = oldAttrs.length - 1; a >= 0; a--) {
              var attrName = oldAttrs[a].name;
              if (!incoming.hasAttribute(attrName)) existing.removeAttribute(attrName);
            }
            var newAttrs = incoming.attributes;
            for (var b = 0; b < newAttrs.length; b++) {
              var attr = newAttrs[b];
              if (existing.getAttribute(attr.name) !== attr.value) {
                existing.setAttribute(attr.name, attr.value);
              }
            }
            morphChildren(existing, incoming);
          }
        }
      }

      function reportHeight() {
        if (!root) return;
        var rectH = root.getBoundingClientRect ? root.getBoundingClientRect().height : 0;
        var contentH = Math.max(root.scrollHeight || 0, rectH || 0);
        if (contentH <= 0) return;
        var h = Math.max(${MIN_FRAME_HEIGHT}, Math.min(${MAX_FRAME_HEIGHT}, Math.ceil(contentH + 4)));
        window.parent.postMessage({ type: "sn-sandbox-resize", widgetId: WIDGET_ID, height: h }, "*");
      }
      if (typeof ResizeObserver !== "undefined" && root) {
        new ResizeObserver(reportHeight).observe(root);
      }
      reportHeight();

      window.addEventListener("message", function (ev) {
        var data = ev && ev.data;
        if (!data || typeof data !== "object") return;
        if (data.type === "sn-widget-preview-update" && data.widgetId === WIDGET_ID) {
          if (typeof data.style === "string" && styleEl) {
            styleEl.textContent = data.style;
          }
          if (typeof data.html === "string" && root) {
            var tpl = document.createElement("template");
            tpl.innerHTML = data.html;
            morphChildren(root, tpl.content);
          }
          reportHeight();
        }
      });
    })();
  </script>
</body>
</html>`
}

export function buildInteractiveSandboxHtml(params: {
  widgetId: string
  style: string
  html: string
  script: string
  initialState: Record<string, unknown>
  theme: SandboxThemeSnapshot
  libs: LoadedSandboxLibs
}): string {
  const safeStyle = escapeCloseTag(params.style, "style")
  const safeHtml = sanitizeWidgetHtmlMarkup(params.html)
  const safeScript = escapeCloseTag(params.script, "script")

  const katexStyleTag = params.libs.katexCss
    ? `<style id="sn-lib-katex-css">${escapeCloseTag(params.libs.katexCss, "style")}</style>`
    : ""
  const katexScriptTag = params.libs.katexJs
    ? `<script id="sn-lib-katex-js">${escapeCloseTag(params.libs.katexJs, "script")}</script>`
    : ""
  const echartsScriptTag = params.libs.echartsJs
    ? `<script id="sn-lib-echarts-js">${escapeCloseTag(params.libs.echartsJs, "script")}</script>`
    : ""
  const threeScriptTag = params.libs.threeJs
    ? `<script id="sn-lib-three-js">${escapeCloseTag(params.libs.threeJs, "script")}</script>`
    : ""

  return `<!doctype html>
<html lang="zh-CN" data-theme="${params.theme.theme}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <meta http-equiv="Content-Security-Policy" content="${SANDBOX_CSP}" />
  ${katexStyleTag}
  <style id="sn-base-theme">${buildBaseThemeCss(params.theme)}</style>
  <style id="sn-widget-style">${safeStyle}</style>
</head>
<body data-theme="${params.theme.theme}">
  <div id="sn-widget-root">${safeHtml}</div>
  <script id="sn-initial-state" type="application/json">${serializeSafeJson(params.initialState)}</script>
  <script>
    (function () {
      var WIDGET_ID = ${JSON.stringify(params.widgetId)};
      var currentTheme = ${serializeSafeJson(params.theme)};
      var themeCallbacks = [];
      var initialState = {};
      try {
        var rawInit = document.getElementById("sn-initial-state");
        if (rawInit && rawInit.textContent) {
          initialState = JSON.parse(rawInit.textContent) || {};
        }
      } catch (_e) {
        initialState = {};
      }
      var userActivatedAt = 0;
      function markActivated() { userActivatedAt = Date.now(); }
      window.addEventListener("pointerdown", markActivated, true);
      window.addEventListener("keydown", markActivated, true);
      window.addEventListener("click", markActivated, true);

      function applyTheme(next) {
        if (!next || typeof next !== "object") return;
        currentTheme = next;
        document.documentElement.setAttribute("data-theme", next.theme || "light");
        document.body.setAttribute("data-theme", next.theme || "light");
        var rootStyle = document.documentElement.style;
        if (next.bg) rootStyle.setProperty("--sn-bg", next.bg);
        if (next.surface) rootStyle.setProperty("--sn-surface", next.surface);
        if (next.text) rootStyle.setProperty("--sn-text", next.text);
        if (next.muted) rootStyle.setProperty("--sn-muted", next.muted);
        if (next.border) rootStyle.setProperty("--sn-border", next.border);
        if (next.accent) rootStyle.setProperty("--sn-accent", next.accent);
        if (next.labelSize) rootStyle.setProperty("--sn-widget-size", next.labelSize + "px");
        if (next.accentFill) rootStyle.setProperty("--sn-accent-fill", next.accentFill);
        for (var i = 0; i < themeCallbacks.length; i++) {
          try { themeCallbacks[i](currentTheme); } catch (_err) {}
        }
      }

      window.StudySandbox = {
        getInitialState: function () {
          return Object.assign({}, initialState);
        },
        saveState: function (partial) {
          if (!partial || typeof partial !== "object") return;
          initialState = Object.assign({}, initialState, partial);
          window.parent.postMessage({
            type: "sn-sandbox-save-state",
            widgetId: WIDGET_ID,
            partial: partial
          }, "*");
        },
        askFollowUp: function (text) {
          if (typeof text !== "string") return;
          var cleaned = text.trim();
          if (!cleaned) return;
          var active = (Date.now() - userActivatedAt < 2500) || (typeof navigator !== "undefined" && navigator.userActivation && navigator.userActivation.isActive);
          window.parent.postMessage({
            type: "sn-sandbox-followup",
            widgetId: WIDGET_ID,
            text: cleaned.slice(0, 1000),
            userActivated: Boolean(active)
          }, "*");
        },
        getTheme: function () {
          return Object.assign({}, currentTheme);
        },
        onThemeChange: function (cb) {
          if (typeof cb === "function") themeCallbacks.push(cb);
        }
      };

      function reportHeight() {
        var root = document.getElementById("sn-widget-root");
        if (!root) return;
        var rectH = root.getBoundingClientRect ? root.getBoundingClientRect().height : 0;
        var contentH = Math.max(root.scrollHeight || 0, rectH || 0);
        if (contentH <= 0) return;
        var h = Math.max(${MIN_FRAME_HEIGHT}, Math.min(${MAX_FRAME_HEIGHT}, Math.ceil(contentH + 4)));
        window.parent.postMessage({ type: "sn-sandbox-resize", widgetId: WIDGET_ID, height: h }, "*");
      }
      if (typeof ResizeObserver !== "undefined") {
        var ro = new ResizeObserver(reportHeight);
        var r = document.getElementById("sn-widget-root");
        if (r) ro.observe(r);
      }
      window.addEventListener("load", reportHeight);
      setTimeout(reportHeight, 50);
      setTimeout(reportHeight, 200);
      setTimeout(reportHeight, 480);

      window.addEventListener("error", function (ev) {
        window.parent.postMessage({
          type: "sn-sandbox-error",
          widgetId: WIDGET_ID,
          message: ev && ev.message ? String(ev.message) : "交互脚本运行异常"
        }, "*");
      });
      window.addEventListener("unhandledrejection", function (ev) {
        var reason = ev && ev.reason;
        var msg = reason && reason.message ? reason.message : String(reason || "异步交互异常");
        window.parent.postMessage({
          type: "sn-sandbox-error",
          widgetId: WIDGET_ID,
          message: msg
        }, "*");
      });

      window.addEventListener("message", function (ev) {
        var data = ev && ev.data;
        if (!data || typeof data !== "object") return;
        if (data.type === "sn-sandbox-theme" && data.theme) {
          applyTheme(data.theme);
        }
      });
    })();
  </script>
  ${katexScriptTag}
  ${echartsScriptTag}
  ${echartsScriptTag ? `<script>(function(){var ec=window.echarts;if(!ec||ec.__snPatched||typeof ec.init!=="function")return;ec.__snPatched=true;var origInit=ec.init.bind(ec);function healOption(opt){if(!opt||typeof opt!=="object")return opt;if(opt.grid&&!Array.isArray(opt.grid)&&opt.grid.containLabel===undefined){opt.grid.containLabel=true;}if(!Array.isArray(opt.series))return opt;for(var i=0;i<opt.series.length;i++){var s=opt.series[i];if(!s||typeof s!=="object")continue;if(s.markLine&&Array.isArray(s.markLine.data)){var h=[];for(var j=0;j<s.markLine.data.length;j++){var it=s.markLine.data[j];if(it&&!Array.isArray(it)&&Array.isArray(it.coord)&&it.coord.length===2&&Array.isArray(it.coord[0])&&Array.isArray(it.coord[1])){h.push([Object.assign({},it,{coord:it.coord[0]}),{coord:it.coord[1]}]);}else{h.push(it);}}s.markLine.data=h;}if(s.markPoint&&Array.isArray(s.markPoint.data)){var defSym=s.markPoint.symbol||"pin";var defSize=typeof s.markPoint.symbolSize==="number"?s.markPoint.symbolSize:50;s.markPoint.data=s.markPoint.data.map(function(mp){if(!mp||typeof mp!=="object")return mp;var sym=mp.symbol||defSym;var sz=typeof mp.symbolSize==="number"?mp.symbolSize:defSize;var txt=(mp.label&&typeof mp.label.formatter==="string"?mp.label.formatter:"")||(mp.name?String(mp.name):"")||(mp.value!==undefined?String(mp.value):"");if(sym==="pin"&&txt.length>=3&&sz<58){return Object.assign({},mp,{symbol:"circle",symbolSize:10,label:Object.assign({show:true,position:"top",distance:6,fontSize:11,fontWeight:600},mp.label||{})});}return mp;});}}return opt;}ec.init=function(){var inst=origInit.apply(ec,arguments);if(inst&&typeof inst.setOption==="function"){var origSet=inst.setOption.bind(inst);inst.setOption=function(opt){var rest=Array.prototype.slice.call(arguments,1);try{return origSet.apply(inst,[healOption(opt)].concat(rest));}catch(err){if(opt&&typeof opt==="object"&&Array.isArray(opt.series)){var safeOpt=Object.assign({},opt,{series:opt.series.map(function(s){if(!s||typeof s!=="object")return s;var c=Object.assign({},s);delete c.markLine;delete c.markPoint;return c;})});return origSet.apply(inst,[safeOpt].concat(rest));}throw err;}};}return inst;};})();</script>` : ""}
  ${threeScriptTag}
  ${safeScript ? `<script>(function(){try{\n${safeScript}\n}catch(err){window.parent.postMessage({type:"sn-sandbox-error",widgetId:${JSON.stringify(params.widgetId)},message:err&&err.message?err.message:String(err)},"*");}})();</script>` : ""}
  ${katexScriptTag ? `<script>(function(){if(!window.katex||typeof window.katex.renderToString!=="function")return;var root=document.getElementById("sn-widget-root");if(!root)return;var SKIP={SCRIPT:1,STYLE:1,CODE:1,PRE:1,TEXTAREA:1,SVG:1};var re=/\\$\\$([^$]+?)\\$\\$|\\$([^$\\n]{1,120}?)\\$/g;function renderTextNodes(el){var nodes=[];var w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);var n;while((n=w.nextNode())){var p=n.parentElement;if(!p||SKIP[p.tagName]||p.closest(".katex,svg,code,pre"))continue;if(n.nodeValue&&n.nodeValue.indexOf("$")!==-1)nodes.push(n);}for(var i=0;i<nodes.length;i++){var tn=nodes[i],val=tn.nodeValue||"";re.lastIndex=0;if(!re.test(val))continue;re.lastIndex=0;var frag=document.createDocumentFragment(),last=0,m,changed=false;while((m=re.exec(val))!==null){var isBlk=Boolean(m[1]),expr=(m[1]||m[2]||"").trim();if(!expr||/^\\d[\\d.,]*$/.test(expr))continue;try{var html=window.katex.renderToString(expr,{displayMode:isBlk,throwOnError:true,trust:false,strict:"ignore"});if(m.index>last)frag.appendChild(document.createTextNode(val.slice(last,m.index)));var sp=document.createElement("span");sp.innerHTML=html;frag.appendChild(sp);last=m.index+m[0].length;changed=true;}catch(_e){}}if(changed){if(last<val.length)frag.appendChild(document.createTextNode(val.slice(last)));if(tn.parentNode)tn.parentNode.replaceChild(frag,tn);}}}try{renderTextNodes(root);}catch(_e){}})();</script>` : ""}
</body>
</html>`
}

export interface WidgetSandboxFrameProps {
  part: V4WidgetPart
  initialState?: Record<string, unknown>
  onSaveState?: (widgetId: string, partial: Record<string, unknown>) => void
  onAskFollowUp?: (text: string) => void
}

export function WidgetSandboxFrame({
  part,
  initialState = {},
  onSaveState,
  onAskFollowUp,
}: WidgetSandboxFrameProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const [height, setHeight] = useState<number>(() => part.meta.height ?? 300)
  const [runtimeError, setRuntimeError] = useState<string | null>(null)
  const [showSource, setShowSource] = useState(false)
  const [isFullscreen, setIsFullscreen] = useState(false)

  useEffect(() => {
    if (!isFullscreen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation()
        setIsFullscreen(false)
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [isFullscreen])
  const [reloadNonce, setReloadNonce] = useState(0)
  const [themeSnapshot, setThemeSnapshot] = useState<SandboxThemeSnapshot>(() =>
    readSandboxThemeSnapshot(),
  )
  const effectiveLibs = useMemo<V4SandboxLib[]>(() => {
    const out = [...part.meta.libs]
    const hasInlineLatex =
      !out.includes("katex") &&
      /\$[^$\n]{1,100}(?:\\[a-zA-Z]+|[_^])[^$\n]{0,60}\$/.test(part.html)
    if (hasInlineLatex) {
      out.push("katex")
    }
    return out
  }, [part.meta.libs, part.html])

  const [loadedLibs, setLoadedLibs] = useState<LoadedSandboxLibs | null>(() =>
    effectiveLibs.length === 0 ? {} : null,
  )
  const [libLoadError, setLibLoadError] = useState<string | null>(null)
  const previewInitializedRef = useRef(false)
  const initialStateRef = useRef(initialState)
  initialStateRef.current = initialState
  const sandboxAllowed = useSyncExternalStore(
    subscribe,
    allowRemoteSandbox,
    allowRemoteSandbox,
  )
  const hostedFrameUrl = getWidgetSandboxHostUrl(remote, sandboxAllowed)
  const useHostedFrame = hostedFrameUrl !== null && shouldUseHostedSandboxFrame()
  const hostReadyRef = useRef(false)

  const libsKey = effectiveLibs.join(",")

  // Watch parent light/dark & accent theme mutations
  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return
    const sync = () => {
      const next = readSandboxThemeSnapshot()
      setThemeSnapshot(next)
      iframeRef.current?.contentWindow?.postMessage(
        { type: "sn-sandbox-theme", theme: next },
        "*",
      )
    }
    const observer = new MutationObserver(sync)
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "data-accent", "style"],
    })
    const ws = document.querySelector(".sn-workspace")
    if (ws) {
      observer.observe(ws, {
        attributes: true,
        attributeFilter: ["data-theme", "data-accent", "style"],
      })
    }
    return () => observer.disconnect()
  }, [])

  // Load requested local offline libraries lazily only when stage enters ready
  useEffect(() => {
    if (part.stage !== "ready") return
    if (effectiveLibs.length === 0) {
      setLoadedLibs({})
      setLibLoadError(null)
      return
    }
    let cancelled = false
    setLibLoadError(null)
    void loadOfflineSandboxLibs(effectiveLibs)
      .then((libs) => {
        if (!cancelled) setLoadedLibs(libs)
      })
      .catch((err) => {
        if (!cancelled) {
          setLibLoadError(err instanceof Error ? err.message : "本地渲染依赖加载失败")
        }
      })
    return () => {
      cancelled = true
    }
  }, [part.stage, libsKey])

  const postMountToHostedFrame = () => {
    const win = iframeRef.current?.contentWindow
    if (!win || !hostReadyRef.current) return
    if (part.stage === "ready" && loadedLibs === null) return
    win.postMessage(
      {
        type: "sn-sandbox-mount",
        interactive: part.stage === "ready",
        widgetId: part.id,
        baseThemeCss: buildBaseThemeCss(themeSnapshot),
        katexCss: loadedLibs?.katexCss ?? "",
        katexJs: loadedLibs?.katexJs ?? "",
        echartsJs: loadedLibs?.echartsJs ?? "",
        threeJs: loadedLibs?.threeJs ?? "",
        style: escapeCloseTag(part.style, "style"),
        html: sanitizeWidgetHtmlMarkup(
          part.stage === "preview" ? processPartialHtml(part.html) : part.html,
        ),
        script: part.stage === "ready" ? escapeCloseTag(part.script, "script") : "",
        initialState: initialStateRef.current,
        theme: themeSnapshot,
      },
      "*",
    )
  }

  const latestRef = useRef({
    partId: part.id,
    onSaveState,
    onAskFollowUp,
    postMountToHostedFrame,
  })
  latestRef.current = {
    partId: part.id,
    onSaveState,
    onAskFollowUp,
    postMountToHostedFrame,
  }

  // Listen to strictly source-matched sandbox postMessage events (mount once so transitions never drop host-ready)
  useEffect(() => {
    if (typeof window === "undefined") return
    const handler = (ev: MessageEvent) => {
      if (ev.source !== iframeRef.current?.contentWindow) return
      const data = ev.data as Record<string, unknown> | null
      if (!data || typeof data !== "object") return

      if (data.type === "sn-sandbox-host-ready") {
        hostReadyRef.current = true
        latestRef.current.postMountToHostedFrame()
        return
      }
      if (data.widgetId !== latestRef.current.partId) return

      if (data.type === "sn-sandbox-resize" && typeof data.height === "number") {
        const clamped = Math.max(
          MIN_FRAME_HEIGHT,
          Math.min(MAX_FRAME_HEIGHT, Math.round(data.height)),
        )
        setHeight(clamped)
      } else if (data.type === "sn-sandbox-error" && typeof data.message === "string") {
        setRuntimeError(data.message)
      } else if (
        data.type === "sn-sandbox-save-state" &&
        data.partial &&
        typeof data.partial === "object" &&
        !Array.isArray(data.partial)
      ) {
        latestRef.current.onSaveState?.(
          latestRef.current.partId,
          data.partial as Record<string, unknown>,
        )
      } else if (
        data.type === "sn-sandbox-followup" &&
        data.userActivated === true &&
        typeof data.text === "string" &&
        data.text.trim()
      ) {
        latestRef.current.onAskFollowUp?.(data.text.trim())
      }
    }
    window.addEventListener("message", handler)
    return () => window.removeEventListener("message", handler)
  }, [])

  useEffect(() => {
    if (useHostedFrame && hostReadyRef.current) {
      postMountToHostedFrame()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [useHostedFrame, part.stage, part.id, loadedLibs, reloadNonce])

  // Dual-stage preview: patch #sn-widget-root via postMessage instead of resetting srcdoc per token
  useEffect(() => {
    if (part.stage !== "preview" || !previewInitializedRef.current) return
    iframeRef.current?.contentWindow?.postMessage(
      {
        type: "sn-widget-preview-update",
        widgetId: part.id,
        style: part.style,
        html: sanitizeWidgetHtmlMarkup(processPartialHtml(part.html)),
      },
      "*",
    )
  }, [part.stage, part.id, part.style, part.html])

  const initialPreviewDoc = useMemo(() => {
    if (part.stage !== "preview") return ""
    previewInitializedRef.current = true
    return buildPreviewSandboxHtml({
      widgetId: part.id,
      style: part.style,
      html: part.html,
      theme: themeSnapshot,
    })
    // Intentionally freeze initial preview srcdoc while stage stays "preview"
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [part.stage === "preview", part.id])

  const readyDoc = useMemo(() => {
    if (part.stage !== "ready" || loadedLibs === null) return ""
    return buildInteractiveSandboxHtml({
      widgetId: part.id,
      style: part.style,
      html: part.html,
      script: part.script,
      initialState: initialStateRef.current,
      theme: themeSnapshot,
      libs: loadedLibs,
    })
    // Theme changes after mount are synced via postMessage without reloading the iframe
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [part.stage, part.id, part.style, part.html, part.script, loadedLibs, reloadNonce])

  const srcDoc = useHostedFrame ? undefined : part.stage === "preview" ? initialPreviewDoc : readyDoc
  const frameKey = `${part.id}-${part.stage === "ready" ? `ready-${reloadNonce}` : "preview"}`
  useEffect(() => {
    hostReadyRef.current = false
  }, [frameKey])

  if (!sandboxAllowed) return <p role="note">远程工作区未开放交互代码运行。</p>
  return (
    <section
      className={`sn-v4-block sn-v4-widget${isFullscreen ? " is-fullscreen" : ""}`}
      data-v4-component="WidgetSandboxFrame"
      data-widget-stage={part.stage}
      data-sandbox-isolated="true"
      data-widget-libs={libsKey}
      aria-label={part.meta.title ? `交互演示：${part.meta.title}` : "交互演示"}
    >
      <div className="sn-v4-block-head sn-v4-widget-head">
        <div className="sn-v4-block-title-row">
          <h4 className="sn-v4-block-title">
            <SafePlainMathContent as="span" content={part.meta.title || "动态交互演示"} />
          </h4>
          {part.streaming && (
            <span className="sn-v4-streaming-tag">
              {part.stage === "buffering"
                ? part.raw.length > 0
                  ? `生成演示中（${(part.raw.length / 1024).toFixed(1)} KB）`
                  : "准备画布…"
                : part.raw.length > 0
                  ? `流式预览中（${(part.raw.length / 1024).toFixed(1)} KB）`
                  : "流式预览中"}
            </span>
          )}
        </div>
        <div className="sn-v4-block-actions sn-v4-ghost-actions">
          {part.stage === "ready" && (
            <button
              type="button"
              className="sn-v4-ghost-btn"
              aria-label="重置画布"
              title="重置画布"
              onClick={() => {
                setRuntimeError(null)
                setReloadNonce((n) => n + 1)
              }}
            >
              <RotateCcw size={13} aria-hidden="true" />
              <span>重置</span>
            </button>
          )}
          {part.stage === "ready" && (
            <button
              type="button"
              className="sn-v4-ghost-btn"
              aria-label={isFullscreen ? "退出全屏" : "放大全屏"}
              title={isFullscreen ? "退出全屏（Esc）" : "放大全屏查看交互演示"}
              onClick={() => setIsFullscreen((v) => !v)}
            >
              {isFullscreen ? (
                <Minimize2 size={13} aria-hidden="true" />
              ) : (
                <Maximize2 size={13} aria-hidden="true" />
              )}
              <span>{isFullscreen ? "还原" : "放大"}</span>
            </button>
          )}
          <button
            type="button"
            className="sn-v4-ghost-btn"
            aria-label={showSource ? "隐藏源码" : "查看源码"}
            title={showSource ? "隐藏源码" : "查看源码"}
            onClick={() => setShowSource((v) => !v)}
          >
            <Code2 size={13} aria-hidden="true" />
            <span>{showSource ? "隐藏" : "源码"}</span>
          </button>
        </div>
      </div>

      {part.stage === "buffering" || (part.stage === "ready" && loadedLibs === null && !libLoadError) ? (
        <div className="sn-v4-widget-buffering" role="status">
          <span className="sn-v4-loading-dot" aria-hidden="true" />
          <span>
            {part.stage === "buffering"
              ? part.raw.length > 0
                ? `正在流式绘制交互演示… 已生成 ${(part.raw.length / 1024).toFixed(1)} KB`
                : "正在流式构建交互演示…"
              : "正在注入离线可视化依赖…"}
          </span>
        </div>
      ) : libLoadError ? (
        <div className="sn-v4-degraded" role="note">
          <p className="sn-v4-degraded-title">离线渲染依赖加载失败</p>
          <p className="sn-v4-degraded-msg">{libLoadError}</p>
        </div>
      ) : (
        <div className="sn-v4-widget-stage">
          <iframe
            ref={iframeRef}
            key={frameKey}
            title={part.meta.title || "动态交互演示沙箱"}
            className="sn-v4-sandbox-iframe"
            sandbox={SANDBOX_PERMISSIONS}
            referrerPolicy="no-referrer"
            src={useHostedFrame ? hostedFrameUrl ?? undefined : undefined}
            srcDoc={srcDoc}
            style={{ height: `${height}px` }}
            onLoad={
              useHostedFrame
                ? () => {
                    hostReadyRef.current = true
                    latestRef.current.postMountToHostedFrame()
                  }
                : undefined
            }
          />
          {runtimeError && (
            <div className="sn-v4-degraded" role="alert">
              <p className="sn-v4-degraded-title">沙箱脚本运行异常（已隔离降级）</p>
              <p className="sn-v4-degraded-msg">{runtimeError}</p>
            </div>
          )}
        </div>
      )}

      {showSource && (
        <pre className="sn-v4-source-pre">{part.raw}</pre>
      )}
      {part.meta.caption && (
        <p className="sn-v4-caption">
          <SafePlainMathContent as="span" content={part.meta.caption} />
        </p>
      )}
    </section>
  )
}
