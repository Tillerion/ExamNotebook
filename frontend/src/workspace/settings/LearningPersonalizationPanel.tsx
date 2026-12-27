import { Choice } from "./../Choice"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { useEffect, useState } from "react"
import { BUILTIN_QUIZ_DEFAULTS, QUIZ_COUNT_LIMITS, QUIZ_QUESTION_TYPE_LABELS,
 fetchGlobalLearningSettings, fetchNotebookLearningSettings, updateGlobalLearningSettings, updateNotebookLearningSettings, updateCourseSharing,
 type Explanation, type GlobalLearningSettings, type NotebookLearningOverride, type ForgeDifficulty, type ForgeQuizDefaults
} from "./learningPersonalizationApi"

const FORGE_DIFFICULTY_LABELS: Record<ForgeDifficulty, string> = {
  default: "默认（贴合资料与真题）",
  L1: "L1 · 基础巩固",
  L2: "L2 · 标准常规",
  L3: "L3 · 进阶提升",
  L4: "L4 · 拔高拓展",
  L5: "L5 · 极难挑战",
}

export interface LearningPersonalizationPanelProps {
  initialCourse?: boolean
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  onQuizDefaultsSaved?: (defaults: ForgeQuizDefaults | undefined) => void
}

const styles = {default:"默认（均衡清晰）", intuitive:"直觉精讲", exam_sprint:"考前速通", rigorous:"严谨推导", guided:"启发引导"}
const levels = ["less","default","more"] as const
const sliders = [["derivation","推导详略","精简","详尽"],["examples","举例与图示","少用","多用"],["traps","易错点提醒","少提","多提"]] as const

const quizTypes = ["single_choice","multiple_choice","true_false","fill_blank"] as const

