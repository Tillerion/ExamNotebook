import version from "../../version.json"
import { account, gateway, remote, supports, apiFetch as fetch } from "../../cloud/client"
import { desktopControls } from "../../cloud/desktopHost"
import { useEffect, useState, type ReactNode } from "react"
import { BookOpen, ChevronRight, Database, Cpu, ScanText, GraduationCap } from "lucide-react"
import { ChatSheet } from "../journal/ChatSheet"
import { fetchGlobalLearningSettings, type GlobalLearningSettings } from "./learningPersonalizationApi"
import { fetchParserHubOverview, fetchProvidersOverview, type ParserHubOverview, type ProviderListResponse } from "./providerHubApi"
import { ProviderBrandIcon } from "./ProviderBrandIcon"
import { ModelCapabilityBadges } from "./ModelCapabilityBadges"
import "./welcome.css"

const endpoint = "/api/v1/settings/welcome"
interface Info {
  status: "new" | "existing" | "skipped" | "completed"
  path: string; writable: boolean; free_bytes: number | null; courses: number; channels: number
  slots: string[]; chat_model: string | null; pdf: string; office: string; image: string; fallback: boolean; mineru: string
  retrieval: string; embedding: string; local_state: "disabled" | "loaded" | "failed" | "unverified"
}
const steps = ["欢迎", "存储", "AI", "资料解析与检索", "开始学习"]
const glyphs = [BookOpen, Database, Cpu, ScanText, GraduationCap]
const engines: Record<string,string> = {
  builtin:"内置", mineru:"MinerU", markitdown:"MarkItDown", docling:"Docling",
  vision_or_ocr:"优先视觉模型，回退本机 OCR",local_ocr:"本机 OCR",
  auto:"自动", hybrid:"混合检索", pageindex:"PageIndex 目录树精读",
  local_onnx:"本机 BGE ONNX", provider_slot:"云端向量槽",
}
const modelStatus = {
  disabled:"当前环境已禁用本机向量",
  failed:"本机模型加载失败，请检查依赖和离线权重",
  loaded:"本机模型已加载",
  unverified:"尚未验证本机权重。首次使用可能需要联网下载，离线缺少权重时无法进行语义匹配",
}
export type GuideTarget = "storage" | "api" | "agents" | "slots" | "search" | "parsers" | "obsidian"
type Props = {
  step: number
  setStep: (step: number) => void
  configure: (target: GuideTarget) => void
  finish: (action: "close" | "create" | "import") => void
  course: string | null
}
export async function getWelcomeInfo(signal: AbortSignal): Promise<Info> {
  const res = await fetch(endpoint, { signal, cache:"no-store" })
  if (!res.ok) throw new Error("无法确认当前工作区状态")
  return res.json()
}

