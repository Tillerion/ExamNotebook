// Text-only projections. Never persist an API envelope, model settings,
// attachment URLs, executable widgets, generated HTML or web citations.
type Row = Record<string, unknown>
const object = (x:unknown):Row => x && typeof x==="object" && !Array.isArray(x) ? x as Row : {}
const array = (x:unknown):unknown[] => Array.isArray(x) ? x : []
export function safeText(x:unknown):string {
  if(typeof x==="number" || typeof x==="boolean") return String(x)
  if(Array.isArray(x)) return x.map(safeText).join("\n")
  if(typeof x!=="string") return ""
  return x.replace(/(?:https?:\/\/|\/\/|\/)[^\s<>"']*\?[^\s<>"']+|data:[^\s]+/gi,"[链接已省略]")
    .replace(/(?:authorization|cookie|api[_ -]?key|(?:access|refresh)[_-]?token|password|secret)["']?\s*[:=][^\n]+|Bearer\s+\S+|(?:sk-|eyJ)[A-Za-z0-9._-]{8,}/gi,"[已隐藏]")
}
export type Page = { heading:string; text:string; answer?:string; map?:ReturnType<typeof import("./forge/simpleMindMapAdapter").parseMarkdownOutline> }

function question(x:unknown):Page {
  const q=object(x)
  return {heading:safeText(q.stem),text:safeText(q.options),
    answer:[q.answer,q.explanation,q.user_note].map(safeText).filter(Boolean).join("\n")}
}
export function project(url:string, data:unknown, course:string):Page[] {
  if(!/^(?:notes|conversations\/[\w-]+\/messages|forge\/(?:flashcards\?snapshot=1|mindmaps|reports|quizzes|mistakes|bookmarks))$/.test(url))throw Error("不支持此资源")
  const rows=url.startsWith("forge/flashcards") ? object(data).cards : data
  if(!Array.isArray(rows)) throw Error("快照结构异常")
  return rows.flatMap((item):Page[]=>{
    const row=object(item)
    if(/^conversations\/[\w-]+\/messages$/.test(url)){
      if(row.conversation_id!==url.split("/")[1]) throw Error("会话归属异常")
      const content=object(row.content_json)
      const text=safeText(content.text) || [...array(content.parts),...array(content.blocks)]
        .map(part=>object(part)).map(part=>safeText(part.markdown ?? (part.kind==="markdown" ? part.content : "")))
        .filter(Boolean).join("\n\n") || safeText(content.raw_text)
      return [{heading:row.role==="user"?"提问":"回答",text:text || "此消息没有可离线阅读的文字。"}]
    }
    if(row.notebook_id!==course) throw Error("课程归属异常")
    const heading=safeText(row.title)
    switch(url.split("?")[0]){
      case "notes":return [{heading,text:safeText(row.markdown)}]
      case "forge/mindmaps":return [{heading,text:safeText(row.content_markdown)}]
      case "forge/reports":return [{heading,text:safeText(row.content_markdown)}]
      case "forge/flashcards":return [{heading:safeText(row.front),text:safeText(row.hint),answer:safeText(row.back)}]
      case "forge/bookmarks":return [{heading,text:[row.excerpt,row.note].map(safeText).join("\n")}]
      case "forge/mistakes":return row.is_removed?[]:[question(row)]
      case "forge/quizzes":return [{heading,text:""},...array(row.questions).map(question)]
      default:throw Error("不支持此资源")
    }
  })
}
