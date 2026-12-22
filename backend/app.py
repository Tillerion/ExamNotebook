"""ExamNotebook local workspace application."""

import hashlib
import hmac
import json
import mimetypes
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

if "EXAM_CLOUD_PROFILE" in os.environ and os.environ.get("EXAMNOTEBOOK_CLOUD") != "1":
    raise RuntimeError("EXAM_CLOUD_PROFILE requires EXAMNOTEBOOK_CLOUD=1")

if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
    from .cloud.worker import Guard, configure
    _cloud_volume_lock = configure()

from . import subscription, siwc
from .update_check import router as update_router
from .workspace.common import WorkspaceError, register_workspace_errors
from .workspace.concept_graph import router as concept_graph_router
from .workspace.content_security import document_policy_bootstrap
from .workspace.conversations import router as conversations_router
from .workspace.db import WorkspaceManager
from .workspace.forge.router import router as forge_router
from .workspace.knowledge.answer import validate_answer
from .workspace.knowledge.index_queue import attach_index_service
from .workspace.knowledge.index_routes import router as index_router
from .workspace.knowledge.index_store import load_current_chunks
from .workspace.knowledge.memory import router as memory_router
from .workspace.knowledge.parsers.routes import router as parsers_router
from .workspace.knowledge.provider import (
    generate_answer,
    is_responses_available,
    is_visual_review_available,
)
from .workspace.knowledge.retrieval import DEFAULT_MIN_SCORE, retrieve
from .workspace.knowledge.turn_routes import router as turn_router
from .workspace.knowledge.turns import TurnService
from .workspace.learning_profile import router as learning_profile_router
from .workspace.notebooks import router as notebooks_router
from .workspace.notes import router as notes_router
from .workspace.obsidian.router import router as obsidian_router
from .workspace.office_preview import router as office_preview_router
from .workspace.preferences import router as preferences_router
from .workspace.providers.routes import router as providers_router
from .workspace.settings import router as storage_router
from .workspace.sheets import router as sheets_router
from .workspace.skills import router as skills_router
from .workspace.sources import router as sources_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.workspace = None
    app.state.workspace_error = None
    try:
        app.state.workspace = WorkspaceManager(serving=True)
    except WorkspaceError as error:
        if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" or error.code in ("workspace_busy", "lock_failed"):
            raise
        app.state.workspace_error = (error.status, error.code, error.message)

    app.state.reader_id = None
    if os.getenv("EXAM_CLOUD_PROFILE") == "personal":
        from .cloud.config import key, link

        user = os.environ["EXAM_ACCOUNT"]
        with app.state.workspace.lease() as store:
            path = store.db_path
            stat = path.stat()
            identity = f"reader-v1:{user}:{path}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime_ns', '')}"
            app.state.hot_secret = hmac.digest(
                key(link(user) / "service.key"), b"online-cache-v1:" + identity.encode(), "sha256"
            )
            app.state.reader_id = hmac.digest(
                key(link(user) / "service.key"), identity.encode(), "sha256"
            ).hex()

    service = TurnService(
        app.state.workspace,
        load_current_chunks=load_current_chunks,
        retrieve=retrieve,
        generate_answer=generate_answer,
        validate_answer=validate_answer,
        provider_name="offline",
        responses_available_fn=is_responses_available,
        visual_review_available_fn=is_visual_review_available,
        min_score=DEFAULT_MIN_SCORE,
    )
    app.state.turn_service = service
    index_service = attach_index_service(app, app.state.workspace)
    try:
        await index_service.start()
        yield
    finally:
        siwc.login.cancel()
        try:
            if jobs := getattr(app.state, "forge_jobs", None):
                await jobs.aclose()
                app.state.forge_jobs = None
            await index_service.aclose()
        finally:
            try:
                await service.aclose()
            finally:
                if app.state.workspace:
                    app.state.workspace.close()