export function WelcomeGuide({ step, setStep, configure, finish, course }: Props) {
  const [info,setInfo] = useState<Info>()
  const [prefs,setPrefs] = useState<GlobalLearningSettings>()
  const [providers,setProviders] = useState<ProviderListResponse>()
  const [checks,setChecks] = useState<ParserHubOverview>()
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState("")
  const [attempt,retry] = useState(0)
  const Icon = glyphs[step]

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    setError("")
    if (supports("welcome")) getWelcomeInfo(signal).then(value => {
      if (!signal.aborted) setInfo(value)
    }).catch(() => {
      if (!signal.aborted) setError("工作区状态读取失败。请检查存储目录。")
    })
    if (step >= 2) fetchGlobalLearningSettings(signal).then(value => {
      if (!signal.aborted) setPrefs(value)
    }).catch(() => {
      if (!signal.aborted) setError("默认模型配置暂时读不到。仍可稍后配置。")
    })
    return () => controller.abort()
  },[step,attempt])

  async function done(action: "close" | "create" | "import", skip = false) {
    if (busy) return
    setBusy(true)
    try {
      if (!supports("welcome")) return finish(action)
      const res = await fetch(endpoint, {method:"PUT", headers:{"Content-Type":"application/json","X-ExamNotebook-Action":"workspace"},
        body:JSON.stringify({status:skip ? "skipped" : "completed"})})
      if (!res.ok) throw new Error()
      finish(action)
    } catch { setError("无法记录引导状态。可以重试，或关闭后按 F1 再次进入。") }
    finally { setBusy(false) }
  }
  const personal = remote && account()?.profile === "personal"
  const link = (target: GuideTarget, label: string) => personal || (remote && !["api","slots"].includes(target)) ? null : <button type="button" className="sn-btn" onClick={() => configure(target)}>{label}<ChevronRight size={14}/></button>
  const row = (name:string,value:ReactNode) => <div className="sn-welcome-row"><strong>{name}</strong><div>{value}</div></div>
  const currentProvider = providers?.slots.find(s => s.slot === "chat")?.provider_id || prefs?.default_provider_id
  const choice = info?.chat_model || (prefs?.default_provider === "offline" ? "未指定" :
    prefs?.default_model || (prefs?.default_provider === "responses" ? "订阅默认" : "未指定"))
  const readStatus = async () => {
    setError("")
    setBusy(true)
    try {
      if (step === 2) setProviders(await fetchProvidersOverview())
      else setChecks(await fetchParserHubOverview({includeImageMethods:true}))
    } catch { setError("检测失败，请稍后重试。") }
    finally { setBusy(false) }
  }
  return <ChatSheet className="sn-welcome" aria-label="欢迎向导" dismiss={() => finish("close")}>
    <div className="sn-welcome-brand"><span className="sn-brand-mark"/>ExamNotebook
      <button type="button" aria-label="关闭向导" className="sn-icon-btn" onClick={() => finish("close")}>×</button>
    </div>
    <nav className="sn-welcome-steps" aria-label="向导步骤">
      <div className="sn-welcome-step-compact">
        <span className="sn-welcome-step-count">第 {step + 1} / {steps.length} 步</span>
        <strong>{steps[step]}</strong>
        <span className="sn-welcome-step-dots" aria-hidden="true">
          {steps.map((label, i) => (
            <i key={label} className={i <= step ? "is-done" : undefined} />
          ))}
        </span>
      </div>
      <ol>{steps.map((label,i) => <li key={label} aria-current={step === i ? "step" : undefined}>
        <button type="button" onClick={() => setStep(i)}>{i+1} · {label}</button>
      </li>)}</ol>
    </nav>
    <section key={step}>
      <h2><Icon size={24}/>{step === 0 ? "欢迎使用 ExamNotebook" : steps[step]}</h2>
      {error && <p role="alert">{error} <button className="sn-btn" onClick={() => retry(n=>n+1)}>重新读取</button></p>}
      {step === 0 && <>
        <p>把课件、笔记和练习放进同一门课。先确认资料保存在哪里，再按需连接 AI 和设置检索。</p>
        {row("先读资料", "无需配置模型即可导入讲义、阅读和写笔记。")}
        {row("需要时再连接", "每一步都能跳过。不会在向导中自动测试模型、发送资料或安装外部程序。")}
        {link("storage","使用已有数据")}
        <p>按 F1 或在设置的「帮助与版本」中重新开始。</p>
      </>}
      {step === 1 && remote && <p>资料保存在当前网关的工作区中。目录选择、迁移和备份请在服务器本机完成。</p>}
      {step === 1 && !remote && <>
        <p>使用已有数据时可直接打开旧库，也可以复制到空目录，重启后使用独立副本。</p>
        {info && <>
          {row("当前目录",info.path)}
          {row("本机检查",(info.writable ? "可写" : "无法确认写入权限") + " · " + (info.free_bytes == null ? "容量未知" : "剩余 " + (info.free_bytes / 2**30).toFixed(1) + " GB"))}
          {row("已有数据",info.courses + " 门课程（含归档） · " + info.channels + " 个模型连接")}
        </>}
        {link("storage","选择目录或迁移数据")}
        <p>迁移会先检查目标并请求确认，复制校验成功后切换，失败保留原目录。桌面版请先保存编辑，迁移后重启以使用新目录对应的窗口与浏览器偏好。</p>
      </>}
      {step === 2 && <>
        {personal ? <p>请在电脑端切回单机，打开「设置 → 模型与厂商」填写 API Key。设置完成后再开启个人联网。</p> : <>
        <p>选择 DeepSeek、硅基流动、通义千问、OpenRouter、OpenAI 或 Gemini，填写厂商提供的 API Key。{!remote && "本机 Ollama 默认可免密，需先启动服务并安装模型。"}</p>
        <button type="button" className="sn-btn sn-btn-primary" onClick={()=>configure("api")}>填写 API Key</button>
        <p>首次添加厂商时，未绑定的默认对话会选用首个启用的文本模型。测试可能计费。没有模型也能阅读。</p></>}
        {row("当前配置", info ? info.channels + " 个厂商连接 · 对话默认 " + (prefs ? choice : "待读取") : "正在读取")}
        {link("agents","其他方式 · Codex 订阅与本机 CLI")}
        {!remote && <details><summary>可选 · 联网搜索</summary>
          <p>可配置 Tavily 或 Brave，按需发送搜索词。跳过不影响课程资料检索。</p>
          {link("search","默认模型 → 联网搜索")}
        </details>}
        {!personal && <button className="sn-btn" disabled={busy} onClick={readStatus}>查看本机连接状态</button>}
        {link("slots","选择默认模型")}
        {providers && <>

          {providers.providers.map(p => {
            const m = p.models.find(m => m.id === choice && p.id === currentProvider)
            return <div key={p.id}><ProviderBrandIcon presetId={p.preset_id} protocol={p.protocol} size={16}/> {p.name} · {p.enabled ? "已启用" : "停用"} · {p.has_api_key ? "已保存密钥" : "无密钥"} · {p.models.filter(m=>m.enabled!==false).length} 个启用模型
              {m && <><span> · {m.display_name}{m.enabled === false ? "（已停用）" : ""}</span><ModelCapabilityBadges model={m}/></>}</div>
          })}
          <small>这里仅查看已保存配置，不测试网络或推理。</small>
        </>}
      </>}
      {step === 3 && remote && <p>远程使用内置解析和服务端配置的检索方式。无法从这里启动本机程序。</p>}
      {step === 3 && !remote && <>
        <p>可复制文字的 PDF 和 Office 优先使用内置解析。扫描件、双栏、公式或复杂表格可选 MinerU。</p>
        {info && row("解析方式", "PDF · " + engines[info.pdf] + "　Office · " + engines[info.office] + "　图片 · " + engines[info.image] + (info.fallback ? "（允许内置回退）" : "（未启用回退）"))}
        {info && row("如何找资料", engines[info.retrieval] + " · 推荐自动。混合检索结合关键词与语义，PageIndex 适合有目录的长文。")}
        {info && row("向量模型", engines[info.embedding] + " · " + (info.embedding === "local_onnx" ? modelStatus[info.local_state] :
          info.slots.includes("embedding") ? "已绑定，未测试连通性" : "尚未绑定，当前将尝试本机向量"))}
        <div className="sn-welcome-actions">
          <button type="button" disabled={busy} className="sn-btn" onClick={readStatus}>检测解析器与识图能力</button>
          {link("parsers","调整解析与检索")}
        </div>
        {checks && [...checks.parsers,...checks.image_methods ?? []].map(p => <div key={p.id}>{row(p.display_name,(p.available ? "可用 · " : "未就绪 · ") + p.status_message)}</div>)}
        <details><summary>复杂资料与图片有什么限制？</summary>
          <p>MinerU 本机 CLI 只支持 PDF。云端需 Token，新建或重建索引会上传所选格式的文件，大 PDF 分段上传。Docling 和 MarkItDown 需额外服务或依赖。图片可用视觉槽或本机 OCR，云端视觉可能发送图片并收费。提取失败时原件仍可阅读，缺失的文字无法检索。</p>
        </details>
        <details><summary>什么时候用混合检索或目录树？</summary>
          <p>混合检索适合跨章节找相近概念，本机权重或云端向量未就绪时语义匹配受限。PageIndex 按目录定位章节，提取不到标题或正文时请先检查解析结果。</p>
        </details>
        <details><summary>云端向量、费用与重建索引</summary>
          <p>推荐本机 BGE ONNX。云端须先在默认模型绑定向量槽，再主动切换。导入或重建时的资料文本和检索问题将发给向量厂商，可能收费。切换后从来源行点「重索引」确认重建旧资料。</p>
          {link("slots","配置向量槽")}
        </details>
      </>}
      {step === 4 && <>
        <p>可按需补充下列能力，跳过不会影响本地阅读。新建课程后，在来源栏点「导入资料」。</p>
        {info && !remote && <>
          {row("工作区",info.path)}
          {row("学习配置",(prefs ? choice : "模型待确认") + " · PDF " + engines[info.pdf] + " · " + engines[info.retrieval] + " · " + engines[info.embedding])}
        </>}
        {remote && <p>仅支持 API 模型。联网检索需要账号权限和逐轮授权。</p>}
        {!remote && <details><summary>可选功能与使用影响</summary>
          <p>视觉识图需要视觉槽，还需在解析设置选择视觉优先或手动识图。跳过可用本机 OCR。独立联网搜索需要服务和必要密钥，按轮手动开启，跳过时课程检索仍可用。语音音色在音频概览中选择。默认 Edge 语音需联网，会发送讲稿，离线或服务不可用时无法完成配音。</p>
          <p>模型目录的图像输出标签只标记能力，当前不提供独立生图入口。备用聊天、记忆、推理和审题分工可在高级配置调整。</p>
          {link("slots","识图、语音与联网搜索")}{link("api","查看模型能力")}
          {link("parsers","选择图片解析方式")}
          <p>未绑定 Obsidian 笔记库时无法同步，仍可导出笔记和对话。</p>{link("obsidian","设置 Obsidian")}
        </details>}
        <button className="sn-btn sn-btn-primary" disabled={busy} onClick={() => void done("create")}>新建课程</button>
        {course && <button className="sn-btn" disabled={busy} onClick={() => void done("import")}>向「{course}」导入资料</button>}
      </>}
    </section>
    <footer>
      {step > 0 && <button type="button" className="sn-btn" onClick={() => setStep(step-1)}>上一步</button>}
      <button type="button" className="sn-btn" disabled={busy} onClick={() => void done("close",step < 4)}>{step === 4 ? "完成，稍后建课" : "跳过引导"}</button>
      {step < 4 && <button type="button" className="sn-btn sn-btn-primary" onClick={() => setStep(step+1)}>
        {step === 0 ? "开始设置" : step === 3 ? "沿用当前配置" : "下一步"}
      </button>}
    </footer>
  </ChatSheet>
}

