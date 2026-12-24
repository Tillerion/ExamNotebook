"""Shared static sandbox host documents and CSP policies for widgets and Forge HTML."""

from __future__ import annotations

from .content_security import document_policy_bootstrap

SANDBOX_DOCUMENT_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'"
)
SANDBOX_HOST_CSP = (
    "sandbox allow-scripts; " + SANDBOX_DOCUMENT_CSP + "; frame-ancestors 'self'"
)

FORGE_HTML_DOCUMENT_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'"
)
FORGE_HTML_SANDBOX_CSP = (
    "sandbox allow-scripts; " + FORGE_HTML_DOCUMENT_CSP + "; frame-ancestors 'self'"
)
FORGE_HTML_HOST_CSP = FORGE_HTML_SANDBOX_CSP

SANDBOX_HOST_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <meta http-equiv="Content-Security-Policy" content="__DOCUMENT_CSP__" />
  __DOCUMENT_CSP_BOOTSTRAP__
  <style id="sn-lib-katex-css"></style>
  <style id="sn-base-theme"></style>
  <style id="sn-widget-style"></style>
</head>
<body>
  <div id="sn-widget-root"></div>
  <script>
    (function () {
      var widgetId = "";
      var currentTheme = { theme: "light", accent: "#145c52", accentFill: "#145c52" };
      var initialState = {};
      var themeCallbacks = [];
      var mountedInteractive = false;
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
        var rs = document.documentElement.style;
        if (next.bg) rs.setProperty("--sn-bg", next.bg);
        if (next.surface) rs.setProperty("--sn-surface", next.surface);
        if (next.text) rs.setProperty("--sn-text", next.text);
        if (next.muted) rs.setProperty("--sn-muted", next.muted);
        if (next.border) rs.setProperty("--sn-border", next.border);
        if (next.accent) rs.setProperty("--sn-accent", next.accent);
        if (next.labelSize) rs.setProperty("--sn-widget-size", next.labelSize + "px");
        if (next.accentFill) rs.setProperty("--sn-accent-fill", next.accentFill);
        for (var i = 0; i < themeCallbacks.length; i++) {
          try { themeCallbacks[i](currentTheme); } catch (_e) {}
        }
      }

      window.StudySandbox = {
        getInitialState: function () { return Object.assign({}, initialState); },
        saveState: function (partial) {
          if (!partial || typeof partial !== "object") return;
          initialState = Object.assign({}, initialState, partial);
          if (widgetId) {
            window.parent.postMessage({ type: "sn-sandbox-save-state", widgetId: widgetId, partial: partial }, "*");
          }
        },
        askFollowUp: function (text) {
          if (typeof text !== "string" || !widgetId) return;
          var cleaned = text.trim();
          if (!cleaned) return;
          var active = (Date.now() - userActivatedAt < 2500) || (typeof navigator !== "undefined" && navigator.userActivation && navigator.userActivation.isActive);
          window.parent.postMessage({
            type: "sn-sandbox-followup",
            widgetId: widgetId,
            text: cleaned.slice(0, 1000),
            userActivated: Boolean(active)
          }, "*");
        },
        getTheme: function () { return Object.assign({}, currentTheme); },
        onThemeChange: function (cb) { if (typeof cb === "function") themeCallbacks.push(cb); }
      };

      function reportHeight() {
        if (!widgetId) return;
        var root = document.getElementById("sn-widget-root");
        if (!root) return;
        var rectH = root.getBoundingClientRect ? root.getBoundingClientRect().height : 0;
        var contentH = Math.max(root.scrollHeight || 0, rectH || 0);
        if (contentH <= 0) return;
        var h = Math.max(80, Math.min(3200, Math.ceil(contentH + 4)));
        window.parent.postMessage({ type: "sn-sandbox-resize", widgetId: widgetId, height: h }, "*");
      }
      if (typeof ResizeObserver !== "undefined") {
        var ro = new ResizeObserver(reportHeight);
        var r = document.getElementById("sn-widget-root");
        if (r) ro.observe(r);
      }

      window.addEventListener("error", function (ev) {
        if (!widgetId) return;
        window.parent.postMessage({
          type: "sn-sandbox-error",
          widgetId: widgetId,
          message: ev && ev.message ? String(ev.message) : "交互脚本运行异常"
        }, "*");
      });
      window.addEventListener("unhandledrejection", function (ev) {
        if (!widgetId) return;
        var reason = ev && ev.reason;
        window.parent.postMessage({
          type: "sn-sandbox-error",
          widgetId: widgetId,
          message: reason && reason.message ? reason.message : String(reason || "异步交互异常")
        }, "*");
      });

      function morphChildren(targetParent, sourceParent) {
        var targetNodes = Array.prototype.slice.call(targetParent.childNodes);
        var sourceNodes = Array.prototype.slice.call(sourceParent.childNodes);
        var maxLen = Math.max(targetNodes.length, sourceNodes.length);
        for (var i = 0; i < maxLen; i++) {
          var existing = targetNodes[i];
          var incoming = sourceNodes[i];
          if (!incoming) { if (existing) targetParent.removeChild(existing); continue; }
          if (!existing) { targetParent.appendChild(incoming.cloneNode(true)); continue; }
          if (existing.nodeType !== incoming.nodeType || existing.nodeName !== incoming.nodeName) {
            targetParent.replaceChild(incoming.cloneNode(true), existing); continue;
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
              if (existing.getAttribute(attr.name) !== attr.value) existing.setAttribute(attr.name, attr.value);
            }
            morphChildren(existing, incoming);
          }
        }
      }

      function patchECharts(ec) {
        if (!ec || ec.__snPatched || typeof ec.init !== "function") return;
        ec.__snPatched = true;
        var origInit = ec.init.bind(ec);
        function healOption(opt) {
          if (!opt || typeof opt !== "object") return opt;
          if (opt.grid && !Array.isArray(opt.grid) && opt.grid.containLabel === undefined) {
            opt.grid.containLabel = true;
          }
          if (!Array.isArray(opt.series)) return opt;
          for (var i = 0; i < opt.series.length; i++) {
            var s = opt.series[i];
            if (!s || typeof s !== "object") continue;
            if (s.markLine && Array.isArray(s.markLine.data)) {
              var healed = [];
              for (var j = 0; j < s.markLine.data.length; j++) {
                var item = s.markLine.data[j];
                if (item && !Array.isArray(item) && Array.isArray(item.coord) && item.coord.length === 2 && Array.isArray(item.coord[0]) && Array.isArray(item.coord[1])) {
                  healed.push([Object.assign({}, item, { coord: item.coord[0] }), { coord: item.coord[1] }]);
                } else {
                  healed.push(item);
                }
              }
              s.markLine.data = healed;
            }
            if (s.markPoint && Array.isArray(s.markPoint.data)) {
              var defSym = s.markPoint.symbol || "pin";
              var defSize = typeof s.markPoint.symbolSize === "number" ? s.markPoint.symbolSize : 50;
              s.markPoint.data = s.markPoint.data.map(function (mp) {
                if (!mp || typeof mp !== "object") return mp;
                var sym = mp.symbol || defSym;
                var sz = typeof mp.symbolSize === "number" ? mp.symbolSize : defSize;
                var txt = (mp.label && typeof mp.label.formatter === "string" ? mp.label.formatter : "") ||
                  (mp.name ? String(mp.name) : "") ||
                  (mp.value !== undefined ? String(mp.value) : "");
                if (sym === "pin" && txt.length >= 3 && sz < 58) {
                  return Object.assign({}, mp, {
                    symbol: "circle",
                    symbolSize: 10,
                    label: Object.assign({ show: true, position: "top", distance: 6, fontSize: 11, fontWeight: 600 }, mp.label || {})
                  });
                }
                return mp;
              });
            }
          }
          return opt;
        }
        ec.init = function () {
          var inst = origInit.apply(ec, arguments);
          if (inst && typeof inst.setOption === "function") {
            var origSet = inst.setOption.bind(inst);
            var host = inst.getDom();
            var resize = new ResizeObserver(function () {
              if (inst.isDisposed() || !host.isConnected) { resize.disconnect(); return; }
              if (host.clientWidth && host.clientHeight) inst.resize();
            });
            resize.observe(host);
            var themed = function () {
              return {
                textStyle: { color: currentTheme.text, fontFamily: "Microsoft YaHei, system-ui, sans-serif", fontSize: currentTheme.labelSize || 14 },
                color: [currentTheme.accent, "#d97706", "#6479d8", "#bb5992", "#289da4"]
              };
            };
            var autoPalette = true;
            var parts = {};
            function themedParts() {
              var result = {};
              Object.keys(parts).forEach(function (key) {
                var field = key === "legend" ? "textStyle" : "axisLabel";
                result[key] = parts[key].map(function (style) {
                  var part = {};
                  part[field] = Object.assign(field === "axisLabel" ? { hideOverlap: true } : {}, {
                    color: currentTheme.text,
                    fontSize: currentTheme.labelSize || 14
                  }, style);
                  return part;
                });
              });
              return result;
            }
            function refresh() {
              if (inst.isDisposed() || !host.isConnected) return;
              var updates = themed();
              if (!autoPalette) delete updates.color;
              origSet(Object.assign(updates, themedParts()));
              inst.resize();
            }
            themeCallbacks.push(refresh);
            var dispose = inst.dispose.bind(inst);
            inst.dispose = function () {
              resize.disconnect();
              themeCallbacks = themeCallbacks.filter(function (cb) { return cb !== refresh; });
              return dispose();
            };
            inst.setOption = function (opt) {
              if (opt && typeof opt === "object") {
                if (opt.color) autoPalette = false;
                var defaults = themed();
                if (!autoPalette) delete defaults.color;
                if (arguments[1] === true || arguments[1]?.notMerge) parts = {};
                opt = Object.assign(defaults, opt);
                if (!parts.xAxis && !parts.yAxis && (opt.xAxis || opt.yAxis) && !opt.grid && !opt.legend && !opt.title) {
                  opt.grid = { left: 12, right: 16, top: 22, bottom: 14, containLabel: true };
                }
                ["xAxis", "yAxis", "legend"].forEach(function (key) {
                  if (!opt[key]) return;
                  var list = Array.isArray(opt[key]) ? opt[key] : [opt[key]];
                  var field = key === "legend" ? "textStyle" : "axisLabel";
                  parts[key] = list.map(function (part, i) {
                    return Object.assign({}, parts[key]?.[i], part?.[field]);
                  });
                  var styled = themedParts()[key];
                  opt[key] = list.map(function (part, i) { return Object.assign({}, part, styled[i]); });
                });
                if (opt.tooltip && !Array.isArray(opt.tooltip)) opt.tooltip = Object.assign({ confine: true }, opt.tooltip);
              }
              var rest = Array.prototype.slice.call(arguments, 1);
              try {
                return origSet.apply(inst, [healOption(opt)].concat(rest));
              } catch (err) {
                if (opt && typeof opt === "object" && Array.isArray(opt.series)) {
                  var safeOpt = Object.assign({}, opt, {
                    series: opt.series.map(function (s) {
                      if (!s || typeof s !== "object") return s;
                      var c = Object.assign({}, s);
                      delete c.markLine;
                      delete c.markPoint;
                      return c;
                    })
                  });
                  return origSet.apply(inst, [safeOpt].concat(rest));
                }
                throw err;
              }
            };
          }
          return inst;
        };
      }

      function autoRenderWidgetMath(rootEl) {
        if (!rootEl || !window.katex || typeof window.katex.renderToString !== "function") return;
        var SKIP = { SCRIPT: 1, STYLE: 1, CODE: 1, PRE: 1, TEXTAREA: 1, SVG: 1 };
        var re = /\\$\\$([^$]+?)\\$\\$|\\$([^$\\n]{1,120}?)\\$/g;
        var nodes = [];
        var walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
        var n;
        while ((n = walker.nextNode())) {
          var p = n.parentElement;
          if (!p || SKIP[p.tagName] || p.closest(".katex,svg,code,pre")) continue;
          if (n.nodeValue && n.nodeValue.indexOf("$") !== -1) nodes.push(n);
        }
        for (var i = 0; i < nodes.length; i++) {
          var tn = nodes[i];
          var val = tn.nodeValue || "";
          re.lastIndex = 0;
          if (!re.test(val)) continue;
          re.lastIndex = 0;
          var frag = document.createDocumentFragment();
          var last = 0;
          var m;
          var changed = false;
          while ((m = re.exec(val)) !== null) {
            var isBlk = Boolean(m[1]);
            var expr = (m[1] || m[2] || "").trim();
            if (!expr || /^\\d[\\d.,]*$/.test(expr)) continue;
            try {
              var html = window.katex.renderToString(expr, { displayMode: isBlk, throwOnError: true, trust: false, strict: "ignore" });
              if (m.index > last) frag.appendChild(document.createTextNode(val.slice(last, m.index)));
              var sp = document.createElement("span");
              sp.innerHTML = html;
              frag.appendChild(sp);
              last = m.index + m[0].length;
              changed = true;
            } catch (_e) {}
          }
          if (changed) {
            if (last < val.length) frag.appendChild(document.createTextNode(val.slice(last)));
            if (tn.parentNode) tn.parentNode.replaceChild(frag, tn);
          }
        }
      }

      function execInlineScript(code) {
        if (!code) return;
        var s = document.createElement("script");
        s.textContent = code;
        document.body.appendChild(s);
      }

      window.addEventListener("message", function (ev) {
        if (ev.source !== window.parent) return;
        var data = ev && ev.data;
        if (!data || typeof data !== "object") return;
        if (data.type === "sn-sandbox-theme" && data.theme) {
          applyTheme(data.theme);
          return;
        }
        if (data.type === "sn-widget-preview-update") {
          widgetId = data.widgetId || widgetId;
          var styleEl = document.getElementById("sn-widget-style");
          var rootEl = document.getElementById("sn-widget-root");
          if (styleEl && typeof data.style === "string") styleEl.textContent = data.style;
          if (rootEl && typeof data.html === "string") {
            var tpl = document.createElement("template");
            tpl.innerHTML = data.html;
            morphChildren(rootEl, tpl.content);
          }
          reportHeight();
          return;
        }
        if (data.type === "sn-sandbox-mount" && !mountedInteractive) {
          mountedInteractive = Boolean(data.interactive);
          widgetId = String(data.widgetId || "");
          initialState = (data.initialState && typeof data.initialState === "object") ? data.initialState : {};
          if (data.theme) applyTheme(data.theme);
          var baseEl = document.getElementById("sn-base-theme");
          var wStyleEl = document.getElementById("sn-widget-style");
          var katexCssEl = document.getElementById("sn-lib-katex-css");
          var rootEl2 = document.getElementById("sn-widget-root");
          if (katexCssEl) katexCssEl.textContent = String(data.katexCss || "");
          if (baseEl) baseEl.textContent = String(data.baseThemeCss || "");
          if (wStyleEl) wStyleEl.textContent = String(data.style || "");
          if (rootEl2) rootEl2.innerHTML = String(data.html || "");
          if (mountedInteractive) {
            if (data.katexJs && !window.katex) execInlineScript(String(data.katexJs));
            if (data.echartsJs && !window.echarts) execInlineScript(String(data.echartsJs));
            if (window.echarts) patchECharts(window.echarts);
            if (data.threeJs && !window.THREE) execInlineScript(String(data.threeJs));
            if (data.script) {
              execInlineScript("(function(){try{\\n" + String(data.script) + "\\n}catch(err){window.parent.postMessage({type:'sn-sandbox-error',widgetId:" + JSON.stringify(widgetId) + ",message:err&&err.message?err.message:String(err)},'*');}})();");
            }
            if (window.katex && rootEl2) {
              try { autoRenderWidgetMath(rootEl2); } catch (_e) {}
            }
          }
          setTimeout(reportHeight, 30);
          setTimeout(reportHeight, 180);
          setTimeout(reportHeight, 480);
        }
      });

      window.parent.postMessage({ type: "sn-sandbox-host-ready" }, "*");
    })();
  </script>
