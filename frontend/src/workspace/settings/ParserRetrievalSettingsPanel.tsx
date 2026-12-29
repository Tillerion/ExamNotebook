import { isPersonalCloud } from "../../cloud/client"
import { useCallback, useEffect, useState } from "react"
import {
  SelectDropdown,
  SettingRow,
  SettingSection,
  SettingSwitch,
  type SelectDropdownOption,
} from "../components"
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

  const pdfOptions: SelectDropdownOption<PdfParserChoice>[] = [
    { value: "builtin", label: "内置轻量解析（pypdf）", tag: "推荐", description: "零依赖，适合常规文本 PDF" },
    { value: "mineru", label: "MinerU（公式/双栏/表格专攻）", description: "云端需 Token 并上传原件", disabled: personalMode && !mineruCloudReady },
    { value: "markitdown", label: "MarkItDown（可选插件）", disabled: personalMode },
    { value: "docling", label: "Docling（结构化版面/表格）", disabled: personalMode && !doclingCloudReady },
  ]
  const officeOptions: SelectDropdownOption<OfficeParserChoice>[] = [
    { value: "builtin", label: "内置原生 OOXML 解析", tag: "推荐" },
    { value: "mineru", label: "MinerU（限云端）", disabled: mineruMode === "local_cli" || (personalMode && !mineruCloudReady) },
    { value: "markitdown", label: "MarkItDown（可选插件）", disabled: personalMode },
    { value: "docling", label: "Docling（结构化版面）", disabled: personalMode && !doclingCloudReady },
  ]
  const imageOptions: SelectDropdownOption<ImageParserChoice>[] = [
    { value: "vision_or_ocr", label: "视觉模型槽位优先（降级本机 OCR）", description: "云端视觉会发送图片" },
    { value: "mineru", label: "MinerU（限云端）", disabled: mineruMode === "local_cli" || (personalMode && !mineruCloudReady) },
    { value: "local_ocr", label: "本机 OCR（仅本机处理）", description: "不可用时仅记录元数据" },
  ]
  const mineruModeOptions: SelectDropdownOption<MinerUMode>[] = [
    { value: "cloud_api", label: "云端 API（推荐，无需本机 GPU）" },
    { value: "local_cli", label: "本机 CLI（仅 PDF）" },
  ]
  const retrievalOptions: SelectDropdownOption<RetrievalStrategyChoice>[] = [
    { value: "auto", label: "自动", tag: "推荐", description: "按文档结构自动选择检索模式" },
    { value: "hybrid", label: "混合检索", description: "结合关键词与语义向量" },
    { value: "pageindex", label: "PageIndex 目录树精读", description: "适合结构清晰的长文" },
  ]
  const embeddingOptions: SelectDropdownOption<EmbeddingBackendChoice>[] = [
    {
      value: "local_onnx",
      label: `本机离线 ONNX（${emb?.local_model ?? "BAAI/bge-small-zh-v1.5"}）`,
      tag: "零费用",
    },
    {
      value: "provider_slot",
      label: emb?.cloud_slot_ready
        ? `云端向量槽位（${emb.cloud_provider_name} / ${emb.cloud_model_id}）`
        : "云端向量槽位（未绑定）",
      disabled: !emb?.cloud_slot_ready,
    },
  ]

  return (
    <div className="sn-v2-panel sn-setting-page" data-testid="parser-retrieval-settings-panel">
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

      <SettingSection
        title="解析引擎"
        description="普通文件推荐内置；扫描件、双栏或公式可选 MinerU（云端上传原件），限本机请选本机 OCR"
      >
        <details className="sn-v2-details">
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

        <SettingRow
          stackMobile
          title="PDF 首选解析引擎"
          description="扫描件、公式与双栏推荐 MinerU"
          control={
            <SelectDropdown<PdfParserChoice>
              ariaLabel="PDF 首选解析引擎"
              triggerTestId="pdf-parser-select"
              width="wide"
              options={pdfOptions}
              value={pdfParser}
              onChange={(val) => {
                setPdfParser(val)
                void persistSettings({ pdf_parser: val })
              }}
            />
          }
        />

        <SettingRow
          stackMobile
          title="Office 首选解析引擎"
          description="用于 DOCX 与 PPTX 文档导入"
          control={
            <SelectDropdown<OfficeParserChoice>
              ariaLabel="Office（DOCX / PPTX）首选解析引擎"
              triggerTestId="office-parser-select"
              width="wide"
              options={officeOptions}
              value={officeParser}
              onChange={(val) => {
                setOfficeParser(val)
                void persistSettings({ office_parser: val })
              }}
            />
          }
        />

        <SettingRow
          stackMobile
          title="独立图片首选解析引擎"
          description="PNG / JPG / WEBP 识图与文字提取"
          control={
            <SelectDropdown<ImageParserChoice>
              ariaLabel="独立图片（PNG / JPG / WEBP）首选解析引擎"
              triggerTestId="image-parser-select"
              width="wide"
              options={imageOptions}
              value={imageParser}
              onChange={(val) => {
                setImageParser(val)
                void persistSettings({ image_parser: val })
              }}
            />
          }
        />

        <SettingRow
          asLabel
          noBorder
          title="外部解析异常自动回退内置"
          description="外部引擎不可用或超时时保障正常导入"
          control={
            <SettingSwitch
              testId="parser-fallback-switch"
              checked={fallbackToBuiltin}
              onChange={(e) => {
                const checked = e.target.checked
                setFallbackToBuiltin(checked)
                void persistSettings({ fallback_to_builtin: checked })
              }}
            />
          }
        />
      </SettingSection>

      {!personalMode && (
        <SettingSection
          title="MinerU 与 Docling 外部引擎凭据"
          description="云端 Token 与自托管服务地址均仅存于本机"
          testId="parser-credentials-section"
        >
          <SettingRow
            stackMobile
            title="MinerU 运行模式"
            description="本机 CLI 仅适用 PDF；云端需配置 Token"
            control={
              <SelectDropdown<MinerUMode>
                ariaLabel="MinerU 运行模式"
                triggerTestId="mineru-mode-select"
                width="wide"
                options={mineruModeOptions}
                value={mineruMode}
                onChange={(val) => {
                  setMineruMode(val)
                  void persistSettings({ mineru_mode: val })
                }}
              />
            }
          />
          {incompatibleMineru && (
            <p className="sn-v2-banner is-error" role="alert">
              本机 MinerU 仅支持 PDF，请改选 Office 或图片引擎。
            </p>
          )}
          {mineruSelected && mineruMode === "cloud_api" && (
            <p className="sn-v2-desc" style={{ padding: "6px 0" }}>
              新建或重建索引会将所选格式上传至 MinerU。大 PDF 在本机分段后上传，阅读和引用仍使用原件。
              {!overview?.settings.has_mineru_token && !mineruTokenInput.trim() && " 尚未配置 Token。"}
            </p>
          )}

          {mineruMode === "cloud_api" && (
            <>
              <SettingRow
                stackMobile
                title="MinerU API Base URL"
                description="默认使用官方 v4 接口地址"
                control={
                  <input
                    className="sn-v2-inline-input"
                    type="url"
                    aria-label="MinerU API Base URL"
                    value={mineruApiBase}
                    onChange={(e) => setMineruApiBase(e.target.value)}
                    onBlur={() => {
                      if (overview && mineruApiBase.trim() !== overview.settings.mineru_api_base) {
                        void persistSettings({ mineru_api_base: mineruApiBase })
                      }
                    }}
                  />
                }
              />
              <SettingRow
                stackMobile
                title="MinerU API Token"
                description="本机加密保存，留空保持现有凭据"
                control={
                  <div className="sn-v2-inline-ctrl">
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
                  </div>
                }
              />
            </>
          )}

          <SettingRow
            stackMobile
            noBorder
            title="Docling Serve URL"
            description="可选，适合自托管容器解析服务"
            control={
              <input
                className="sn-v2-inline-input"
                type="url"
                aria-label="Docling Serve URL"
                value={doclingUrl}
                onChange={(e) => setDoclingUrl(e.target.value)}
                onBlur={() => {
                  if (overview && doclingUrl.trim() !== overview.settings.docling_serve_url) {
                    void persistSettings({ docling_serve_url: doclingUrl })
                  }
                }}
                placeholder="例如：http://127.0.0.1:5001"
              />
            }
          />
        </SettingSection>
      )}

      <SettingSection
        title="资料检索与向量"
        description={
          emb?.local_enabled
            ? "切换向量模型不会自动重建旧索引，请在来源菜单手动重索引；首次使用本机 BGE 可能下载权重"
            : "当前环境未启用本机向量，语义检索能力受限；切换向量后需手动重索引"
        }
      >
        <SettingRow
          stackMobile
          title="默认资料检索策略"
          description="混合检索兼顾字面与语义，长文可选目录树"
          control={
            <SelectDropdown<RetrievalStrategyChoice>
              ariaLabel="默认资料检索策略"
              triggerTestId="retrieval-strategy-select"
              width="wide"
              options={retrievalOptions}
              value={retrievalStrategy}
              onChange={(val) => {
                setRetrievalStrategy(val)
                void persistSettings({ retrieval_strategy: val })
              }}
            />
          }
        />

        <SettingRow
          stackMobile
          noBorder
          title="向量模型（Embedding）"
          description="云端向量会发送提取文本与查询词并可能计费"
          control={
            <SelectDropdown<EmbeddingBackendChoice>
              ariaLabel="用哪个向量模型（Embedding）"
              ariaDescribedBy="embedding-provider-disclosure"
              triggerTestId="embedding-backend-select"
              width="wide"
              options={embeddingOptions}
              value={embeddingBackend}
              onChange={(val) => {
                if (
                  val === "provider_slot" &&
                  (!emb?.cloud_slot_ready ||
                    !window.confirm(
                      "导入或重索引的资料文本与检索问题将发给向量厂商，可能产生费用。确认启用云端向量？",
                    ))
                ) {
                  return
                }
                setEmbeddingBackend(val)
                void persistSettings({ embedding_backend: val })
              }}
            />
          }
        />

        <p id="embedding-provider-disclosure" className="sn-v2-desc" style={{ paddingTop: 2 }}>
          启用云端向量后，系统会把导入或重索引时提取的资料文本，以及检索问题，发给配置的向量厂商，可能产生费用。请先在模型与厂商中绑定可用向量槽。
        </p>

        <div className="sn-v2-actions" style={{ marginTop: 12 }}>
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
      </SettingSection>
    </div>
  )
}