const chapters = [
  ["导入资料", "新建课程，在来源栏选择文件或拖入讲义。可复制文字的 PDF 与 Office 推荐内置解析。导入完成后打开原件，已有课程可直接记笔记。"],
  ["使用 AI", "在模型与厂商选择订阅、API 或本机服务。按需测试连接、同步目录并启用模型，在模型分工中选择默认对话。云端会收到提示和相关上下文，可能计费。"],
  ["用 Forge 练习", "从常用或全部工具进入，确认来源、题型和右侧预览，再开始生成。到任务查看进度，失败后核对模型、格式与资料范围再重试。"],
  ["复习与导出", "从首页待复习或 Forge 复习进入，回看错题和收藏。笔记可导出，绑定 Obsidian 库前请先检查同步目录。"],
  ["备份与换目录", "在存储与数据确认当前路径。先关闭应用，再备份整个数据目录，密钥请另行妥善保管。要沿用旧课程，可直接打开已有工作区或复制为独立副本，重启后切换。密钥若无法解密，请重新填写。迁移当前工作区会立即切换，旧目录保留。"],
  ["常见问题", "目录失效先恢复磁盘或权限。检索不到时，检查来源提取状态、解析器和向量权重，再手动重索引。模型不可用时检查连接、已启用模型与分工。启动失败时记录错误阶段和诊断路径。"],
]
const repo="https://github.com/Tillerion/ExamNotebook"
declare const __WORKSPACE_BUILD__: string
export const buildLabel = "ExamNotebook v" + version + " · 构建 " +
  (typeof __WORKSPACE_BUILD__ === "string" ? __WORKSPACE_BUILD__ : "未知")
