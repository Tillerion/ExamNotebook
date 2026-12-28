<div align="center">

<img src="docs/screenshots/logo.svg" width="84" height="84" alt="ExamNotebook Logo" />

<h1>ExamNotebook</h1>

<p><strong>本地优先的 AI 课程学习与备考工作台</strong></p>
<p>按课程组织讲义、笔记、防幻觉问答、精讲教材、验算模拟卷、错题本与 FSRS 闪卡，<br />内置 Pandas 学情分析，并与本地 Obsidian 知识库零插件双向融合。</p>

<p>
  <a href="https://github.com/Tillerion/ExamNotebook/releases/tag/v1.1.0">
    <img src="https://img.shields.io/badge/Release-v1.1.0-0f5f53?style=flat-square" alt="Release v1.1.0" />
  </a>
  <a href="https://github.com/Tillerion/ExamNotebook/releases">
    <img src="https://img.shields.io/badge/Platform-Windows%20x64%20%2B%20Android%20APK-1d7a6c?style=flat-square" alt="Windows x64 + Android APK" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Apache%202.0-2b6cb0?style=flat-square" alt="License Apache 2.0" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/UI-React%20%2B%20.NET%2010-18322f?style=flat-square" alt="React + .NET 10" />
</p>

<p>
  <strong>简体中文</strong>
  &nbsp;|&nbsp;
  <a href="README.en.md">English</a>
</p>

<p>
  <strong><a href="https://github.com/Tillerion/ExamNotebook/releases">⬇ 下载 v1.1.0 桌面便携版与 v1.0.0 安卓 APK</a></strong>
  &nbsp;·&nbsp;
  <a href="#核心功能一览">核心功能一览</a>
  &nbsp;·&nbsp;
  <a href="#用手机或平板连接电脑">多端同步与安卓离线</a>
  &nbsp;·&nbsp;
  <a href="#快速上手">快速上手</a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md">更新日志</a>
  &nbsp;·&nbsp;
  <a href="快速开始.html">离线新手指南</a>
</p>

<br />

<img src="docs/screenshots/01-hero-workbench.png" alt="ExamNotebook 松青三栏学习工作台全景" width="100%" />

</div>

---

## 为什么做 ExamNotebook？

面对一门需要吃透的大学课程、资格考试或专业书目，通用聊天框往往越问越乱。ExamNotebook 围绕**「资料可溯源、练习可验算、数据全归你」**重新设计了桌面学习体验：

| 常见学习痛点 | ExamNotebook 的解法 |
| :--- | :--- |
| **讲义散落各处，AI 回答容易“一本正经地胡说”** | 按课程独立管理原件与索引，支持「仅限资料 / 智能混合 / 自由问答」三模式；回答附带可点击的页码、行号、幻灯片与原图引用，一键回跳原文核验。 |
| **刷题看书割裂，考前不知薄弱点在哪** | 在同一工作台内将课件直接转化为**书本化精讲教材**、**经数学/代码沙箱验算的模拟卷**、**交互导图**、**错题本**与 **FSRS 记忆闪卡**，并用 Pandas 学情看板精准定位薄弱知识点。 |
| **资料锁在云端平台，换工具就前功尽弃** | 所有讲义、笔记、对话与学习记录默认保存在本机 SQLite 与可读文件目录；零插件直连本地 **Obsidian** 笔记库，自带任意主流云端 API 或 Ollama 本地模型。 |

---

## 核心功能一览

### 1. 书本化交互精讲教材
告别千篇一律的长篇聊天记录——把零散 PPT、PDF 与课堂笔记编排成具有实体书质感的章节精讲教材。内置思源宋体排版、多档护眼纸色与单双页翻阅，自然融合公式推导、分步例题、章末即时轻测与 Typst 出版级 PDF 讲义导出。

<p align="center">
  <img src="docs/screenshots/03-interactive-book.png" alt="书本化交互精讲教材" width="96%" />
</p>

### 2. Forge 9 类学习工坊与多级验算
从右栏一键将课程资料加工为 **9 类学习成果**：**精讲教材**、**模拟试卷**、**随堂测验**、**FSRS 记忆卡**、**精选 PDF 报告**、**思维导图**、**16:9 教学 PPT**、**双人音频概览**与**交互式学习网页**。针对理科与编程命题，支持先预览命题蓝图，再调用本地 `SymPy` 数学验算、隔离 Python / Pandas / SQL 沙箱实跑校验与独立 AI 审题纠偏，并可随时输入指令微调卷面结构与留白。

