import type { CSSProperties } from "react"
import { BookOpen, Cpu } from "lucide-react"

import antigravitySvg from "@lobehub/icons-static-svg/icons/antigravity.svg"
import baichuanSvg from "@lobehub/icons-static-svg/icons/baichuan-color.svg"
import claudeSvg from "@lobehub/icons-static-svg/icons/claude-color.svg"
import deepseekSvg from "@lobehub/icons-static-svg/icons/deepseek-color.svg"
import elevenlabsSvg from "@lobehub/icons-static-svg/icons/elevenlabs.svg"
import fireworksSvg from "@lobehub/icons-static-svg/icons/fireworks-color.svg"
import geminiSvg from "@lobehub/icons-static-svg/icons/gemini-color.svg"
import grokSvg from "@lobehub/icons-static-svg/icons/grok.svg"
import groqSvg from "@lobehub/icons-static-svg/icons/groq.svg"
import kimiSvg from "@lobehub/icons-static-svg/icons/kimi-color.svg"
import lmstudioSvg from "@lobehub/icons-static-svg/icons/lmstudio.svg"
import metaSvg from "@lobehub/icons-static-svg/icons/meta-color.svg"
import microsoftSvg from "@lobehub/icons-static-svg/icons/microsoft-color.svg"
import minimaxSvg from "@lobehub/icons-static-svg/icons/minimax-color.svg"
import mistralSvg from "@lobehub/icons-static-svg/icons/mistral-color.svg"
import ollamaSvg from "@lobehub/icons-static-svg/icons/ollama.svg"
import openaiSvg from "@lobehub/icons-static-svg/icons/openai.svg"
import openrouterSvg from "@lobehub/icons-static-svg/icons/openrouter-color.svg"
import perplexitySvg from "@lobehub/icons-static-svg/icons/perplexity-color.svg"
import qwenSvg from "@lobehub/icons-static-svg/icons/qwen-color.svg"
import siliconcloudSvg from "@lobehub/icons-static-svg/icons/siliconcloud-color.svg"
import togetherSvg from "@lobehub/icons-static-svg/icons/together-color.svg"
import vllmSvg from "@lobehub/icons-static-svg/icons/vllm-color.svg"
import volcengineSvg from "@lobehub/icons-static-svg/icons/volcengine-color.svg"
import yiSvg from "@lobehub/icons-static-svg/icons/yi-color.svg"
import zhipuSvg from "@lobehub/icons-static-svg/icons/zhipu-color.svg"

export interface ProviderBrandIconProps {
  presetId?: string | null
  protocol?: string | null
  vendor?: string | null
  modelId?: string | null
  size?: number
  className?: string
  style?: CSSProperties
}

function inferBrandFromModelId(modelId?: string | null): string {
  const raw = (modelId ?? "").trim().toLowerCase()
  if (!raw) return ""
  if (raw.includes("/")) {
    const prefix = raw.split("/", 1)[0]
    if (prefix === "anthropic" || prefix === "claude") return "anthropic"
    if (prefix === "google" || prefix === "gemini" || prefix === "gemma") return "gemini"
    if (prefix === "openai") return "openai"
    if (prefix === "deepseek" || prefix === "deepseek-ai") return "deepseek"
    if (prefix === "qwen" || prefix === "alibaba") return "qwen"
    if (prefix === "z-ai" || prefix === "zhipu" || prefix === "thudm") return "zhipu"
    if (prefix === "moonshotai" || prefix === "moonshot" || prefix === "kimi") return "moonshot"
    if (prefix === "minimax") return "minimax"
    if (prefix === "elevenlabs") return "elevenlabs"
    if (prefix === "microsoft" || prefix === "azure") return "microsoft"
    if (prefix === "x-ai" || prefix === "xai") return "xai"
    if (prefix === "mistralai" || prefix === "mistral") return "mistral"
    if (prefix === "meta-llama" || prefix === "meta") return "meta"
    if (prefix === "perplexity") return "perplexity"
    if (prefix === "bytedance" || prefix === "volcengine") return "volcengine"
    if (prefix === "01-ai") return "yi"
  }
  if (raw.includes("claude") || raw.includes("sonnet") || raw.includes("opus") || raw.includes("haiku")) return "anthropic"
  if (raw.includes("gemini") || raw.includes("gemma") || raw.includes("lyria") || raw.includes("imagen") || raw.includes("nano-banana")) return "gemini"
  if (raw.includes("deepseek")) return "deepseek"
  if (raw.includes("qwen") || raw.includes("qwq") || raw.includes("qvq")) return "qwen"
  if (/(?:^|[/\-_])(gpt-|o1|o3|o4|chatgpt|dall-e|whisper|tts-)/.test(raw)) return "openai"
  if (raw.includes("glm-") || raw.includes("chatglm")) return "zhipu"
  if (raw.includes("kimi") || raw.includes("moonshot")) return "moonshot"
  if (raw.includes("minimax") || raw.includes("speech-2") || raw.includes("speech-0")) return "minimax"
  if (raw.includes("elevenlabs") || raw.includes("eleven_")) return "elevenlabs"
  if (raw.includes("edge-neural") || raw.includes("edge_tts")) return "microsoft"
  if (raw.includes("grok")) return "xai"
  if (raw.includes("mistral") || raw.includes("mixtral") || raw.includes("codestral")) return "mistral"
  if (raw.includes("llama")) return "meta"
  if (raw.includes("doubao")) return "volcengine"
  if (raw.includes("sonar")) return "perplexity"
  return ""
}