app = FastAPI(title="ExamNotebook", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
register_workspace_errors(app)
app.include_router(update_router)
app.include_router(notebooks_router, prefix="/api/v1")
app.include_router(notes_router, prefix="/api/v1")
app.include_router(conversations_router, prefix="/api/v1")
app.include_router(turn_router, prefix="/api/v1")
app.include_router(storage_router, prefix="/api/v1")
app.include_router(sources_router, prefix="/api/v1")
app.include_router(index_router, prefix="/api/v1")
app.include_router(office_preview_router, prefix="/api/v1")
app.include_router(sheets_router, prefix="/api/v1")
app.include_router(preferences_router, prefix="/api/v1")
app.include_router(memory_router, prefix="/api/v1")
app.include_router(providers_router, prefix="/api/v1")
app.include_router(parsers_router, prefix="/api/v1")
app.include_router(forge_router, prefix="/api/v1")
app.include_router(skills_router, prefix="/api/v1")
app.include_router(learning_profile_router, prefix="/api/v1")
app.include_router(concept_graph_router, prefix="/api/v1")
app.include_router(obsidian_router, prefix="/api/v1")


_SANDBOX_DOCUMENT_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'"
)
_SANDBOX_HOST_CSP = _SANDBOX_DOCUMENT_CSP + "; frame-ancestors 'self'"

_FORGE_HTML_SANDBOX_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)

_FORGE_HTML_PREVIEW_PATH_RE = re.compile(
    r"^/api/v1/notebooks/[^/]+/forge/html-artifacts/[^/]+/preview$"
)

_SANDBOX_HOST_HTML = """<!doctype html>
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
</html>""".replace("__DOCUMENT_CSP__", _SANDBOX_DOCUMENT_CSP).replace(
    "__DOCUMENT_CSP_BOOTSTRAP__", document_policy_bootstrap(_SANDBOX_DOCUMENT_CSP)
)


def _client_origins():
    import re
    origins = os.getenv("EXAM_CLIENT_GATEWAYS", "").split(",")
    return " ".join(url for url in origins if re.fullmatch(
        r"(?:https://[a-zA-Z0-9.-]+|http://127[.]0[.]0[.]1)(?::[0-9]{1,5})?", url
    ))


_READER_JSON = re.compile(
    r"/api/v1/notebooks/[\w-]+/(?:notes|conversations/[\w-]+/messages|"
    r"forge/(?:mindmaps|reports|quizzes|flashcards|mistakes|bookmarks))"
)