</body>
</html>""".replace("__DOCUMENT_CSP__", SANDBOX_DOCUMENT_CSP).replace(
    "__DOCUMENT_CSP_BOOTSTRAP__", document_policy_bootstrap(SANDBOX_DOCUMENT_CSP)
)

FORGE_HTML_HOST_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <meta http-equiv="Content-Security-Policy" content="__FORGE_DOCUMENT_CSP__" />
  __FORGE_DOCUMENT_CSP_BOOTSTRAP__
  <style>
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      overflow: hidden;
      background: transparent;
    }
    #sn-html-stage {
      position: fixed;
      inset: 0;
      width: 100%;
      height: 100%;
      border: 0;
      display: block;
    }
  </style>
</head>
<body>
  <script>
    (function () {
      function makeToken() {
        try {
          if (window.crypto && typeof window.crypto.getRandomValues === "function") {
            var bytes = new Uint8Array(16);
            window.crypto.getRandomValues(bytes);
            var hex = "";
            for (var i = 0; i < bytes.length; i++) {
              hex += (bytes[i] < 16 ? "0" : "") + bytes[i].toString(16);
            }
            return hex;
          }
        } catch (_e) {}
        return String(Math.random()).slice(2) + String(Date.now());
      }

      var frameToken = makeToken();
      var mounted = false;
      var childFrame = null;
      var pendingTheme = null;

      function forwardTheme(theme) {
        pendingTheme = theme === "dark" ? "dark" : "light";
        if (childFrame && childFrame.contentWindow) {
          try {
            childFrame.contentWindow.postMessage({ type: "forge-theme", theme: pendingTheme }, "*");
          } catch (_e) {}
        }
      }

      window.addEventListener("message", function (ev) {
        var data = ev && ev.data;
        if (!data || typeof data !== "object") return;
        if (ev.source === window.parent) {
          if (data.token !== frameToken) return;
          if (data.type === "forge-html-mount" && !mounted && typeof data.html === "string") {
            mounted = true;
            if (data.theme === "dark" || data.theme === "light") {
              pendingTheme = data.theme;
            }
            var frame = document.createElement("iframe");
            frame.id = "sn-html-stage";
            frame.setAttribute("sandbox", "allow-scripts");
            frame.setAttribute("referrerpolicy", "no-referrer");
            frame.setAttribute(
              "title",
              typeof data.title === "string" && data.title ? data.title : "交互式学习网页预览"
            );
            frame.addEventListener("load", function () {
              if (pendingTheme) forwardTheme(pendingTheme);
            });
            frame.srcdoc = data.html;
            document.body.replaceChildren(frame);
            childFrame = frame;
            return;
          }
          if (data.type === "forge-theme" && (data.theme === "dark" || data.theme === "light")) {
            forwardTheme(data.theme);
            return;
          }
          return;
        }
        if (childFrame && ev.source === childFrame.contentWindow) {
          if (data.type === "forge-html-error" && data.message) {
            window.parent.postMessage(
              {
                type: "forge-html-error",
                token: frameToken,
                message: String(data.message).slice(0, 260)
              },
              "*"
            );
          }
        }
      });

      window.parent.postMessage({ type: "forge-html-host-ready", token: frameToken }, "*");
    })();
  </script>
</body>
</html>""".replace("__FORGE_DOCUMENT_CSP__", FORGE_HTML_DOCUMENT_CSP).replace(
    "__FORGE_DOCUMENT_CSP_BOOTSTRAP__", document_policy_bootstrap(FORGE_HTML_DOCUMENT_CSP)
)