<p align="center">
  <img src="docs/screenshots/04-forge-exam-and-mindmap.png" alt="Forge 模拟试卷与微调工坊" width="96%" />
</p>

### 3. 错题本闭环与 FSRS 记忆闪卡
做错的题目自动沉淀至课程错题本，支持错因标签（公式误用、条件误读、边界遗漏等）、一键跳转原文页码、单题重练与追问 AI；搭配基于 **FSRS 间隔重复算法** 的问答与挖空闪卡盒，每天只需打开「今日复习」即可高效巩固长时记忆。

<p align="center">
  <img src="docs/screenshots/05-mistakes-and-fsrs.png" alt="错题本与 FSRS 记忆闭环" width="96%" />
</p>

### 4. Pandas 学情看板与薄弱点补强
内置 Pandas 学情分析引擎，持续追踪近 7 / 14 / 30 天的刷题正确率趋势、连续学习天数、错题留存与闪卡复习频次，自动生成薄弱知识点排行榜，点击「针对性刷题」即刻开启定向强化。

<p align="center">
  <img src="docs/screenshots/02-course-home-analytics.png" alt="Pandas 学情分析与薄弱点看板" width="96%" />
</p>

### 5. 多厂商模型中心、受控联网与 Obsidian 双向融合
- **自由接入模型生态**：统一管理 OpenAI、Anthropic、Google Gemini、DeepSeek、阿里云百炼、智谱、硅基流动、OpenRouter 以及 Ollama / LM Studio / vLLM 本机模型，按对话、推理、审题、视觉、向量与语音分槽位灵活编排。
- **按轮受控联网**：日常复习默认完全离线或仅查课程资料；需要查新论文或前沿数据时，再按轮手动开启联网检索并展示网页来源引用。
- **Obsidian 零插件直连**：直接挂载本机 Obsidian Vault 中的文件夹、`#标签` 或 MOC 笔记参与课程联合检索与 `[[双链]]` 扩召回；同时可将教材、试卷、错题总览（`.base`）、知识图谱（`.canvas`）与笔记增量沉淀回 Vault，完整保留手写批注区。

<p align="center">
  <img src="docs/screenshots/06-providers-web-obsidian.png" alt="多厂商模型中心与 Obsidian 集成" width="96%" />
</p>

### 6. 明暗双主题与沉浸式三栏工作台
支持浅色与深色双主题切换、多套主题强调色与自定义色板、`50%–200%` 无级缩放、左右/上下双栏分屏、原生 Mermaid 结构图与 KaTeX 数学公式渲染，长时间夜读同样舒适清晰。

<p align="center">
  <img src="docs/screenshots/07-dark-mode.png" alt="深色模式与 Mermaid 结构图渲染" width="96%" />
</p>

---

## 用手机或平板连接电脑

在 Windows 桌面版「设置 → 工作区与账号」热切换到个人联网，可选关闭窗口时最小化到托盘。电脑与手机加入同一 Tailscale 私人网络后，扫码用浏览器打开，或使用 **ExamNotebook Android 轻量客户端（APK）** 直接接入。[四步设置与排错](docs/PERSONAL_SYNC_GUIDE.md)

- **无 GMS 依赖的安卓轻量壳**：不依赖 Google Play 服务，支持**本地离线扫码**自动回填并核对电脑 HTTPS 网址；连接工作区后**自动隐藏原生顶栏**，沉浸铺满屏幕，切址与重置收拢至「设置 → 工作区与账号」。
- **系统锁屏 Keystore 免手编离线口令**：在安卓端下载「整课离线只读缓存」时，支持通过系统指纹、面容或锁屏密码配合 Android Keystore 托管离线课程密钥，无需反复输入 12 位离线口令（未设系统锁屏或浏览器端仍可使用独立口令模式）。
- **流式离线阅读与全格式双指缩放**：离线缓存采用流式分块进度与单文件 80 MiB 安全护栏，大文件自动安全跳过不卡顿；手机和平板支持对 PDF、Markdown、Office 讲义与表格进行纯内容平滑双指缩放。
- **远程访问密码**：只保护远程登录。忘记时可在电脑同一设置页免旧密码重置，原资料保留，其他设备要重新登录。退出、切换或重置前先同步未提交的修改。
- **离线刷卡/记笔记暂存包**：支持断网刷待练卡或改笔记，联网后手动同步回电脑。忘记独立口令可清除暂存包并重设，未同步的修改会丢失；与「整课离线只读缓存」的清理互不影响。

