const labels:Record<string,string>={auto:"默认",default:"默认",off:"关闭",none:"关闭",on:"开启",minimal:"极低",low:"低",medium:"中",high:"高",xhigh:"极高",max:"最高",ultra:"极限"}
export function formatReasoningEffortLabel(value?:string|null){
 const key=value?.trim().toLowerCase()||"default"
 return labels[key]??key
}
export function effortTitle(preset?:string|null,id?:string|null,tiers:string[]=[]){
 const model=id?.toLowerCase()??""
 if(tiers.includes("on")&&!tiers.includes("high"))return "深度思考开关"
 if(["qwen","qwen_coding","siliconflow"].includes(preset??"")||
   (preset==="gemini"&&!model.includes("gemini-3"))||
   (["anthropic","claude_coding"].includes(preset??"")&&!/4[.-][6-9]|(?:claude|opus|sonnet)-5/.test(model)))return "思考预算（自定义档位）"
 return "推理强度"
}
