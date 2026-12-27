// Bundled directly in the worker. No network APIs or HTML rendering of user content.
const root = document.querySelector("main")
const lock = () => location.reload()
let revision = 0
// Another tab may finish syncing while this editor waits for the pack lock.
// Keep unsaved input available for copying, never write it over the new snapshot.
function stopEditing(message, allowCopy) {
  const draft = root.querySelector("textarea[data-unsaved]")
  root.replaceChildren(message)
  if (!allowCopy || !draft || !localStorage.getItem(packKey) || localStorage.getItem(ownerKey) !== packOwner) return
  add("p","此页的修改尚未保存，请先复制下方正文，再打开最新暂存包核对。")
  draft.readOnly = true
  root.append(draft)
  add("button","锁定").onclick = lock
}
window.addEventListener("storage", e => {
  if (!e.key || e.key === ownerKey || e.key === packKey) {
    revision++
    stopEditing("暂存包已变化，请重新打开。", e.key === packKey && e.newValue !== null)
  }
})
window.addEventListener("pageshow", e => { if (e.persisted) lock() })
function add(tag, label) {
  const node = document.createElement(tag)
  node.textContent = label
  root.append(node)
  return node
}
const packOwner=localStorage.getItem(ownerKey)
if (packOwner && !(packOwner.startsWith("locked:") && packOwner.includes("/v2-")) && localStorage.getItem(packKey)) {
  add("h2","离线刷卡/记笔记暂存包")
  const input = add("input","")
  input.type = "password"
  input.autocomplete = "off"
  input.placeholder = "独立离线口令"
  const unlock = add("button","解锁暂存包")
  add("p","忘记口令？联网后回课程首页或课程列表 → 离线下载 → 清除本机暂存包并重设。未同步的评分和笔记修改会丢失，电脑原资料和整课只读缓存不受影响。")
  const error = add("p","")
  unlock.onclick = async () => {
    try {
      const current = revision
      const vault = await unlockPack(input.value,localStorage.getItem(ownerKey))
      input.value = ""
      const {data,save,check} = vault
      async function commit(change) {
        try {
          await navigator.locks.request(packKey, async () => {check(); change(); await save()})
          render()
        } catch { stopEditing("未写入，请检查剩余空间或重新打开最新版本。", true) }
      }
      function render() {
        if (revision !== current || root.dataset.activeReader==="true") return
        check()
        root.dataset.activePack="true"
        root.replaceChildren()
        add("h1","离线复习")
        add("p","待同步 " + (data.cards.filter(c=>c.rating).length + Number(!!data.note?.dirty)) +
          " 项 · 联网后回原课程的记忆卡或笔记，打开暂存包手动同步回电脑。")
        add("button","锁定").onclick = lock
        const card = data.cards.find(c=>!c.rating)
        if (card) {
          add("h2",card.front)
          const flip = add("button","翻面查看答案")
          flip.onclick = () => {
            flip.replaceWith(document.createTextNode(card.back))
            const controls = document.createElement("div")
            root.insertBefore(controls, root.querySelector("textarea")?.previousSibling || null)
            ;["× 没印象","○ 不熟悉","✓ 完全掌握"].forEach((label,i)=>{
              const button = document.createElement("button")
              button.textContent = label
              button.style.color = ["#b42318","#895400","#147443"][i]
              button.onclick = () => {
                if (card.rating) return
                commit(()=>{card.rating=i+1; card.request_id=crypto.randomUUID()})
              }
              controls.append(button)
            })
          }
        }
        const note = data.note
        if (note) {
          add("h2",note.title)
          const editor = add("textarea","")
          editor.value = note.markdown
          editor.setAttribute("aria-label","离线笔记正文")
          editor.rows = 9
          const store = add("button","保存离线笔记")
          editor.oninput = () => {
            editor.toggleAttribute("data-unsaved", editor.value !== note.markdown)
            for (const b of root.querySelectorAll("button")) b.disabled = b !== store
          }
          store.onclick = () => commit(()=>{
            // Leave an older, unconfirmed edit unnumbered for the version check.
            if (!note.dirty) note.request_id=crypto.randomUUID()
            note.markdown=editor.value
            note.dirty=true
          })
        }
      }
      render()
    } catch { error.textContent="无法解锁，请检查口令和设备归属。" }
  }
}
