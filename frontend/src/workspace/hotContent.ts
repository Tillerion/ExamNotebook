import {project,safeText} from "./readerContent"

// Only replay lossless study DTOs after a successful conditional request.
// Unknown rich payloads can still use a redacted read-only preview, never
// an approximation in a live editor.
const fields=new Set((
  "id notebook_id title created_at updated_at markdown kind difficulty generation_mode content_markdown "+
  "source_ids conversation_ids parent_asset_id revision layout style_mode "+
  "conversation_id position role active_version_index versions content_json version_index style text exam_context exam_image_count "+
  "cards due_queue daily_new_limit study_day extra_today reviewed_today due_count new_count card_type front back hint "+
  "source_citation source_id tags due_at reps lapses state is_due next_intervals "+
  "mode questions score total_count correct_count status completed_at collected_indices in_mistake_book_indices "+
  "index type stem options answer explanation knowledge_point mistake_id "+
  "excerpt source_title page_number message_id note items total retry_ids default_retryable facets value label "+
  "source_session_id question_type retry_correct_count wrong_count correct_option_indices wrong_option_counts "+
  "user_note reasons saved_as_good folder_id is_removed types topics exams origins"
).split(" "))
const empty=new Set(["meta","config","pending_short","answers","ui_state_json","attachments","images","exam_origin"])
function reusable(value:unknown,parent=""):boolean {
  if(typeof value==="string")return safeText(value)===value
  if(value===null || typeof value!=="object")return true
  if(Array.isArray(value))return value.every(v=>reusable(v,parent))
  return Object.entries(value).every(([key,v])=>{
    if(empty.has(key)){
      if(v==null || typeof v==="object" && !Object.keys(v).length)return true
      if(key!=="config" || typeof v!=="object" ||
        !Object.keys(v).every(k=>["layout","style_mode"].includes(k)))return false
    }else if(!fields.has(key) &&
      !(["next_intervals","wrong_option_counts"].includes(parent)&&/^\d+$/.test(key)))return false
    return reusable(v,key)
  })
}
export function studyPages(url:string,data:unknown,course:string){
  let path=url.split("?")[0]
  if(path==="forge/mistakes/browse"){
    path="forge/mistakes"
    data=(data as {items:unknown}).items
  }
  if(path.startsWith("notes/")){
    if((data as {id:string}).id!==path.slice(6))throw Error("笔记不匹配")
    data=[data]
    path="notes"
  }
  if(path==="forge/flashcards")path+="?snapshot=1"
  return project(path,data,course)
}
export function prepareStudy(url:string,data:unknown,course:string){
  const pages=studyPages(url,data,course)
  if(reusable(data))return {data:new Blob([JSON.stringify(data)]),previewOnly:false}
  return {data:new Blob([JSON.stringify(pages)]),previewOnly:true}
}