## 快速上手

### 方式一：下载 Windows 绿色便携版（推荐）

> [!NOTE]
> Windows 便携版无需安装 Python 或 Node.js，使用 Windows 10/11 的 WebView2 运行时。

1. 前往 **[GitHub Releases](https://github.com/Tillerion/ExamNotebook/releases)** 下载 Windows x64 便携压缩包（建议顺手核对同页的 `SHA256SUMS.txt`）。
2. 将压缩包解压到任意非系统只读目录（例如 `D:\Apps\ExamNotebook`）。
3. 双击目录内的 **`ExamNotebook.exe`** 即可无黑框启动桌面端。
4. 尚未配置 AI 密钥时，也可以立即**新建课程 → 拖入 PDF / Markdown / 课件 → 离线阅读与写笔记**；需要 AI 问答或出题时，点击右上角「设置 → 模型与厂商」填入任意模型 API 或连接本机 Ollama 即可。

- **升级不丢数据**：所有课程原件、笔记与学习记录默认保存在独立的本机目录 `%LOCALAPPDATA%\ExamNotebook\workspace`（可在「设置 → 存储与数据」中随时迁移至其他磁盘）。后续升级新版本时，直接替换程序目录即可，个人数据完好保留。
- **离线图文指引**：下载后也可直接双击打开仓库内的 [离线快速开始指南（快速开始.html）](快速开始.html)。

---

### 方式二：从源码运行 / 桌面构建 / 进阶配置

<details>
<summary><strong>展开开发者指南（一键启动脚本、手动运行、便携包构建、安全出站与自动化测试）</strong></summary>

#### 1. 浏览器版一键启动（Windows）

克隆仓库后，直接双击根目录的 [`启动 ExamNotebook.cmd`](启动%20ExamNotebook.cmd)。脚本会自动准备 Python 3.12 `.venv`、同步依赖、按需构建前端，并在服务就绪后自动打开默认浏览器（默认监听 `http://127.0.0.1:8146`，占用时自动顺延至 `8148–8155`）。

#### 2. 手动启动开发环境（Windows / Linux）

需要 Python 3.12+（推荐 `uv`）与 Node.js 20+：

```powershell
uv venv --python 3.12 --managed-python .venv
uv pip sync --python .venv/Scripts/python.exe backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8146 --no-access-log
```

浏览器访问 `http://127.0.0.1:8146` 即可使用。若想离线试用阅读与定位，可导入仓库内置的 [五页试读样例 PDF](docs/fixtures/phase1-reading-sample.pdf)。

#### 3. 构建 Windows x64 独立便携版

需要额外安装 [.NET 10 SDK](https://dotnet.microsoft.com/) 与 WebView2 Evergreen 运行时：

```powershell
uv python install 3.12.14
uv venv --python 3.12.14 --managed-python .venv
uv pip sync --python .venv/Scripts/python.exe backend/requirements.txt
npm.cmd --prefix frontend ci
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build_desktop_portable.ps1
```

脚本会自动编译前端、发布自包含 `.NET 10` 桌面外壳、装配便携 Python/Node 运行时并完成随包完整性自检，产物输出至 `dist\ExamNotebook-<时间戳>`（支持 `-OutputDir`、`-SkipFrontend`、`-NugetSource` 参数）。

#### 4. 常用环境变量与安全出站模式

Windows 源码版可在欢迎向导的 AI 步骤选择「使用 Codex / ChatGPT 订阅」，也可从「设置 → 模型与厂商 → 智能体与订阅」登录。请在同一台电脑的系统浏览器完成官方授权。若浏览器拦截弹窗，可点「重新打开授权页」或复制临时链接到本机浏览器，不要分享链接。回到工作台检查订阅模型数。没有可用 API 时可直接在对话和 Forge 使用，已有模型分工仍保留。换号前先确认退出本机登录。可用性取决于 OpenAI 为账号授予的权限与模型目录。

| 环境变量 | 说明 |
| :--- | :--- |
| `EXAMNOTEBOOK_DATA_DIR` / `EXAMNOTEBOOK_CONFIG_DIR` | 自定义工作区数据目录与配置密钥目录（支持多环境隔离）。 |
| `EXAMNOTEBOOK_WORKSPACE_RESPONSES=0` | 关闭工作区订阅登录和调用。未设置时自动识别本机有效授权。 |
| `EXAMNOTEBOOK_MAX_UPLOAD_MIB` | 单文件导入体积上限（默认 `1024` MiB，设为 `0` 不限固定字节上限）。 |
| `EXAMNOTEBOOK_SOFFICE` | 显式指定本机 LibreOffice `soffice.com` 路径，用于 DOC/DOCX/PPT/PPTX 分页预览。 |
| `EXAMNOTEBOOK_TESSERACT_PATH` / `EXAMNOTEBOOK_TESSERACT_LANG` | 自定义图片 OCR 可执行路径与语言包（默认 `chi_sim+eng`，Windows 默认优先使用系统本机 OCR）。 |
| `EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY=1` | 启用严格公网出站模式：仅允许连接已校验的公网 HTTPS 接口，自动禁用本机 CLI 适配器与非受控回环转发。 |

#### 5. 命令行学情导出与自动化测试

所有测试均使用隔离临时数据库与临时端口，不会影响本机个人工作区：

```powershell
# 导出当前活跃课程的 Pandas 学情报告
.\.venv\Scripts\python.exe -X utf8 scripts/analyze_learning.py

# 运行后端单元测试、前端类型构建与单元测试、Playwright 端到端测试
.\.venv\Scripts\python.exe -m pytest -q backend/tests
npm --prefix frontend run build
npm --prefix frontend test
Push-Location frontend
npx playwright install chromium --only-shell
npm run test:e2e
Pop-Location
```

</details>

---

## 支持格式与模型生态

### 资料解析与阅读格式

| 资料类别 | 支持格式 | 阅读与检索能力 |
| :--- | :--- | :--- |
| **文档与电子书** | `PDF`、`MD`、`TXT`、`HTML`、`EPUB`、`DOC`、`DOCX`、`ODT`、`RTF` | 纵向连续滚动、物理页码定位、跨刷新续读、内置解析 / MinerU（大 PDF 自动分段续传）/ Docling |
| **演示文稿** | `PPT`、`PPTX`、`PPS`、`PPSX`、`ODP` | 静态分页预览（依赖本机 LibreOffice）、按页定位与内嵌原图引用回跳 |
| **电子表格** | `XLS`、`XLSX`、`ODS`、`CSV`、`TSV` | 按工作表只读查看与表格内容检索 |
| **图片与扫描件** | `PNG`、`JPG`、`WebP`、`BMP`、`GIF`、`JP2` | 无级缩放、适应窗口、Windows 本机 OCR / Tesseract / 视觉模型识图 |

### 模型与服务生态

| 类别 | 支持接入方式 |
| :--- | :--- |
| **国际主流厂商** | OpenAI、Anthropic Claude、Google Gemini、xAI Grok、Mistral、Groq、Perplexity、OpenRouter、Together、Fireworks |
| **国内主流平台** | DeepSeek、阿里云百炼（通义千问）、智谱 GLM、月之暗面 Kimi、火山引擎、MiniMax、硅基流动、百川、零一万物 |
| **本地私有部署** | Ollama、LM Studio、vLLM 及任意 OpenAI 兼容端点；支持本机 BGE ONNX 离线语义检索与 PageIndex 目录树精读 |
| **文档解析与语音** | 内置解析器、MinerU（本机 CLI / 云端分段）、Docling、MarkItDown、多厂商 TTS 与免费在线配音 |

---

## 本地优先与隐私说明

- **默认回环监听**：桌面端与本地服务仅监听 `127.0.0.1`，不向局域网或公网暴露端口，无需注册账号即可完全离线阅读与记笔记。
- **透明的数据边界**：在「自由问答」或离线阅读下不会外发任何课程资料；开启「仅限资料 / 智能混合」问答时，仅将当前勾选的资料片段与对话上下文发送至你自己配置的模型服务商。
- **密钥与工作区分离**：API 密钥使用本机主密钥（`master.key`）加密保存在配置目录中，与工作区目录独立管理；迁移或备份课程文件夹时不会把明文密钥带出本机。

---

## 开源许可与致谢

- 本项目基于 **[Apache 2.0](LICENSE)** 开源（`Copyright (c) 2026 Skrch`）。
- 本项目使用了 React、FastAPI、KaTeX、Mermaid、Typst、PDF.js、Noto Sans/Serif SC（OFL-1.1）等优秀开源组件与字体，完整清单与许可说明详见 **[第三方组件与致谢（docs/THIRD_PARTY.md）](docs/THIRD_PARTY.md)**。
