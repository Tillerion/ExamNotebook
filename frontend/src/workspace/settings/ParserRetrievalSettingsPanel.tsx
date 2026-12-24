import { Choice } from "./../Choice"
import { isPersonalCloud } from "../../cloud/client"
import { useCallback, useEffect, useState } from "react"
import { SecretPasswordInput } from "../motion"
import {
  fetchParserHubOverview,
  updateParserHubSettings,
  type EmbeddingBackendChoice,
  type ImageParserChoice,
  type MinerUMode,
  type OfficeParserChoice,
  type ParserHubOverview,
  type PdfParserChoice,
  type RetrievalStrategyChoice,
} from "./providerHubApi"
import "./v2-settings.css"

export function ParserRetrievalSettingsPanel() {
  const personalMode = isPersonalCloud()
  const [overview, setOverview] = useState<ParserHubOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [pdfParser, setPdfParser] = useState<PdfParserChoice>("builtin")
  const [officeParser, setOfficeParser] = useState<OfficeParserChoice>("builtin")
  const [imageParser, setImageParser] = useState<ImageParserChoice>("vision_or_ocr")
  const [fallbackToBuiltin, setFallbackToBuiltin] = useState(true)
  const [mineruMode, setMineruMode] = useState<MinerUMode>("cloud_api")
  const [mineruApiBase, setMineruApiBase] = useState("https://mineru.net/api/v4")
  const [mineruTokenInput, setMineruTokenInput] = useState("")
  const [doclingUrl, setDoclingUrl] = useState("")
  const [retrievalStrategy, setRetrievalStrategy] = useState<RetrievalStrategyChoice>("auto")
  const [embeddingBackend, setEmbeddingBackend] = useState<EmbeddingBackendChoice>("local_onnx")

  const applyOverview = (data: ParserHubOverview) => {
    setOverview(data)
    setPdfParser(data.settings.pdf_parser)
    setOfficeParser(data.settings.office_parser)
    setImageParser(
      data.settings.image_parser ??
        (data.settings.image_vision_enabled ? "vision_or_ocr" : "local_ocr"),
    )
    setFallbackToBuiltin(data.settings.fallback_to_builtin)
    setMineruMode(data.settings.mineru_mode)
    setMineruApiBase(data.settings.mineru_api_base)
    setDoclingUrl(data.settings.docling_serve_url)
    setRetrievalStrategy(data.settings.retrieval_strategy)
    setEmbeddingBackend(data.settings.embedding_backend)
  }

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await fetchParserHubOverview()
      applyOverview(data)
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载解析与检索配置失败。")
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const persistSettings = async (
    overrides?: Partial<{
      pdf_parser: PdfParserChoice
      office_parser: OfficeParserChoice
      image_parser: ImageParserChoice
      fallback_to_builtin: boolean
      mineru_mode: MinerUMode
      mineru_api_base: string
      docling_serve_url: string
      retrieval_strategy: RetrievalStrategyChoice
      embedding_backend: EmbeddingBackendChoice
    }>,
    includeToken = false,
    note = "解析与检索配置已自动保存。",
  ) => {
    const nextPdf = overrides?.pdf_parser ?? pdfParser
    const nextOffice = overrides?.office_parser ?? officeParser
    const nextImage = overrides?.image_parser ?? imageParser
    const nextMode = overrides?.mineru_mode ?? mineruMode
    if (nextMode === "local_cli" && (nextOffice === "mineru" || nextImage === "mineru")) {
      return
    }
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const basePayload = {
        pdf_parser: nextPdf,
        office_parser: nextOffice,
        image_parser: nextImage,
        image_vision_enabled: nextImage === "vision_or_ocr",
        fallback_to_builtin: overrides?.fallback_to_builtin ?? fallbackToBuiltin,
        retrieval_strategy: overrides?.retrieval_strategy ?? retrievalStrategy,
        embedding_backend: overrides?.embedding_backend ?? embeddingBackend,
      }
      const data = await updateParserHubSettings(
        personalMode
          ? basePayload
          : {
              ...basePayload,
              mineru_mode: nextMode,
              mineru_api_base: (overrides?.mineru_api_base ?? mineruApiBase).trim(),
              ...(includeToken && mineruTokenInput.trim()
                ? { mineru_api_token: mineruTokenInput.trim() }
                : {}),
              docling_serve_url: (overrides?.docling_serve_url ?? doclingUrl).trim(),
            },
      )
      applyOverview(data)
      if (includeToken && !personalMode) setMineruTokenInput("")
      setNotice(note)
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败。")
    } finally {
      setSaving(false)
    }
  }

  const handleSave = async () => {
    await persistSettings(undefined, true, "解析与检索配置已保存。")
  }

  if (loading && !overview) {
    return <div className="sn-v2-loading">正在读取文档解析器与检索状态…</div>
  }

  const parsers = overview?.parsers ?? []
  const emb = overview?.embedding
  const mineruCloudReady = Boolean(
    overview?.settings.mineru_mode === "cloud_api" && overview?.settings.has_mineru_token,
  )
  const doclingCloudReady = Boolean(
    parsers.find((p) => p.id === "docling" && p.mode === "http_service" && p.available),
  )
  const mineruSelected = [pdfParser, officeParser, imageParser].includes("mineru")
  const incompatibleMineru = !personalMode && mineruMode === "local_cli" &&
    (officeParser === "mineru" || imageParser === "mineru")

  return (
    <div className="sn-v2-panel" data-testid="parser-retrieval-settings-panel">
      {personalMode && (
        <div className="sn-v2-banner" role="note" data-testid="personal-parsers-notice">
          个人联网下可调整检索策略、向量后端、图片识图与单机已配好的云端解析器；修改 MinerU Token、Docling 地址或本机 CLI 请切回电脑单机模式。
        </div>
      )}
      {error && (
        <div className="sn-v2-banner is-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="sn-v2-banner is-ok" role="status">
          {notice}
        </div>
      )}

      <section className="sn-v2-section">
        <h4>解析引擎</h4>
        <p className="sn-v2-desc">普通 PDF 和 Office 推荐内置。扫描件、双栏或公式可选 MinerU，云端需要 Token 并会上传所选格式的原件。本机 CLI 仅适用 PDF。云端视觉会发送图片，限本机处理请选择本机 OCR。</p>
        <details>
        <summary>查看引擎安装与配置状态</summary>
        <ul className="sn-v2-list">
          {parsers.map((p) => (
            <li key={p.id} className="sn-v2-item" data-testid={`parser-status-${p.id}`}>
              <div className="sn-v2-item-head">
                <strong>{p.display_name}</strong>
                <span className={`sn-v2-pill${p.available ? " is-ok" : ""}`}>
                  {p.available ? "可用" : "未配置/未安装"}
                </span>
              </div>
              <p className="sn-v2-desc">{p.status_message}</p>
            </li>
          ))}
        </ul>
        </details>

        <div className="sn-v2-form">
          <label className="sn-v2-field">
            <span>PDF 首选解析引擎</span>
            <Choice
              value={pdfParser}
              onChange={(e) => {
                const val = e.target.value as PdfParserChoice
                setPdfParser(val)
                void persistSettings({ pdf_parser: val })
              }}
              data-testid="pdf-parser-select"
            >
              <option value="builtin">内置轻量解析（pypdf · 零依赖）</option>
              <option value="mineru" disabled={personalMode && !mineruCloudReady}>MinerU（复杂公式/双栏/表格专攻）</option>
              <option value="markitdown" disabled={personalMode}>MarkItDown（可选插件）</option>
              <option value="docling" disabled={personalMode && !doclingCloudReady}>Docling（结构化版面/表格）</option>
            </Choice>
          </label>

          <label className="sn-v2-field">
            <span>Office（DOCX / PPTX）首选解析引擎</span>
            <Choice
              value={officeParser}
              onChange={(e) => {
                const val = e.target.value as OfficeParserChoice
                setOfficeParser(val)
                void persistSettings({ office_parser: val })
              }}
              data-testid="office-parser-select"
            >
              <option value="builtin">内置原生 OOXML 解析</option>
              <option value="mineru" disabled={mineruMode === "local_cli" || (personalMode && !mineruCloudReady)}>MinerU（限云端）</option>
              <option value="markitdown" disabled={personalMode}>MarkItDown（可选插件）</option>
              <option value="docling" disabled={personalMode && !doclingCloudReady}>Docling（结构化版面）</option>
            </Choice>
          </label>

          <label className="sn-v2-field">
            <span>独立图片（PNG / JPG / WEBP）首选解析引擎</span>
            <Choice
              value={imageParser}
              onChange={(e) => {
                const val = e.target.value as ImageParserChoice
                setImageParser(val)
                void persistSettings({ image_parser: val })
              }}
              data-testid="image-parser-select"
            >
              <option value="vision_or_ocr">视觉模型槽位优先（降级本机 OCR）</option>
              <option value="mineru" disabled={mineruMode === "local_cli" || (personalMode && !mineruCloudReady)}>MinerU（限云端）</option>
              <option value="local_ocr">本机 OCR（不可用时仅记录元数据）</option>
            </Choice>
          </label>

          <label className="sn-v2-check">
            <input
              type="checkbox"
              checked={fallbackToBuiltin}
              onChange={(e) => {
                const checked = e.target.checked
                setFallbackToBuiltin(checked)
                void persistSettings({ fallback_to_builtin: checked })
              }}
            />
            <span>外部解析引擎不可用或超时时自动回退到内置解析器</span>
          </label>
        </div>
      </section>

      {!personalMode && <section className="sn-v2-section" data-testid="parser-credentials-section">
        <h4>🔬 MinerU 与 Docling 外部引擎凭据</h4>
        <div className="sn-v2-form">
          <label className="sn-v2-field">
            <span>MinerU 运行模式</span>
            <Choice
              value={mineruMode}
              onChange={(e) => {
                const val = e.target.value as MinerUMode
                setMineruMode(val)
                void persistSettings({ mineru_mode: val })
              }}
            >
              <option value="cloud_api">云端 API（推荐，无需本机 GPU）</option>
              <option value="local_cli">本机 CLI（仅 PDF）</option>
            </Choice>
          </label>
          {incompatibleMineru && <p role="alert">本机 MinerU 仅支持 PDF，请改选 Office 或图片引擎。</p>}
          {mineruSelected && mineruMode === "cloud_api" && (
            <p className="sn-v2-desc">
              新建或重建索引会将所选格式上传至 MinerU。大 PDF 在本机分段后上传，阅读和引用仍使用原件。
              {!overview?.settings.has_mineru_token && !mineruTokenInput.trim() && " 尚未配置 Token。"}
            </p>
          )}

          {mineruMode === "cloud_api" && (
            <>
              <label className="sn-v2-field">
                <span>MinerU API Base URL</span>
                <input
                  type="url"
                  value={mineruApiBase}
                  onChange={(e) => setMineruApiBase(e.target.value)}
                  onBlur={() => {
                    if (overview && mineruApiBase.trim() !== overview.settings.mineru_api_base) {
                      void persistSettings({ mineru_api_base: mineruApiBase })
                    }
                  }}
                />
              </label>
              <label className="sn-v2-field">
                <span>MinerU API Token（加密保存）</span>
                <SecretPasswordInput
                  value={mineruTokenInput}
                  onChange={(e) => setMineruTokenInput(e.target.value)}
                  placeholder={
                    overview?.settings.has_mineru_token
                      ? `当前已保存：${overview.settings.mineru_token_masked}`
                      : "前往 mineru.net 申请后粘贴"
                  }
                  data-testid="mineru-token-input"
                />
              </label>
            </>
          )}

          <label className="sn-v2-field">
            <span>Docling Serve URL（可选，适合自托管容器）</span>
            <input
              type="url"
              value={doclingUrl}
              onChange={(e) => setDoclingUrl(e.target.value)}
              onBlur={() => {
                if (overview && doclingUrl.trim() !== overview.settings.docling_serve_url) {
                  void persistSettings({ docling_serve_url: doclingUrl })
                }
              }}
              placeholder="例如：http://127.0.0.1:5001"
            />
          </label>
        </div>
      </section>}

      <section className="sn-v2-section">
        <h4>如何找资料</h4>
        <p className="sn-v2-desc">推荐自动。混合检索结合关键词与语义，PageIndex 适合结构清楚的长文。切换向量模型不会自动重建旧索引，请在来源菜单手动重索引。</p>
        <p className="sn-v2-desc">{emb?.local_enabled ? "本机 BGE 首次使用可能下载权重，离线缺少权重将影响语义检索。" : "当前环境未启用本机向量，语义检索能力受限。"}</p>
        <div className="sn-v2-form">
          <label className="sn-v2-field">
            <span>默认资料检索策略</span>
            <Choice
              value={retrievalStrategy}
              onChange={(e) => {
                const val = e.target.value as RetrievalStrategyChoice
                setRetrievalStrategy(val)
                void persistSettings({ retrieval_strategy: val })
              }}
              data-testid="retrieval-strategy-select"
            >
              <option value="auto">自动</option>
              <option value="hybrid">混合检索</option>
              <option value="pageindex">PageIndex 目录树精读</option>
            </Choice>
          </label>

          <label className="sn-v2-field">
            <span>用哪个向量模型（Embedding）</span>
            <Choice
              value={embeddingBackend}
              onChange={(e) => {
                const val = e.target.value as EmbeddingBackendChoice
                if (val === "provider_slot" && (!emb?.cloud_slot_ready || !window.confirm(
                  "导入或重索引的资料文本与检索问题将发给向量厂商，可能产生费用。确认启用云端向量？"
                ))) return
                setEmbeddingBackend(val)
                void persistSettings({ embedding_backend: val })
              }}
              aria-describedby="embedding-provider-disclosure"
              data-testid="embedding-backend-select"
            >
              <option value="local_onnx">
                本机离线 ONNX（{emb?.local_model ?? "BAAI/bge-small-zh-v1.5"} · 零费用）
              </option>
              <option disabled={!emb?.cloud_slot_ready} value="provider_slot">
                云端向量槽位（
                {emb?.cloud_slot_ready
                  ? `${emb.cloud_provider_name} / ${emb.cloud_model_id}`
                  : "未绑定"}
                ）
              </option>
            </Choice>
          </label>

          <p id="embedding-provider-disclosure" className="sn-v2-desc">
            启用云端向量后，系统会把导入或重索引时提取的资料文本，以及检索问题，发给配置的向量厂商，可能产生费用。请先在模型与厂商中绑定可用向量槽。
          </p>

          <div className="sn-v2-actions">
            <button
              type="button"
              className="sn-v2-btn is-primary"
              disabled={saving || incompatibleMineru}
              data-testid="save-parser-settings-btn"
              onClick={() => void handleSave()}
            >
              {saving ? "保存中…" : "保存解析与检索设置"}
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}
