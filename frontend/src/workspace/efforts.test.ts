import {expect,it} from "vitest"
import {effortTitle,formatReasoningEffortLabel} from "./efforts"
import {sanitizePreferences} from "./preferences"
it("keeps defaults distinct from off and shows native tiers and budgets",()=>{
 expect([null,"","auto","default","none","off","on","minimal","low","medium","high","xhigh","ultra"].map(formatReasoningEffortLabel))
   .toEqual(["默认","默认","默认","默认","关闭","关闭","开启","极低","低","中","高","极高","极限"])
 expect(effortTitle("zhipu","glm-5",["off","on"])).toBe("深度思考开关")
 for(const id of ["claude-sonnet-4-6","claude-opus-5"])expect(effortTitle("anthropic",id)).toBe("推理强度")
 expect(effortTitle("anthropic","claude-4.5")).toContain("预算")
 expect(effortTitle("gemini","gemini-3.1-pro")).toBe("推理强度")
 expect(effortTitle("qwen")).toContain("预算")
})
it("preserves registered chords and fine reading values",()=>{
 const change={shortcuts:{book:"Alt+P"},readingSize:17.6,readingSpacing:1.71}
 expect(sanitizePreferences(change)).toMatchObject(change)
})
