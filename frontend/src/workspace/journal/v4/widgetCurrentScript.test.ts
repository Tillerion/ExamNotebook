// @vitest-environment jsdom
import { afterEach, describe, expect, test } from "vitest"
import { parseV4StreamIncremental } from "./streamSegmenter"

function parseWidget(body: string) {
  const parts = parseV4StreamIncremental("```widget\n" + body + "\n```\n", false)
  const widget = parts.find((p) => p.kind === "widget")
  if (!widget || widget.kind !== "widget") throw new Error("widget not parsed")
  return widget
}

/** Mimics the sandbox host: inject html into #sn-widget-root, then run the extracted script. */
function mountAndRun(widget: ReturnType<typeof parseWidget>) {
  document.body.innerHTML = `<div id="sn-widget-root">${widget.html}</div>`
  new Function(widget.script)()
  return document.getElementById("sn-widget-root") as HTMLElement
}

afterEach(() => {
  document.body.innerHTML = ""
  delete (document as unknown as Record<string, unknown>).currentScript
  delete (window as unknown as Record<string, unknown>).__snCurrentScript
})

describe("widget document.currentScript compatibility", () => {
  test("script that was inside <section> can still use document.currentScript.closest('section')", () => {
    const widget = parseWidget(`<section class="lab">
  <style>.lab{color:red}</style>
  <p data-out></p>
  <button type="button" data-next>go</button>
  <script>
    (() => {
      const root = document.currentScript.closest('section');
      const out = root.querySelector('[data-out]');
      out.textContent = 'ready';
      root.querySelector('[data-next]').addEventListener('click', () => { out.textContent = 'clicked'; });
    })();
  </script>
</section>`)
    expect(widget.stage).toBe("ready")
    const root = mountAndRun(widget)
    expect(root.querySelector("[data-out]")?.textContent).toBe("ready")
    root.querySelector<HTMLButtonElement>("[data-next]")?.click()
    expect(root.querySelector("[data-out]")?.textContent).toBe("clicked")
  })

  test("script placed after a sibling element can use document.currentScript.previousElementSibling", () => {
    const widget = parseWidget(`<div class="sql-lab">
  <select data-join><option>left</option></select>
  <pre></pre>
</div>
<script>
(() => {
  const root = document.currentScript.previousElementSibling;
  root.querySelector('pre').textContent = root.querySelector('[data-join]').value;
})();
</script>`)
    const root = mountAndRun(widget)
    expect(root.querySelector("pre")?.textContent).toBe("left")
  })

  test("multiple scripts each resolve their own original position", () => {
    const widget = parseWidget(`<div id="a"><span data-t></span><script>document.currentScript.parentElement.querySelector('[data-t]').textContent='A'</script></div>
<div id="b"><span data-t></span><script>document.currentScript.parentElement.querySelector('[data-t]').textContent='B'</script></div>`)
    const root = mountAndRun(widget)
    expect(root.querySelector("#a [data-t]")?.textContent).toBe("A")
    expect(root.querySelector("#b [data-t]")?.textContent).toBe("B")
  })

  test("falls back to a detached-safe element when the slot is missing so lookups never hit null", () => {
    const widget = parseWidget(`<div id="x"></div>
<script>window.__probe = document.currentScript && document.currentScript.nodeType;</script>`)
    document.body.innerHTML = `<div id="sn-widget-root"></div>`
    new Function(widget.script)()
    expect((window as unknown as { __probe?: number }).__probe).toBe(1)
    delete (window as unknown as Record<string, unknown>).__probe
  })
})
