import {
  Compass,
  Ear,
  Eye,
  FileText,
  Globe,
  Image as ImageIcon,
  Lightbulb,
  Volume2,
  Video,
  Wrench,
} from "lucide-react"
import { getModelOutputKind, type ProviderModelEntry } from "./providerHubApi"
import "./model-capability-badges.css"

export interface ModelCapabilityBadgesProps {
  model: Pick<
    ProviderModelEntry,
    | "id"
    | "display_name"
    | "input_modalities"
    | "output_modalities"
    | "supports_vision"
    | "supports_reasoning"
    | "supports_tools"
    | "supports_web_search"
    | "web_search_mode"
    | "is_free"
    | "slots"
  >
  compact?: boolean
  showOutputTag?: boolean
}

export function ModelCapabilityBadges({
  model,
  compact = false,
  showOutputTag = true,
}: ModelCapabilityBadgesProps) {
  const inMods = new Set(model.input_modalities ?? ["text"])
  if (model.supports_vision) inMods.add("image")
  const outKind = getModelOutputKind(model as ProviderModelEntry)
  const iconSize = compact ? 11 : 12.5

  const hasMultimodalIn =
    inMods.has("image") || inMods.has("audio") || inMods.has("video") || inMods.has("pdf")

  return (
    <span className={`sn-cap-badges${compact ? " is-compact" : ""}`}>
      {/* Output modality explicit pill (distinguishes image/audio/embedding outputs from text outputs) */}
      {showOutputTag && outKind === "image" && (
        <span
          className="sn-cap-out-pill is-image"
          title="输出模态：直接生成图片（不会出现在纯文本 Forge 对话队列）"
        >
          <ImageIcon size={11} />
          <span>仅出图</span>
        </span>
      )}
      {showOutputTag && outKind === "text_and_image" && (
        <span
          className="sn-cap-out-pill is-image"
          title="输出模态：支持文字与直接生成图片"
        >
          <ImageIcon size={11} />
          <span>文+图输出</span>
        </span>
      )}
      {showOutputTag && outKind === "audio" && (
        <span
          className="sn-cap-out-pill is-audio"
          title="输出模态：直接生成音频/语音（不会出现在纯文本 Forge 对话队列）"
        >
          <Volume2 size={11} />
          <span>音频输出</span>
        </span>
      )}
      {showOutputTag && outKind === "embedding" && (
        <span
          className="sn-cap-out-pill is-embed"
          title="向量检索专用模型（不用于对话与出题）"
        >
          <Compass size={11} />
          <span>向量</span>
        </span>
      )}
      {showOutputTag && outKind === "video" && (
        <span className="sn-cap-out-pill"><Video size={11} />视频输出</span>
      )}
      {showOutputTag && outKind === "unknown" && (
        <span className="sn-cap-out-pill">输出能力待确认</span>
      )}
      {showOutputTag && !compact && outKind === "text" && hasMultimodalIn && (
        <span
          className="sn-cap-out-pill is-text-mm"
          title="多模态输入，输出文字（可用于对话、视觉解析与 Forge 出题）"
        >
          多模态→文
        </span>
      )}

      {/* Input modality capability icons */}
      {inMods.has("image") && (
        <span className="sn-cap-dot is-vision" title="支持视觉/图像输入">
          <Eye size={iconSize} />
        </span>
      )}
      {!compact && inMods.has("audio") && (
        <span className="sn-cap-dot is-audio" title="支持音频输入">
          <Ear size={iconSize} />
        </span>
      )}
      {!compact && inMods.has("video") && (
        <span className="sn-cap-dot is-video" title="支持视频输入">
          <Video size={iconSize} />
        </span>
      )}
      {!compact && inMods.has("pdf") && (
        <span className="sn-cap-dot is-pdf" title="支持 PDF / 文档直读输入">
          <FileText size={iconSize} />
        </span>
      )}

      {/* Reasoning / Tools / Web Search / Free */}
      {model.supports_reasoning && (
        <span className="sn-cap-dot is-reasoning" title="支持深度推理 / 思考链">
          <Lightbulb size={iconSize} />
        </span>
      )}
      {!compact && model.supports_tools && (
        <span className="sn-cap-dot is-tools" title="支持函数/工具调用">
          <Wrench size={iconSize} />
        </span>
      )}
      {(model.web_search_mode === "native" ||
        (model.web_search_mode !== "none" && model.supports_web_search)) && (
        <span
          className={`sn-cap-dot is-web${model.web_search_mode === "native" ? " is-native" : " is-optional"}`}
          title={
            model.web_search_mode === "native"
              ? "默认自带联网搜索（原生联网模型）"
              : "默认不搜索网页，提问仍会发给所选模型。可在对话中按轮开启联网搜索。"
          }
        >
          <Globe size={iconSize} />
        </span>
      )}
      {model.is_free && (
        <span className="sn-cap-free-pill" title="免费模型">
          免费
        </span>
      )}
    </span>
  )
}