function normalizeBrandKey(
  presetId?: string | null,
  protocol?: string | null,
  vendor?: string | null,
  modelId?: string | null,
): string {
  const v = (vendor ?? "").trim().toLowerCase()
  if (v === "google") return "gemini"
  if (v && v in LOBE_BRAND_ASSETS) return v

  const fromModel = inferBrandFromModelId(modelId)
  if (fromModel) return fromModel

  const id = (presetId ?? "").trim().toLowerCase()
  if (id === "offline") return "offline"
  if (id === "codex_siwc" || id === "codex_cli" || id === "responses" || id === "openai") return "openai"
  if (id === "anthropic" || id === "claude_coding" || id === "claude_cli") return "anthropic"
  if (id === "antigravity_coding" || id === "agy_cli") return "antigravity"
  if (id === "gemini" || id === "gemini_cli" || id === "google") return "gemini"
  if (id === "xai" || id === "grok_coding") return "xai"
  if (id === "deepseek") return "deepseek"
  if (id === "qwen" || id === "qwen_coding" || id === "qwen_cli") return "qwen"
  if (id === "zhipu" || id === "zhipu_coding") return "zhipu"
  if (id === "moonshot" || id === "kimi_coding" || id === "kimi_cli") return "moonshot"
  if (id === "volcengine" || id === "volcengine_coding") return "volcengine"
  if (id === "minimax" || id === "minimax_coding") return "minimax"
  if (id === "edge_tts" || id === "microsoft" || id === "azure") return "microsoft"
  if (id === "elevenlabs") return "elevenlabs"
  if (id === "siliconflow") return "siliconflow"
  if (id === "openrouter") return "openrouter"
  if (id === "groq") return "groq"
  if (id === "mistral") return "mistral"
  if (id === "meta") return "meta"
  if (id === "perplexity") return "perplexity"
  if (id === "together") return "together"
  if (id === "fireworks") return "fireworks"
  if (id === "baichuan") return "baichuan"
  if (id === "yi") return "yi"
  if (id === "ollama") return "ollama"
  if (id === "lmstudio") return "lmstudio"
  if (id === "vllm") return "vllm"
  if (id === "custom_openai") return "custom"

  const proto = (protocol ?? "").trim().toLowerCase()
  if (proto === "anthropic") return "anthropic"
  if (proto === "gemini") return "gemini"
  if (proto === "codex_siwc") return "openai"
  return "custom"
}

interface BrandAssetSpec {
  src: string
  /** If set, render via CSS mask-image tinted to this exact brand color (or currentColor) */
  tintColor?: string
}

const LOBE_BRAND_ASSETS: Record<string, BrandAssetSpec> = {
  openai: { src: openaiSvg, tintColor: "#10A37F" },
  anthropic: { src: claudeSvg },
  gemini: { src: geminiSvg },
  antigravity: { src: antigravitySvg, tintColor: "#3B82F6" },
  xai: { src: grokSvg, tintColor: "currentColor" },
  deepseek: { src: deepseekSvg },
  qwen: { src: qwenSvg },
  zhipu: { src: zhipuSvg },
  moonshot: { src: kimiSvg },
  volcengine: { src: volcengineSvg },
  minimax: { src: minimaxSvg },
  microsoft: { src: microsoftSvg },
  elevenlabs: { src: elevenlabsSvg, tintColor: "currentColor" },
  siliconflow: { src: siliconcloudSvg },
  openrouter: { src: openrouterSvg },
  groq: { src: groqSvg, tintColor: "#F55036" },
  mistral: { src: mistralSvg },
  meta: { src: metaSvg },
  perplexity: { src: perplexitySvg },
  together: { src: togetherSvg },
  fireworks: { src: fireworksSvg },
  baichuan: { src: baichuanSvg },
  yi: { src: yiSvg },
  ollama: { src: ollamaSvg, tintColor: "currentColor" },
  lmstudio: { src: lmstudioSvg, tintColor: "#6366F1" },
  vllm: { src: vllmSvg },
}

export function ProviderBrandIcon({
  presetId,
  protocol,
  vendor,
  modelId,
  size = 16,
  className,
  style,
}: ProviderBrandIconProps) {
  const brand = normalizeBrandKey(presetId, protocol, vendor, modelId)
  const cls = `sn-provider-brand-icon${className ? ` ${className}` : ""}`

  if (brand === "offline") {
    return (
      <BookOpen
        size={size}
        strokeWidth={1.85}
        aria-hidden="true"
        className={cls}
        style={{ color: "#14b8a6", flexShrink: 0, ...style }}
      />
    )
  }

  const asset = LOBE_BRAND_ASSETS[brand]
  if (asset) {
    if (asset.tintColor) {
      return (
        <span
          aria-hidden="true"
          className={cls}
          style={{
            display: "inline-block",
            width: size,
            height: size,
            flexShrink: 0,
            backgroundColor: asset.tintColor,
            WebkitMaskImage: `url("${asset.src}")`,
            maskImage: `url("${asset.src}")`,
            WebkitMaskRepeat: "no-repeat",
            maskRepeat: "no-repeat",
            WebkitMaskPosition: "center",
            maskPosition: "center",
            WebkitMaskSize: "contain",
            maskSize: "contain",
            ...style,
          }}
        />
      )
    }
    return (
      <img
        src={asset.src}
        alt=""
        aria-hidden="true"
        width={size}
        height={size}
        className={cls}
        style={{
          width: size,
          height: size,
          objectFit: "contain",
          flexShrink: 0,
          ...style,
        }}
      />
    )
  }

  return (
    <Cpu
      size={size}
      strokeWidth={1.85}
      aria-hidden="true"
      className={cls}
      style={{ color: "#6366f1", flexShrink: 0, ...style }}
    />
  )
}
