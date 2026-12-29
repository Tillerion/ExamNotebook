import {
  AutoGrowTextarea,
  SelectDropdown,
  SettingRow,
  SettingSection,
  SettingSwitch,
  type SelectDropdownOption,
} from "../components"
import { NotchSlider } from "../motion"
import { useEffect, useState } from "react"
import { BUILTIN_QUIZ_DEFAULTS, QUIZ_COUNT_LIMITS, QUIZ_QUESTION_TYPE_LABELS,
 fetchGlobalLearningSettings, fetchNotebookLearningSettings, updateGlobalLearningSettings, updateNotebookLearningSettings, updateCourseSharing,
 type Explanation, type GlobalLearningSettings, type NotebookLearningOverride, type ForgeDifficulty, type ForgeQuizDefaults
} from "./learningPersonalizationApi"

const FORGE_DIFFICULTY_OPTIONS: readonly SelectDropdownOption<ForgeDifficulty>[] = [
  { value: "default", label: "默认（贴合资料与真题）", description: "按当前课程难度自动适配" },
  { value: "L1", label: "L1 · 基础巩固", description: "核心定义与直接套用" },
  { value: "L2", label: "L2 · 标准常规", description: "课内例题与单点计算" },
  { value: "L3", label: "L3 · 进阶提升", description: "多步推导与概念辨析" },
  { value: "L4", label: "L4 · 拔高拓展", description: "高阶推导与跨章综合" },
  { value: "L5", label: "L5 · 极难挑战", description: "边界陷阱与综合证明" },
]

export interface LearningPersonalizationPanelProps {
  initialCourse?: boolean
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  onQuizDefaultsSaved?: (defaults: ForgeQuizDefaults | undefined) => void
}

const EXPLANATION_STYLE_OPTIONS: readonly SelectDropdownOption<Explanation>[] = [
  { value: "default", label: "默认（均衡清晰）", description: "概念与例题均衡展开" },
  { value: "intuitive", label: "直觉精讲", description: "类比切入，先懂图像再推式" },
  { value: "exam_sprint", label: "考前速通", tag: "速通", description: "精炼考点、公式与易错点" },
  { value: "rigorous", label: "严谨推导", description: "完整证明与条件边界" },
  { value: "guided", label: "启发引导", description: "分步设问，带动独立思考" },
]

const COURSE_STYLE_OPTIONS: readonly SelectDropdownOption<"" | Explanation>[] = [
  { value: "", label: "跟随全局", description: "沿用个人偏好的默认讲解方式" },
  ...EXPLANATION_STYLE_OPTIONS,
]