@app.middleware("http")
async def local_content(request: Request, call_next):
    path = request.url.path
    reader = request.headers.get("x-exam-reader")
    if reader is not None and (not reader or reader != getattr(app.state, "reader_id", None)):
        return Response(status_code=403, headers={"Cache-Control": "no-store"})
    if path.startswith("/api/v1/") and (
        request.method == "POST" or path.endswith(("/knowledge/models", "/forge/models"))
    ):
        with subscription.bind_request_login(
            desktop_reader=getattr(request.app.state, "desktop_subscription_reader", False),
        ):
            response = await call_next(request)
    else:
        response = await call_next(request)
    # A fresh successful same-resource read is required to unlock the local
    # copy. Never release an account-wide key or issue one for a failed read.
    hot = request.headers.get("x-exam-hot") if reader else None
    browse = hot and request.method == "POST" and re.fullmatch(
        r"/api/v1/notebooks/[\w-]+/forge/mistakes/browse", path
    )
    json_read = request.method == "GET" and _READER_JSON.fullmatch(path)
    if hot and request.method == "GET" and re.fullmatch(r"/api/v1/notebooks/[\w-]+/notes/[\w-]+", path):
        json_read = True
    canvas = (request.method == "GET" and re.fullmatch(
        r"/api/v1/notebooks/[\w-]+/sources/[\w-]+/(file|preview)", path
    ) and response.headers.get("content-type") == "application/vnd.examnotebook.canvas-stream"
        and response.status_code in (200, 206) and "etag" in response.headers)
    if (hot in ("read", "unlock") and (canvas or ((json_read or browse) and response.status_code == 200
            and response.headers.get("content-type") == "application/json"))):
        binding = request.url.path + "?" + request.url.query + ":" + request.headers.get("range", "")
        material = hmac.digest(app.state.hot_secret, binding.encode(), "sha256").hex()
        if hot == "unlock":
            return Response(status_code=204, headers={"Cache-Control": "no-store", "X-Exam-Unseal": material})
        response.headers["X-Exam-Unseal"] = material
        response.headers["Cache-Control"] = "no-store"
    # Only after Guard, course checks and successful endpoint serialization.
    # Never consume streaming responses or expose validators on errors.
    if (reader and (json_read or browse)
            and response.status_code == 200 and "content-length" in response.headers
            and response.headers.get("content-type") == "application/json"):
        body = b"".join([part async for part in response.body_iterator])
        # FSRS previews include random scheduling jitter. Offline reading has
        # no due queue or ratings and must not invalidate unchanged card text.
        if path.endswith("/forge/flashcards") and request.query_params.get("snapshot") == "1":
            from fastapi.responses import JSONResponse
            body = JSONResponse({"cards": json.loads(body)["cards"]}).body
        version = body
        if hot and path.endswith("/forge/flashcards"):
            # Only the display estimates are randomized. Keep the real due
            # queue, scheduling state, counts and content in the validator.
            deck = json.loads(body)
            for card in deck.get("due_queue", []):
                card.pop("next_intervals", None)
            version = json.dumps(deck, separators=(",", ":")).encode()
        tag = '"' + hashlib.sha256(reader.encode() + request.url.path.encode() + version).hexdigest() + '"'
        headers = dict(response.headers)
        headers.pop("content-length", None)
        headers["etag"] = tag
        unchanged = request.headers.get("if-none-match") == tag
        if unchanged:
            headers.pop("x-exam-unseal", None)
        response = Response(b"" if unchanged else body, status_code=(204 if browse else 304) if unchanged else 200, headers=headers)
    if request.url.path == "/api/v1/sandbox/frame":
        response.headers["Content-Security-Policy"] = _SANDBOX_HOST_CSP
    elif _FORGE_HTML_PREVIEW_PATH_RE.match(request.url.path):
        response.headers["Content-Security-Policy"] = _FORGE_HTML_SANDBOX_CSP
    else:
        connect = " ".join(filter(None, ("'self'", _client_origins())))
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' blob: data:; "
            f"connect-src {connect} https://api.github.com/repos/Tillerion/ExamNotebook/releases; frame-src 'self'; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/") and request.url.path != "/api/v1/sandbox/frame":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/v1/sandbox/frame", include_in_schema=False)
def sandbox_frame_host():
    return HTMLResponse(_SANDBOX_HOST_HTML)


@app.get("/api/v1/health")
def health():
    return {
        "status": "ready",
        **({"workspace_id": app.state.reader_id} if getattr(app.state, "reader_id", None) else {}),
        **({"profile": os.environ.get("EXAM_CLOUD_PROFILE", "strict")} if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" else {}),
        "subscription_ready": subscription.has_valid_grant(subscription.grant()),
    }


if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
    # Outermost middleware, including requests to static mounts.
    app.add_middleware(Guard)

assets = Path(os.environ.get("EXAMNOTEBOOK_TEST_DIST") or Path(__file__).resolve().parents[1] / "frontend/dist")
if assets.is_dir():
    # Windows MIME associations can classify the bundled PDF.js worker as plain text.
    mimetypes.add_type("text/javascript", ".mjs")

    @app.get("/playground/genui", include_in_schema=False)
    def serve_genui_playground():
        return FileResponse(assets / "index.html")

    app.mount("/", StaticFiles(directory=assets, html=True), name="frontend")
