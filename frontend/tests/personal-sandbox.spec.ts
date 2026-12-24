import { expect, test, type FrameLocator, type Page } from "@playwright/test"
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process"
import { existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const REPO_ROOT = fileURLToPath(new URL("../..", import.meta.url))
const SCREENSHOT_DIR = process.env.PR1_SCREENSHOT_DIR || ""

interface CloudHarnessInfo {
  personalUrl: string
  strictUrl: string
  personalPassword: string
  strictPassword: string
  notebookId: string
  bookTitle: string
  htmlTitle: string
  chatTitle: string
}

function resolvePython(): string {
  const candidates = [
    process.env.EXAMNOTEBOOK_TEST_PYTHON,
    resolve(REPO_ROOT, ".venv/Scripts/python.exe"),
    resolve(REPO_ROOT, ".venv/bin/python"),
  ].filter((x): x is string => Boolean(x))
  for (const p of candidates) {
    if (existsSync(p)) return p
  }
  return "python"
}

const HARNESS_PYTHON = String.raw`
import json, os, sqlite3, sys, tempfile, time, uuid
from pathlib import Path

from backend.tests.test_cloud import NB, Cluster, ok
from backend.tests.test_personal import Personal

root = Path(sys.argv[1])
now = "2026-12-24T11:00:00Z"

COUNTER_WIDGET = """<!-- meta {"title":"供求均衡交互微件","height":220,"libs":[]} -->
<style>
  .demo-card { display:flex; flex-direction:column; gap:10px; padding:12px; border:1px solid var(--sn-border); border-radius:12px; background:var(--sn-surface); }
  .demo-row { display:flex; align-items:center; gap:10px; }
  .demo-val { font-size:22px; font-weight:700; color:var(--sn-accent); }
</style>
<div class="demo-card">
  <div><strong>交互计数器（Personal 沙箱宿主）</strong></div>
  <div class="demo-row">
    <button id="w-inc" type="button">增加均衡量 +1</button>
    <span id="w-val" class="demo-val">0</span>
  </div>
</div>
<script>
  var count = 0;
  var out = document.getElementById("w-val");
  document.getElementById("w-inc").addEventListener("click", function () {
    count += 1;
    out.textContent = String(count);
  });
</script>"""

ESCAPE_PROBE_WIDGET = """<!-- meta {"title":"沙箱对抗安全探针","height":230,"libs":[]} -->
<style>
  .probe-box { padding:12px; border:1px solid var(--sn-border); border-radius:10px; background:var(--sn-surface); font-size:13px; }
  .probe-ok { color:var(--sn-accent); font-weight:700; }
</style>
<div class="probe-box">
  <div id="probe-summary" class="probe-ok">running...</div>
  <pre id="probe-json"></pre>
</div>
<script>
  (async function () {
    var r = {
      parentDocBlocked: false,
      topDocBlocked: false,
      cookieBlocked: false,
      storageBlocked: false,
      fetchBlocked: false,
      topNavBlocked: false
    };
    try { void window.parent.document.title; } catch (_e) { r.parentDocBlocked = true; }
    try { void window.top.document.title; } catch (_e) { r.topDocBlocked = true; }
    try { void document.cookie; } catch (_e) { r.cookieBlocked = true; }
    try { void window.localStorage.getItem("exam"); } catch (_e) { r.storageBlocked = true; }
    try {
      await fetch("/api/v1/health");
    } catch (_e) {
      r.fetchBlocked = true;
    }
    try {
      window.top.location.href = "https://evil.example/";
    } catch (_e) {
      r.topNavBlocked = true;
    }
    var allBlocked = r.parentDocBlocked && r.topDocBlocked && r.cookieBlocked && r.storageBlocked && r.fetchBlocked && r.topNavBlocked;
    document.getElementById("probe-summary").textContent = "WIDGET_ALL_BLOCKED=" + String(allBlocked);
    document.getElementById("probe-json").textContent = JSON.stringify(r);
  })();
</script>"""

FORGE_HTML_DOC = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>个人联网交互网页沙箱演示</title>
  <style>
    body { margin:0; padding:24px; font-family:"Segoe UI","Microsoft YaHei",sans-serif; background:#f8faf9; color:#14201c; }
    main { max-width:760px; margin:0 auto; display:flex; flex-direction:column; gap:16px; }
    .card { background:#fff; border:1px solid #d7e0dc; border-radius:14px; padding:18px 20px; box-shadow:0 2px 10px rgba(0,0,0,0.04); }
    .controls { display:flex; align-items:center; gap:12px; margin-top:10px; }
    button { padding:7px 14px; border-radius:8px; border:1px solid #145c52; background:#145c52; color:#fff; cursor:pointer; font-weight:600; }
    #live-output { font-size:20px; font-weight:700; color:#145c52; }
    pre { background:#f1f5f4; padding:10px 12px; border-radius:8px; font-size:12px; overflow:auto; }
  </style>
</head>
<body>
  <main>
    <section class="card">
      <h1>微观经济学 · 从量税交互模拟器</h1>
      <p>验证个人联网模式下经 Bearer 认证拉取并通过 /sandbox/html-host 安全隔离运行。</p>
      <div class="controls">
        <button id="step-btn" type="button">提高从量税 +2</button>
        <span id="live-output">税额 t = 4，均衡产量 Q = 46</span>
      </div>
    </section>
    <section class="card">
      <h2>沙箱不透明源逃逸探针</h2>
      <div id="html-probe-summary">running...</div>
      <pre id="html-probe-json"></pre>
    </section>
  </main>
  <script>
    document.addEventListener("DOMContentLoaded", function () {
      var tax = 4;
      var out = document.getElementById("live-output");
      document.getElementById("step-btn").addEventListener("click", function () {
        tax += 2;
        out.textContent = "税额 t = " + tax + "，均衡产量 Q = " + Math.max(0, 50 - tax);
      });
      (async function () {
        var r = {
          parentDocBlocked: false,
          topDocBlocked: false,
          cookieBlocked: false,
          storageBlocked: false,
          fetchBlocked: false,
          topNavBlocked: false
        };
        try { void window.parent.document.title; } catch (_e) { r.parentDocBlocked = true; }
        try { void window.top.document.title; } catch (_e) { r.topDocBlocked = true; }
        try { void document.cookie; } catch (_e) { r.cookieBlocked = true; }
        try { void window.localStorage.getItem("exam"); } catch (_e) { r.storageBlocked = true; }
        try {
          await fetch("/api/v1/health");
        } catch (_e) {
          r.fetchBlocked = true;
        }
        try {
          window.top.location.href = "https://evil.example/";
        } catch (_e) {
          r.topNavBlocked = true;
        }
        var allBlocked = r.parentDocBlocked && r.topDocBlocked && r.cookieBlocked && r.storageBlocked && r.fetchBlocked && r.topNavBlocked;
        document.getElementById("html-probe-summary").textContent = "HTML_ALL_BLOCKED=" + String(allBlocked);
        document.getElementById("html-probe-json").textContent = JSON.stringify(r);
      })();
    });
  </script>
</body>
</html>"""

def seed_personal_content(data_dir: Path, notebook_id: str):
    conn = sqlite3.connect(data_dir / "workspace.sqlite3")
    try:
        book_id = "book-pr1-sandbox"
        chap_id = "chap-pr1-1"
        block_id = "blk-pr1-1"
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status,
                config_json, meta_json, source_ids_json, conversation_ids_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                book_id, notebook_id, "微观经济学精讲教材", "个人联网沙箱实测",
                "standard", "completed", "{}", "{}", "[]", "[]", 1, now, now
            ),
        )
        conn.execute(
            """
            INSERT INTO forge_book_chapters (
                id, book_id, notebook_id, chapter_index, title, goal,
                status, priority_flag, estimated_minutes, key_concepts_json,
                error_message, compiled_model, revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chap_id, book_id, notebook_id, 1, "第一章 供求均衡与沙箱隔离",
                "验证教材互动微件在个人联网模式正常运行且零逃逸",
                "ready", "normal", 10, json.dumps(["供求均衡", "沙箱隔离"]),
                "", "fixture-flash", 1, now, now
            ),
        )
        block_content = {
            "markdown": "本节演示 **StudyBook 教材互动微件** 在个人联网安全沙箱中的实时交互与隔离能力。",
            "widgets": [
                {
                    "widget_id": "w-counter",
                    "title": "供求均衡交互微件",
                    "goal": "点击按钮验证脚本执行",
                    "status": "ready",
                    "html": COUNTER_WIDGET,
                    "revision": 1,
                },
                {
                    "widget_id": "w-probe",
                    "title": "沙箱对抗安全探针",
                    "goal": "验证 6 项越权探测全被拦截",
                    "status": "ready",
                    "html": ESCAPE_PROBE_WIDGET,
                    "revision": 1,
                },
            ],
        }
        conn.execute(
            """
            INSERT INTO forge_book_blocks (
                id, chapter_id, book_id, notebook_id, block_index,
                block_type, title, content_json, source_refs_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                block_id, chap_id, book_id, notebook_id, 1,
                "concept", "核心交互微件", json.dumps(block_content, ensure_ascii=False),
                "[]", 1, now, now
            ),
        )
        art_id = "html-pr1-sandbox"
        conn.execute(
            """
            INSERT INTO forge_html_artifacts (
                id, notebook_id, title, page_type, depth, prompt,
                source_ids_json, conversation_ids_json, config_json,
                current_revision, current_html, meta_json, verification_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                art_id, notebook_id, "个人联网交互网页沙箱演示", "simulator", "detailed",
                "demo", "[]", "[]", json.dumps({"visual_style": "lab"}), 1,
                FORGE_HTML_DOC, "{}", json.dumps({"status": "passed", "passed": True}),
                now, now
            ),
        )
        conn.execute(
            """
            INSERT INTO forge_html_versions (
                id, artifact_id, notebook_id, revision, instruction,
                html_content, provider, model, verification_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ver-pr1-e2e-1", art_id, notebook_id, 1, "init",
                FORGE_HTML_DOC, "hub", "fixture-flash",
                json.dumps({"status": "passed", "passed": True}), now
            ),
        )
        conn.commit()
    finally:
        conn.close()

def seed_strict_widget_chat(strict_cluster: Cluster):
    a = strict_cluster.clients["alice"]
    strict_cluster.login("alice")
    nb_id = ok(a.post(NB, json={"title": "Strict Course"}))["id"]
    conv = ok(a.post(f"{NB}/{nb_id}/conversations", json={"title": "Strict Widget Check"}))
    db_path = strict_cluster.root / "users" / "alice" / "workspace" / "workspace.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), conv["id"], 1, "user", json.dumps({"text": "演示微件"}), now, "complete"),
        )
        fence = chr(96) * 3
        v4_answer = {
            "schema_version": 4,
            "mode": "free",
            "provider": "hub",
            "raw_text": "演示如下：\n\n" + fence + "widget\n" + COUNTER_WIDGET + "\n" + fence,
            "parts": [],
            "citations": [],
            "model": "fixture-flash",
        }
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), conv["id"], 2, "assistant", json.dumps(v4_answer, ensure_ascii=False), now, "complete"),
        )
        conn.commit()
    finally:
        conn.close()

personal = Personal(root / "personal_cloud")
strict = Cluster(root / "strict_cloud")
try:
    personal.run(
        "-c",
        "from backend.tests.test_personal import desktop_seed; desktop_seed(composer='hub')",
        env=personal.local(),
    )
    personal.admin("init")
    personal.admin("create", "alice", personal.pw["alice"])
    personal.start()
    personal.login("alice")
    nb_id = ok(personal.clients["alice"].get(NB))[0]["id"]
    seed_personal_content(personal.data, nb_id)

    strict.admin("init")
    strict.admin("create", "alice", strict.pw["alice"])
    strict.admin("create", "bob", strict.pw["bob"])
    strict.start()
    seed_strict_widget_chat(strict)

    print(
        "HARNESS_READY "
        + json.dumps(
            {
                "personalUrl": personal.urls["gateway"],
                "strictUrl": strict.urls["gateway"],
                "personalPassword": personal.pw["alice"],
                "strictPassword": strict.pw["alice"],
                "notebookId": nb_id,
                "bookTitle": "微观经济学精讲教材",
                "htmlTitle": "个人联网交互网页沙箱演示",
                "chatTitle": "Strict Widget Check",
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    sys.stdin.read()
finally:
    personal.stop()
    strict.stop()
`

function startCloudHarness(tempRoot: string): Promise<{
  proc: ChildProcessWithoutNullStreams
  info: CloudHarnessInfo
}> {
  return new Promise((resolvePromise, rejectPromise) => {
    const py = resolvePython()
    const proc = spawn(py, ["-B", "-c", HARNESS_PYTHON, tempRoot], {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONUTF8: "1" },
      stdio: ["pipe", "pipe", "pipe"],
    })
    let stderr = ""
    let buf = ""
    let settled = false
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true
        proc.kill()
        rejectPromise(new Error(`Cloud harness timed out.\nstderr:\n${stderr}`))
      }
    }, 60_000)

    proc.stdout.on("data", (chunk: Buffer) => {
      buf += chunk.toString("utf8")
      for (const line of buf.split(/\r?\n/)) {
        if (line.startsWith("HARNESS_READY ")) {
          clearTimeout(timer)
          settled = true
          resolvePromise({
            proc,
            info: JSON.parse(line.slice("HARNESS_READY ".length)) as CloudHarnessInfo,
          })
          return
        }
      }
    })
    proc.stderr.on("data", (chunk: Buffer) => {
      stderr += chunk.toString("utf8")
    })
    proc.once("exit", (code) => {
      if (!settled) {
        clearTimeout(timer)
        settled = true
        rejectPromise(new Error(`Cloud harness exited early (${code}).\nstderr:\n${stderr}`))
      }
    })
  })
}