export function QuickStart({onStart,onConnect}:{onStart:()=>void;onConnect:()=>void}) {
  const [state,note]=useState("")
  const [release,setRelease]=useState<{name:string,text:string,tag:string}>()
  const restricted=remote && account()?.profile!=="personal"
  const [diagnostic,setDiagnostic]=useState("")
  const host=Reflect.get(window,"__examHost")
  const controls = typeof window !== "undefined" ? desktopControls(window, gateway, remote, account()?.profile) : null
  const system=/Windows|Android|iPhone|iPad|Macintosh|Linux/.exec(navigator.userAgent)?.[0]??"未知系统"
  const info=[buildLabel,system,host?"桌面版":"浏览器",remote?"远程工作区":"本机工作区",navigator.onLine?"在线":"离线"].join(" · ")
  async function check(){
    setRelease(undefined);note("正在检查…")
    const abort=new AbortController()
    const timer=setTimeout(()=>abort.abort(),8000)
    try{
      const response=await fetch("/api/v1/system/check-update",{signal:abort.signal,cache:"no-store"})
      if(response.status===429)return note("更新服务暂时限流，请稍后重试。")
      if(response.status===403)return note("当前账号无权检查更新。")
      if(!response.ok)throw Error()
      const latest=await response.json()
      if(typeof latest.tag!=="string" || !/^v?\d+\.\d+\.\d+[-+.\w]*$/.test(latest.tag))throw Error()
      const core=latest.tag.replace(/^v/,"").split(/[-+]/)[0]
      if(new Intl.Collator("en",{numeric:true}).compare(core,version)<=0)
        return note("当前已是最新版本（v"+version+"）")
      note("发现新版本 "+latest.tag)
      setRelease({tag:latest.tag,name:latest.name||latest.tag,text:latest.body||"暂无更新说明"})
    }catch{note("无法检查更新，请检查网络、代理或稍后重试。")}
    finally{clearTimeout(timer)}
  }
  return <div className="sn-guide-copy sn-setting-page">
    {host && !restricted && <section><h4>个人联网与手机连接</h4>
      <p>电脑和手机登录同一 Tailscale 网络，开启 MagicDNS 和 HTTPS 证书。在电脑设置远程访问密码，再用手机扫码，或将网址填入安卓 APK。保持电脑唤醒，可最小化到托盘。</p>
      <button className="sn-btn" onClick={onConnect}>打开工作区与账号</button>
    </section>}
    {!host && <section><h4>安装、权限与直连</h4>
      <p>{window.isSecureContext && "serviceWorker" in navigator && !document.documentElement.dataset.offlineUnavailable
        ? "从浏览器菜单选择安装或添加到主屏幕。更新前先同步，再关闭所有页面并重新打开。"
        : "离线组件不可用，请使用支持安装的浏览器和可信 HTTPS 地址。"}</p>
      <p>使用已配置的私网与 HTTPS 网关，断开时先检查 Tailscale 和工作区地址。短暂断网时可保留原学习页。需要关页重开时，请提前从个人网关的记忆卡或已保存笔记打开「离线刷卡/记笔记暂存包」，另设口令并主动保存。断网重开首页后解锁，联网回原课程手动同步。退出或切换账号会清除离线数据。个人联网时也可在课程首页或课程列表下载「整课离线只读缓存」，各课共用一个独立口令。</p>
      <p>只在拍照时申请相机权限，也可改选文件。{typeof navigator.share==="function"?"浏览器支持系统分享。":"可通过下载或复制分享。"}
        {typeof screen.orientation?.lock==="function"?"方向控制取决于系统与全屏状态。":"请使用系统旋转控制。"}</p>
    </section>}
    <section><h4>版本与更新 · {buildLabel}</h4>
    <nav><button className="sn-btn sn-btn-primary" disabled={restricted||state==="正在检查…"} onClick={check}>检查更新</button>
      <a href={repo} target="_blank" rel="noreferrer">项目仓库</a>
      <a href={repo+"#readme"} target="_blank" rel="noreferrer">使用文档</a></nav>
    <p role="status">{restricted?"当前工作区不允许检查更新。":state}</p>
    {release&&<section><strong>{release.name}</strong><p style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{release.text}</p>
      <a href={repo+"/releases/tag/"+encodeURIComponent(release.tag)} target="_blank" rel="noreferrer">前往 GitHub 下载</a></section>}
    </section>
    <section><h4>反馈与诊断</h4>
    <p>{info}</p>
    <nav>{["报告 Bug","提出建议"].map(kind=><a key={kind} target="_blank" rel="noreferrer"
      href={repo+"/issues/new?"+new URLSearchParams({title:"["+kind+"] ",body:info+"\n\n请补充说明，提交前请移除私人信息。"})}>{kind}</a>)}
      <button className="sn-btn" onClick={async()=>{try{await navigator.clipboard.writeText(info);setDiagnostic("已复制脱敏诊断")}catch{setDiagnostic("无法使用剪贴板，请手动复制上方信息")}}}>复制脱敏诊断</button>
      {controls&&<button type="button" className="sn-btn" data-testid="open-logs-dir-btn" onClick={()=>controls.send("logs")}>打开日志目录</button>}
    </nav>
    <span role="status">{diagnostic}</span></section>
    <section><h4>欢迎向导与指南</h4>
    <button className="sn-btn" onClick={onStart}>重新打开欢迎向导</button>
    <details><summary>快速指南</summary>{chapters.map(([name,body]) => <details key={name}><summary>{name}</summary><p>{body}</p></details>)}</details>
    <p>MIT 许可证 · 感谢 React、FastAPI、SQLite 和 WebView2 等项目。</p></section>
  </div>
}