type PrefLevel = "less" | "default" | "more"
const sliders = [
  ["derivation", "推导详略", "调节公式与证明展开粒度", "精简", "详尽"],
  ["examples", "举例与图示", "调节例题与直观图示频率", "少用", "多用"],
  ["traps", "易错点提醒", "调节常见误区与陷阱提示", "少提", "多提"],
] as const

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
 const courseMemoryOptions: SelectDropdownOption<"" | "true" | "false">[] = [
   { value: "", label: `跟随全局（${g.memory_enabled ? "开" : "关"}）`, description: "同步个人偏好的默认开关" },
   { value: "true", label: "开启", description: "本课启用学习记忆召回与整理" },
   { value: "false", label: "关闭", description: "停止本课召回与整理，保留已有记录" },
 ]
 return <form data-testid="learning-personalization-panel" className="sn-learning sn-setting-page" onChange={()=>note("")} onSubmit={async e=>{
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
   <SettingSection
     title={activeNotebookTitle || "当前课程规则"}
     description="仅作用于本课问答、刷题与教材生成"
   >
     <SettingRow
       stackMobile
       title="本课学习记忆"
       description="关闭停止本课召回与整理，保留已有记录；重开仅整理新记录"
       control={
         <SelectDropdown<"" | "true" | "false">
           ariaLabel="本课学习记忆"
           triggerTestId="course-memory-select"
           options={courseMemoryOptions}
           value={(course.memory_enabled === null || course.memory_enabled === undefined ? "" : String(course.memory_enabled)) as "" | "true" | "false"}
           onChange={(raw) => {
             note("")
             const value = raw === "" ? null : raw === "true"
             setCourseMemory(value)
             setCourse({ ...course, memory_enabled: value })
           }}
         />
       }
     />
     <SettingRow
       stackMobile
       noBorder
       title="本课讲解风格"
       description="可覆盖全局默认表达方式"
       control={
         <SelectDropdown<"" | Explanation>
           ariaLabel="本课讲解风格"
           triggerTestId="course-style-select"
           options={COURSE_STYLE_OPTIONS}
           value={(course.explanation_style ?? "") as "" | Explanation}
           onChange={(next) => {
             note("")
             setCourse({ ...course, explanation_style: (next || null) as Explanation | null })
           }}
         />
       }
     />
   </SettingSection>

   <SettingSection title="教材与考试口径" description="注明教材版本、符号习惯或期末评分标准">
     <AutoGrowTextarea
       className="sn-setting-textarea"
       aria-label="教材与考试口径"
       minRows={1}
       maxRows={3}
       allowNewlines={false}
       maxLength={200}
       placeholder="如按同济第七版符号与期末评分标准"
       value={course.exam_standard ?? ""}
       onChange={(e) => setCourse({ ...course, exam_standard: e.target.value })}
     />
   </SettingSection>

   <SettingSection title="本课补充指令" description="与全局自定义指令共同生效">
     <textarea
       className="sn-setting-textarea"
       aria-label="本课补充指令"
       rows={5}
       maxLength={1000}
       placeholder="与全局自定义指令一起生效"
       value={course.course_instruction}
       onChange={(e) => setCourse({ ...course, course_instruction: e.target.value })}
     />
   </SettingSection>
 </>:<>
   <SettingSection>
     <SettingRow
       stackMobile
       title="基础讲解风格"
       description="问答与教材的默认表达方式"
       control={
         <SelectDropdown
           ariaLabel="基础讲解风格"
           triggerTestId="personalize-explanation-style"
           options={EXPLANATION_STYLE_OPTIONS}
           value={g.explanation_style ?? "default"}
           onChange={(next) => {
             note("")
             setG({ ...g, explanation_style: next })
           }}
         />
       }
     />
     {sliders.map(([k, title, desc, l, r], idx) => (
       <SettingRow
         key={k}
         stackMobile
         noBorder={idx === sliders.length - 1}
         title={title}
         description={desc}
         control={
           <div className="sn-three">
             <NotchSlider<PrefLevel>
               compact
               mode="track"
               ariaLabel={title}
               testId={`personalize-slider-${k}`}
               value={g[k] ?? "default"}
               options={[
                 { value: "less", label: l },
                 { value: "default", label: "默认" },
                 { value: "more", label: r },
               ]}
               onChange={(next) => {
                 note("")
                 setG({ ...g, [k]: next })
               }}
             />
           </div>
         }
       />
     ))}
   </SettingSection>

   <SettingSection title="自定义指令" description="在个人偏好中优先级最高">
     <textarea
       className="sn-setting-textarea"
       aria-label="自定义指令"
       rows={4}
       maxLength={1000}
       placeholder="希望 AI 怎样讲解？这里的指令优先级最高。"
       value={g.custom_instruction}
       onChange={(e) => setG({ ...g, custom_instruction: e.target.value })}
     />
   </SettingSection>

   <SettingSection title="学习记忆">
     <SettingRow
       asLabel
       title="默认开启学习记忆"
       description="关闭不删历史，可按课程覆盖"
       control={
         <SettingSwitch
           testId="personalize-memory-enabled"
           checked={g.memory_enabled}
           onChange={(e) => {
             setG({ ...g, memory_enabled: e.target.checked })
             setMemoryChanges({ ...memoryChanges, memory_enabled: e.target.checked })
           }}
         />
       }
     />
     <SettingRow
       asLabel
       title="后台自动提炼学情"
       description="每 4 轮问答自动整理错题与盲区"
       control={
         <SettingSwitch
           testId="personalize-memory-auto-extract"
           checked={g.memory_auto_extract_enabled ?? true}
           onChange={(e) => {
             setG({ ...g, memory_auto_extract_enabled: e.target.checked })
             setMemoryChanges({ ...memoryChanges, memory_auto_extract_enabled: e.target.checked })
           }}
         />
       }
     />
     <SettingRow
       asLabel
       noBorder
       title="输入框追问建议"
       description="回复后提供 2–3 条延伸提问"
       control={
         <SettingSwitch
           testId="personalize-followup-suggestion"
           checked={g.followup_suggestion_enabled}
           onChange={(e) => setG({ ...g, followup_suggestion_enabled: e.target.checked })}
         />
       }
     />
   </SettingSection>

   <SettingSection title="刷题默认题量">
     <table className="sn-counts"><thead><tr><th scope="col">题型</th>
       {quizTypes.map(k=><th key={k} scope="col">{QUIZ_QUESTION_TYPE_LABELS[k]}</th>)}
     </tr></thead><tbody>
       {(["instant","mock"] as const).map(mode=><tr key={mode}>
         <th scope="row">{mode==="instant"?"随堂测验":"模拟试卷"}</th>
         {quizTypes.map(k=><td key={k}><input type="number" aria-label={(mode==="instant"?"即时刷题默认":"模拟小测默认")+QUIZ_QUESTION_TYPE_LABELS[k]} min={0} max={QUIZ_COUNT_LIMITS[mode]} value={quiz[mode][k]} onChange={e=>setG({...g,forge_quiz_defaults:{...quiz,[mode]:{...quiz[mode],[k]:Number(e.target.value)}}})}/></td>)}
       </tr>)}
     </tbody></table>
     <SettingRow
       stackMobile
       noBorder
       title="默认难度"
       description="新建测验与试卷的初始难度"
       control={
         <SelectDropdown
           ariaLabel="默认难度"
           triggerTestId="personalize-default-difficulty"
           options={FORGE_DIFFICULTY_OPTIONS}
           value={g.forge_default_difficulty ?? "default"}
           onChange={(next) => {
             note("")
             setG({ ...g, forge_default_difficulty: next })
           }}
         />
       }
     />
   </SettingSection>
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
 return (
   <div className="sn-setting-page sn-sharing-control">
     <SettingSection title="课程学习记忆隔离">
       <SettingRow
         asLabel
         noBorder
         title="允许当前课程跨模型平台使用学习记忆"
         description="关闭后按平台隔离后续召回，不撤回已发内容；学情整理仍汇集本课记录"
         control={
           <SettingSwitch
             testId="course-sharing-switch"
             disabled={busy || share === undefined}
             checked={share ?? false}
             onChange={async (e) => {
               wait(true)
               note("")
               try {
                 set((await updateCourseSharing(id, e.target.checked)).override.share_across_providers)
               } catch {
                 note("未能更新，请重试")
               } finally {
                 wait(false)
               }
             }}
           />
         }
       />
       {error && (
         <p className="sn-conn-error" role="alert">
           {error}
         </p>
       )}
     </SettingSection>
   </div>
 )
}
