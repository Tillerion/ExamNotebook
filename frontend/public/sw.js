// Never intercept authenticated fetches, API routes, media or streams.
// Existing tabs keep the current worker until closed. No forced reload.
// Advertise the embedded editor's handling of draft text on pack changes.
self.addEventListener("message", event => {
  if (event.data === "exam:offline-editor") event.ports[0]?.postMessage("copy-unsaved-v1")
})

// Keep the public recovery document in the worker itself. This also works
// when Cache Storage is unavailable or evicted by the mobile browser.
self.addEventListener("fetch", event => {
  const req=event.request
  const url=new URL(req.url)
  if (req.method!=="GET" || url.origin!==self.location.origin || (url.search && url.search!=="?offline=study") || req.headers.has("Authorization")) return
  if (req.mode==="navigate" && url.pathname==="/") {
    const reader = () => new Response(
      '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ExamNotebook · 离线</title><main style="margin:3vh auto;max-width:32em;padding:16px;font:16px/1.65 system-ui"><strong style="color:#145c52">ExamNotebook</strong><h1>' + (url.search ? '离线复习' : '暂时无法连接工作区') + '</h1><p>可解锁已保存的整课离线只读缓存或离线刷卡/记笔记暂存包。</p><a href="/">重新连接</a></main><style>h1{font-size:24px;color:#145c52}h2{font:600 21px/1.5 "Times New Roman","Source Han Serif SC",serif}main{white-space:pre-wrap;overflow-wrap:anywhere}button,input,textarea{font:inherit;background:white;border:1px solid #aaa;border-radius:10px;min-height:46px;padding:8px;margin:4px;box-sizing:border-box;max-width:100%}textarea{width:100%}@media(prefers-color-scheme:dark){body{background:#17211f;color:#eee}a,h1{color:#8ed6c4}}</style><script>'+'__OFFLINE_SCRIPT__'+'</script></html>',
      {headers:{"Content-Type":"text/html;charset=utf-8","Cache-Control":"no-store","Content-Security-Policy":"default-src 'none'; script-src 'unsafe-inline' blob: 'wasm-unsafe-eval'; worker-src blob:; font-src data: blob:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"}}
    )
    event.respondWith(url.search ? reader() : fetch(req,{cache:"no-store"}).catch(reader))
  }
})