export function LearningPersonalizationPanel({ initialCourse, activeNotebookId:id, activeNotebookTitle, onQuizDefaultsSaved }: LearningPersonalizationPanelProps) {
 const [g,setG]=useState<GlobalLearningSettings>()
 const [course,setCourse]=useState<NotebookLearningOverride>()
 const [memoryChanges,setMemoryChanges]=useState<Partial<Pick<GlobalLearningSettings,"memory_enabled"|"memory_auto_extract_enabled">>>({})
 const [courseMemory,setCourseMemory]=useState<boolean|null>()
 const [busy,setBusy]=useState(false)
 const [status,note]=useState("")
 useEffect(()=>{
   const c=new AbortController()
   setG(undefined); setCourse(undefined)
   setMemoryChanges({}); setCourseMemory(undefined)
   const request=initialCourse && id ? fetchNotebookLearningSettings(id,c.signal).then(r=>{
     if(!c.signal.aborted){setG(r.global_settings);setCourse(r.override)}
   }) : fetchGlobalLearningSettings(c.signal).then(r=>{if(!c.signal.aborted)setG(r)})
   request.catch(()=>{if(!c.signal.aborted)note("读取失败，请重新打开设置")})
   return ()=>c.abort()
 },[id,initialCourse])
 if(!g)return <p>{status||"正在读取…"}</p>
 const quiz=g.forge_quiz_defaults??BUILTIN_QUIZ_DEFAULTS
 const options=Object.entries(styles).map(([v,label])=><option key={v} value={v}>{label}</option>)
 return <form data-testid="learning-personalization-panel" className="sn-learning" onChange={()=>note("")} onSubmit={async e=>{
   e.preventDefault()
   setBusy(true)
   try{
     if(course&&id){
       const result=await updateNotebookLearningSettings(id,{...course,enabled:true},courseMemory)
       setCourse(result.override)
       setCourseMemory(undefined)
     }else{
       const saved=await updateGlobalLearningSettings(g,memoryChanges)
       setMemoryChanges({})
       setG(saved);onQuizDefaultsSaved?.(saved.forge_quiz_defaults)
     }
     note("已保存")
   }catch(err){note(err instanceof Error?err.message:"保存失败")}
   finally{setBusy(false)}
 }}>
 <fieldset disabled={busy}>
 {course?<>
   <strong>{activeNotebookTitle}</strong>
   <label>本课学习记忆<Choice aria-label="本课学习记忆" value={String(course.memory_enabled??"")} onChange={e=>{
     const value=e.target.value===""?null:e.target.value==="true"
     setCourseMemory(value);setCourse({...course,memory_enabled:value})
   }}><option value="">跟随全局（{g.memory_enabled?"开":"关"}）</option><option value="true">开启</option><option value="false">关闭</option></Choice></label>
   <small>关闭后停止本课学习记忆召回及自动、手动学情整理，保留已有记录。重新开启只自动整理新记录。</small>
   <label>本课讲解风格<Choice value={course.explanation_style??""} onChange={e=>setCourse({...course,explanation_style:e.target.value as Explanation||null})}><option value="">跟随全局</option>{options}</Choice></label>
   <label>教材与考试口径<AutoGrowTextarea minRows={1} maxRows={3} allowNewlines={false} maxLength={200} placeholder="如按同济第七版符号与期末评分标准" value={course.exam_standard??""} onChange={e=>setCourse({...course,exam_standard:e.target.value})}/></label>
   <label>本课补充指令<textarea rows={6} maxLength={1000} placeholder="与全局自定义指令一起生效" value={course.course_instruction} onChange={e=>setCourse({...course,course_instruction:e.target.value})}/></label>
 </>:<>
   <label>基础讲解风格<Choice value={g.explanation_style??"default"} onChange={e=>setG({...g,explanation_style:e.target.value as Explanation})}>{options}</Choice></label>
   <section>{sliders.map(([k,title,l,r])=>{
     const i=levels.indexOf(g[k]??"default")
     return <label key={k}>{title}<span className="sn-three"><input type="range" aria-label={title} aria-valuetext={[l,"默认",r][i]} min={0} max={2} step={1} value={i} onChange={e=>setG({...g,[k]:levels[e.target.valueAsNumber]})}/><small>{l}</small><small>默认</small><small>{r}</small></span></label>
   })}</section>
   <label>自定义指令<textarea rows={4} maxLength={1000} placeholder="希望怎样讲解？这里的要求在个人偏好中优先级最高。" value={g.custom_instruction} onChange={e=>setG({...g,custom_instruction:e.target.value})}/></label>
   <section>
     <label>默认开启学习记忆<input type="checkbox" checked={g.memory_enabled} onChange={e=>{
       setG({...g,memory_enabled:e.target.checked});setMemoryChanges({...memoryChanges,memory_enabled:e.target.checked})
     }}/></label>
     <small>控制学习记忆召回与学情整理。课程规则可单独覆盖，关闭不会删除历史。</small>
     <label>后台自动提炼学情<input type="checkbox" checked={g.memory_auto_extract_enabled??true} onChange={e=>{
       setG({...g,memory_auto_extract_enabled:e.target.checked});setMemoryChanges({...memoryChanges,memory_auto_extract_enabled:e.target.checked})
     }}/></label>
     <small>对开启学习记忆的课程，每满 4 轮新问答，自动将本课问答片段、错题和盲区发给学情整理模型，留空跟随默认主模型。重开后只自动整理新记录。关闭自动仍可召回，手动整理历史需另行确认。</small>
   </section>
   <section><strong>刷题默认题量</strong>
   <table className="sn-counts"><thead><tr><th scope="col">题型</th>
     {quizTypes.map(k=><th key={k} scope="col">{QUIZ_QUESTION_TYPE_LABELS[k]}</th>)}
   </tr></thead><tbody>
     {(["instant","mock"] as const).map(mode=><tr key={mode}>
       <th scope="row">{mode==="instant"?"随堂测验":"模拟试卷"}</th>
       {quizTypes.map(k=><td key={k}><input type="number" aria-label={(mode==="instant"?"即时刷题默认":"模拟小测默认")+QUIZ_QUESTION_TYPE_LABELS[k]} min={0} max={QUIZ_COUNT_LIMITS[mode]} value={quiz[mode][k]} onChange={e=>setG({...g,forge_quiz_defaults:{...quiz,[mode]:{...quiz[mode],[k]:Number(e.target.value)}}})}/></td>)}
     </tr>)}
   </tbody></table>
   <label>默认难度<Choice value={g.forge_default_difficulty??"default"} onChange={e=>setG({...g,forge_default_difficulty:e.target.value as ForgeDifficulty})}>{Object.entries(FORGE_DIFFICULTY_LABELS).map(([v,t])=><option key={v} value={v}>{t}</option>)}</Choice></label>
   <label>开启输入框追问建议<input type="checkbox" checked={g.followup_suggestion_enabled} onChange={e=>setG({...g,followup_suggestion_enabled:e.target.checked})}/></label></section>
 </>}
 <div className="sn-learning-save"><button className="sn-btn sn-btn-primary" type="submit">保存{course?"课程规则":"学习偏好"}</button> <span role="status">{status}</span></div>
 </fieldset></form>
}

export function SharingControl({id}:{id:string}){
 const [share,set]=useState<boolean>()
 const [busy,wait]=useState(false)
 const [error,note]=useState("")
 useEffect(()=>{
   const c=new AbortController()
   fetchNotebookLearningSettings(id,c.signal).then(r=>{if(!c.signal.aborted)set(r.override.share_across_providers??true)})
     .catch(()=>{if(!c.signal.aborted)note("暂时无法读取课程隔离设置")})
   return ()=>c.abort()
 },[id])
 return <section style={{marginTop:24}}>
  <label><input type="checkbox" disabled={busy||share===undefined} checked={share??false} onChange={async e=>{
    wait(true);note("")
    try{set((await updateCourseSharing(id,e.target.checked)).override.share_across_providers)}
    catch{note("未能更新，请重试")}
    finally{wait(false)}
  }}/> 允许当前课程跨模型平台使用学习记忆</label>
  <p>关闭后按模型平台隔离后续召回，不会撤回已发送的内容。学情整理仍可汇集本课不同平台的记录，后台自动提炼可在学习偏好中关闭。</p>
  {error&&<p role="alert">{error}</p>}
 </section>
}