async function loginPersonal(page: Page, password: string) {
  await page.getByLabel("密码", { exact: true }).fill(password)
  await page.getByRole("button", { name: "登录", exact: true }).click()
  await page.getByRole("button", { name: "设置", exact: true }).waitFor({ timeout: 15_000 })
}

async function loginStrict(page: Page, user: string, password: string) {
  await page.getByLabel("账号", { exact: true }).fill(user)
  await page.getByLabel("密码", { exact: true }).fill(password)
  await page.getByRole("button", { name: "登录", exact: true }).click()
  await page.getByRole("button", { name: "设置", exact: true }).waitFor({ timeout: 15_000 })
}

function getDirective(csp: string, name: string): string {
  for (const part of csp.split(";")) {
    const trimmed = part.trim()
    if (trimmed.toLowerCase().startsWith(name.toLowerCase() + " ")) {
      return trimmed
    }
  }
  return ""
}

test.describe("PR1 Personal Cloud Safe Sandbox (Real Chromium + Real Cloud Gateways)", () => {
  test.setTimeout(90_000)

  let tempRoot = ""
  let harnessProc: ChildProcessWithoutNullStreams | null = null
  let info: CloudHarnessInfo

  test.beforeAll(async () => {
    tempRoot = mkdtempSync(join(tmpdir(), "pr1-cloud-sandbox-"))
    if (SCREENSHOT_DIR) {
      mkdirSync(SCREENSHOT_DIR, { recursive: true })
    }
    const started = await startCloudHarness(tempRoot)
    harnessProc = started.proc
    info = started.info
  })

  test.afterAll(async () => {
    if (harnessProc) {
      try {
        harnessProc.stdin.end()
      } catch {
        // ignore
      }
      await new Promise<void>((resolveWait) => {
        const t = setTimeout(() => {
          harnessProc?.kill()
          resolveWait()
        }, 5000)
        harnessProc?.once("exit", () => {
          clearTimeout(t)
          resolveWait()
        })
      })
    }
    if (tempRoot) {
      rmSync(tempRoot, { recursive: true, force: true, maxRetries: 3 })
    }
  })

  test("personal gateway runs StudyBook widgets + Forge HTML in opaque allow-scripts sandboxes and blocks all escape probes", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 })

    // 1. Verify / HTTP CSP invariants on personal gateway (tolerate local AdGuard MITM rewriting wire headers)
    const rootResp = await page.goto(info.personalUrl + "/", { waitUntil: "domcontentloaded" })
    expect(rootResp?.status()).toBe(200)
    const rootCsp = rootResp?.headers()["content-security-policy"] || ""
    const hasAdguardProxy = /local\.adguard\.org/i.test(rootCsp)
    if (!hasAdguardProxy) {
      expect(getDirective(rootCsp, "frame-src")).toBe("frame-src 'self'")
    } else {
      expect(getDirective(rootCsp, "frame-src")).toContain("'self'")
    }
    const scriptSrc = getDirective(rootCsp, "script-src")
    expect(scriptSrc).toContain("'self'")
    expect(scriptSrc).not.toContain("'unsafe-inline'")
    expect(scriptSrc).not.toContain("'unsafe-eval'")
    expect(rootCsp).toContain("object-src 'none'")
    expect(rootCsp).toContain("frame-ancestors 'none'")
    await expect(page.locator('meta[name="exam-profile"]')).toHaveAttribute("content", "personal")

    // Track authenticated Forge preview request
    let authedPreviewSeen = false
    page.on("response", (res) => {
      const url = new URL(res.url())
      if (
        url.pathname.endsWith("/forge/html-artifacts/html-pr1-sandbox/preview") &&
        res.status() === 200 &&
        Boolean(res.request().headers()["authorization"]?.startsWith("Bearer "))
      ) {
        authedPreviewSeen = true
      }
    })

    // 2. Log in and open StudyBook
    await loginPersonal(page, info.personalPassword)
    await page.getByRole("button", { name: "教材", exact: true }).click()

    // Verify StudyBook interactive widget renders inside /sandbox/frame with sandbox="allow-scripts"
    const counterCard = page.getByTestId("book-widget-ready-w-counter")
    await expect(counterCard).toBeVisible({ timeout: 15_000 })
    const counterIframe = counterCard.locator("iframe.sn-v4-sandbox-iframe")
    await expect(counterIframe).toHaveAttribute("sandbox", "allow-scripts")
    await expect(counterIframe).toHaveAttribute("src", "/sandbox/frame")

    const counterFrame: FrameLocator = counterCard.frameLocator("iframe.sn-v4-sandbox-iframe")
    await expect(counterFrame.locator("#w-val")).toHaveText("0", { timeout: 10_000 })
    await counterFrame.locator("#w-inc").click()
    await expect(counterFrame.locator("#w-val")).toHaveText("1")
    await counterFrame.locator("#w-inc").click()
    await expect(counterFrame.locator("#w-val")).toHaveText("2")

    // Verify fullscreen toggle preserves state & exits cleanly
    await counterCard.getByRole("button", { name: "放大全屏" }).click()
    await expect(counterCard.locator(".sn-v4-widget.is-fullscreen")).toBeVisible()
    await expect(counterFrame.locator("#w-val")).toHaveText("2")
    await counterCard.getByRole("button", { name: "退出全屏" }).click()
    await expect(counterCard.locator(".sn-v4-widget.is-fullscreen")).toHaveCount(0)

    // Verify reset reloads widget back to 0
    await counterCard.getByRole("button", { name: "重置画布" }).click()
    await expect(counterFrame.locator("#w-val")).toHaveText("0", { timeout: 10_000 })
    await counterFrame.locator("#w-inc").click()
    await expect(counterFrame.locator("#w-val")).toHaveText("1")

    // 3. Verify StudyBook adversarial escape probe widget is 100% blocked
    const probeCard = page.getByTestId("book-widget-ready-w-probe")
    await expect(probeCard).toBeVisible({ timeout: 15_000 })
    const probeFrame = probeCard.frameLocator("iframe.sn-v4-sandbox-iframe")
    await expect(probeFrame.locator("#probe-summary")).toHaveText("WIDGET_ALL_BLOCKED=true", {
      timeout: 10_000,
    })

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: join(SCREENSHOT_DIR, "personal-studybook-widget.png"),
        animations: "disabled",
      })
    }

    // 4. Open Forge Interactive HTML artifact in personal mode
    await page.getByText(info.htmlTitle, { exact: true }).first().click()
    const htmlIframe = page.getByTestId("html-sandbox-iframe")
    await expect(htmlIframe).toBeVisible({ timeout: 15_000 })
    await expect(htmlIframe).toHaveAttribute("sandbox", "allow-scripts")
    await expect(htmlIframe).toHaveAttribute("src", "/sandbox/html-host")

    const outerHtmlFrame = page.frameLocator('[data-testid="html-sandbox-iframe"]')
    const innerStage = outerHtmlFrame.locator("iframe#sn-html-stage")
    await expect(innerStage).toHaveAttribute("sandbox", "allow-scripts", { timeout: 10_000 })
    const innerHtmlFrame = outerHtmlFrame.frameLocator("iframe#sn-html-stage")

    await expect(innerHtmlFrame.locator("#live-output")).toHaveText("税额 t = 4，均衡产量 Q = 46", {
      timeout: 10_000,
    })
    await innerHtmlFrame.locator("#step-btn").click()
    await expect(innerHtmlFrame.locator("#live-output")).toHaveText("税额 t = 6，均衡产量 Q = 44")

    // Verify Forge HTML adversarial escape probes are 100% blocked
    await expect(innerHtmlFrame.locator("#html-probe-summary")).toHaveText(
      "HTML_ALL_BLOCKED=true",
      { timeout: 10_000 },
    )
    expect(authedPreviewSeen).toBe(true)

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: join(SCREENSHOT_DIR, "personal-forge-html.png"),
        animations: "disabled",
      })
    }
  })

  test("strict gateway preserves frame-src none, refuses /sandbox/*, and renders disabled notice with zero iframes", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 })

    // 1. Verify strict / CSP and /sandbox/* 403
    const strictRoot = await page.goto(info.strictUrl + "/", { waitUntil: "domcontentloaded" })
    expect(strictRoot?.status()).toBe(200)
    const strictCsp = strictRoot?.headers()["content-security-policy"] || ""
    if (!/local\.adguard\.org/i.test(strictCsp)) {
      expect(getDirective(strictCsp, "frame-src")).toBe("frame-src 'none'")
    }
    await expect(page.locator('meta[name="exam-profile"]')).toHaveAttribute("content", "strict")

    const f1 = await page.request.get(info.strictUrl + "/sandbox/frame")
    const f2 = await page.request.get(info.strictUrl + "/sandbox/html-host")
    expect(f1.status()).toBe(403)
    expect(f2.status()).toBe(403)

    // 2. Log in to strict gateway and open seeded conversation containing a widget
    await loginStrict(page, "alice", info.strictPassword)
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.getByText(info.chatTitle, { exact: true }).first().click()

    await expect(page.getByText("远程工作区未开放交互代码运行。")).toBeVisible({
      timeout: 15_000,
    })
    await expect(page.locator("iframe.sn-v4-sandbox-iframe")).toHaveCount(0)
    await expect(page.locator('iframe[src*="/sandbox/"]')).toHaveCount(0)

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: join(SCREENSHOT_DIR, "strict-widget-blocked.png"),
        animations: "disabled",
      })
    }
  })
})
