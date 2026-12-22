import {expect,test} from "vitest"
import {composerModelLabel,modelLabel} from "./modelLabel"

test("vendor labels leave version and variant intact",()=>{
  expect(modelLabel("Google: Gemini 3.5:flash")).toBe("Gemini 3.5:flash")
  expect(modelLabel("Zhipu AI：GLM 4.7")).toBe("GLM 4.7")
  expect(composerModelLabel("Google: Gemini 3.5","default")).toBe("Gemini 3.5")
  expect(composerModelLabel("OpenAI: GPT 5","high")).toBe("GPT 5 · 高")
  expect(modelLabel("Qwen3:8b")).toBe("Qwen3:8b")
})
