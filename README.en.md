<div align="center">

<img src="docs/screenshots/logo.svg" width="84" height="84" alt="ExamNotebook Logo" />

<h1>ExamNotebook</h1>

<p><strong>Local-First AI Study & Exam Preparation Workbench</strong></p>
<p>Organize course handouts, notes, grounded Q&A, interactive study books, verified mock exams,<br />mistake logs, and FSRS flashcards — with built-in Pandas learning analytics and plugin-free Obsidian sync.</p>

<p>
  <a href="https://github.com/Tillerion/ExamNotebook/releases/tag/v0.9.0-pre">
    <img src="https://img.shields.io/badge/Release-v0.9.0--pre-0f5f53?style=flat-square" alt="Pre-release v0.9.0-pre" />
  </a>
  <a href="https://github.com/Tillerion/ExamNotebook/releases/tag/v0.9.0-pre">
    <img src="https://img.shields.io/badge/Platform-Windows%20x64%20Portable-1d7a6c?style=flat-square" alt="Windows x64 Portable" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-2b6cb0?style=flat-square" alt="License MIT" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/UI-React%20%2B%20.NET%2010-18322f?style=flat-square" alt="React + .NET 10" />
</p>

<p>
  <a href="README.md">简体中文</a>
  &nbsp;|&nbsp;
  <strong>English</strong>
</p>

<p>
  <strong><a href="https://github.com/Tillerion/ExamNotebook/releases/tag/v0.9.0-pre">⬇ Download Windows Portable (.exe)</a></strong>
  &nbsp;·&nbsp;
  <a href="#feature-highlights">Feature Highlights</a>
  &nbsp;·&nbsp;
  <a href="#quick-start">Quick Start</a>
  &nbsp;·&nbsp;
  <a href="快速开始.html">Offline Guide (ZH)</a>
</p>

<br />

<img src="docs/screenshots/01-hero-workbench.png" alt="ExamNotebook Three-Column Study Workbench" width="100%" />

</div>

---

## Why ExamNotebook?

Generic chat windows quickly lose structure when you are trying to master a university course, certification, or technical textbook. ExamNotebook is designed around three principles: **verifiable sources, checked practice, and full local ownership**.

| Everyday Study Friction | How ExamNotebook Solves It |
| :--- | :--- |
| **Handouts scattered everywhere, and AI hallucinations are hard to catch** | Keeps originals and search indexes neatly isolated per course with **Sources-Only / Hybrid / Free** Q&A modes. Every claim attaches clickable citations that jump straight back to the exact PDF page, text line, slide, or embedded figure. |
| **Reading and practice live in disconnected apps with no feedback loop** | Turns your course files directly into **interactive study books**, **math & code verified mock exams**, **mind maps**, **mistake notebooks**, and **FSRS flashcards** — backed by Pandas analytics that pinpoint your weakest topics. |
| **Notes trapped in cloud silos with opaque pricing** | Persists every course, note, chat, and progress record locally in SQLite and readable files. Connects natively to your local **Obsidian** vault without plugins, and lets you bring any cloud API or local Ollama model. |

---

## Feature Highlights

### 1. Interactive Study Books
Move beyond endless chat transcripts. Compile slides, PDFs, and lecture notes into chapter-based study books featuring serif publication typography, eye-friendly paper palettes, single/two-page reading, worked examples, end-of-chapter check-in quizzes, and publication-grade Typst PDF export.

<p align="center">
  <img src="docs/screenshots/03-interactive-book.png" alt="Interactive Study Book Reader" width="96%" />
</p>

### 2. Forge Content Studio & Multi-Stage Exam Verification
Transform course materials from the right-hand Forge rail into **standard mock exams**, **interactive quizzes**, **mind maps**, **sandboxed interactive study pages**, **curated PDF reports**, **16:9 lecture slides**, and **duo-host audio podcasts**. For STEM and programming exams, preview the question blueprint first, verify solutions automatically via local `SymPy` symbolic math and isolated Python/Pandas/SQL sandboxes, run an independent AI blind critic check, and refine papers conversationally.

<p align="center">
  <img src="docs/screenshots/04-forge-exam-and-mindmap.png" alt="Forge Mock Exam Studio and AI Refinement" width="96%" />
</p>

### 3. Mistake Notebook & FSRS Spaced-Repetition Flashcards
Missed questions flow straight into your course mistake book with structured error-reason tags, one-click jump back to source pages, single-question retries, and AI tutoring. Pair it with the **FSRS spaced-repetition** Q&A and cloze flashcard deck so daily reviews stay short and high-leverage.

<p align="center">
  <img src="docs/screenshots/05-mistakes-and-fsrs.png" alt="Mistake Book and FSRS Review Workflow" width="96%" />
</p>

### 4. Pandas Learning Analytics & Targeted Drills
Powered by an embedded Pandas analytics core, ExamNotebook tracks 7 / 14 / 30-day accuracy curves, study streaks, active mistakes, and flashcard review velocity — ranking weak knowledge points so you can launch targeted drills in one click.

<p align="center">
  <img src="docs/screenshots/02-course-home-analytics.png" alt="Pandas Learning Analytics Dashboard" width="96%" />
</p>

### 5. Multi-Provider Model Hub, Controlled Web Search & Obsidian Integration
- **Bring Your Own Models**: Manage OpenAI, Anthropic, Google Gemini, DeepSeek, Alibaba DashScope, Zhipu GLM, SiliconFlow, OpenRouter, and local Ollama / LM Studio / vLLM endpoints in one place, assigning dedicated slots for chat, reasoning, exam critique, vision, embeddings, and TTS.
- **Per-Turn Controlled Web Search**: Keep everyday revision grounded strictly in your course files; toggle web search manually on individual turns when you need fresh papers or external references, with full source citations.
- **Plugin-Free Obsidian Sync**: Mount local Obsidian vault folders, `#tags`, or MOC notes as live read-only course sources with `[[wikilink]]` expansion, and incrementally sync books, exams, mistake tables (`.base`), mind maps (`.canvas`), and notes back while preserving your manual annotations.

<p align="center">
  <img src="docs/screenshots/06-providers-web-obsidian.png" alt="Multi-Provider Hub and Obsidian Settings" width="96%" />
</p>

### 6. Light & Dark Themes in a Focused Desktop Shell
Switch effortlessly between calibrated light and dark palettes, custom accent colors, `50%–200%` interface zoom, horizontal/vertical split panes, and native KaTeX math & Mermaid diagram rendering for comfortable late-night study sessions.

<p align="center">
  <img src="docs/screenshots/07-dark-mode.png" alt="Dark Mode Workbench with Mermaid Diagram" width="96%" />
</p>

---

## Quick Start

### Option 1: Windows Portable Desktop App (Recommended)

> [!NOTE]
> **Pre-release `v0.9.0-pre`**: Self-contained and ready to run with zero Python or Node.js installation required (uses the built-in Windows 10/11 WebView2 runtime). Stable `v1.0` coming soon.

1. Download `ExamNotebook-v0.9.0-pre-win-x64-portable.zip` from **[GitHub Releases (v0.9.0-pre)](https://github.com/Tillerion/ExamNotebook/releases/tag/v0.9.0-pre)** (verify the checksum against `SHA256SUMS.txt` on the same page).
2. Extract the archive to any writable folder (for example, `D:\Apps\ExamNotebook`).
3. Double-click **`ExamNotebook.exe`** to launch the native window with no console popup.
4. You can **create a course, drop in PDFs/Markdown/slides, read, and take notes completely offline** right away. Whenever you want AI Q&A or Forge generation, open **Settings → Providers** in the top-right corner to add an API key or connect local Ollama.

- **Safe Upgrades**: Your courses, originals, notes, and progress live in an independent local directory (`%LOCALAPPDATA%\ExamNotebook\workspace`, movable anytime under **Settings → Storage**). Replacing the app folder on upgrade never touches your personal data.

---

### Option 2: Run from Source / Build Portable / Advanced Options

<details>
<summary><strong>Expand developer instructions (browser launcher, manual setup, portable build, egress controls & tests)</strong></summary>

#### 1. One-Click Browser Launcher (Windows)

After cloning the repository, double-click [`启动 ExamNotebook.cmd`](启动%20ExamNotebook.cmd). It prepares a Python 3.12 `.venv`, syncs dependencies, builds the frontend if needed, and opens your browser on `http://127.0.0.1:8146` (automatically falling back to `8148–8155` if busy).

#### 2. Manual Development Setup (Windows / Linux)

Requires Python 3.12+ (`uv` recommended) and Node.js 20+:

```powershell
uv venv --python 3.12 --managed-python .venv
uv pip sync --python .venv/Scripts/python.exe backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8146 --no-access-log
```

Open `http://127.0.0.1:8146` in your browser. To try offline reading and page navigation immediately, import the bundled [5-page sample PDF](docs/fixtures/phase1-reading-sample.pdf).

#### 3. Build Windows x64 Portable Package

Requires [.NET 10 SDK](https://dotnet.microsoft.com/) and the WebView2 Evergreen Runtime:

```powershell
uv python install 3.12.14
uv venv --python 3.12.14 --managed-python .venv
uv pip sync --python .venv/Scripts/python.exe backend/requirements.txt
npm.cmd --prefix frontend ci
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build_desktop_portable.ps1
```

The script builds the frontend, publishes the self-contained `.NET 10` desktop shell, bundles portable Python/Node runtimes, runs integrity self-checks, and outputs to `dist\ExamNotebook-<timestamp>` (supports `-OutputDir`, `-SkipFrontend`, and `-NugetSource`).

#### 4. Key Environment Variables & Egress Controls

| Environment Variable | Purpose |
| :--- | :--- |
| `EXAMNOTEBOOK_DATA_DIR` / `EXAMNOTEBOOK_CONFIG_DIR` | Override workspace data and encrypted config directories for isolated profiles. |
| `EXAMNOTEBOOK_MAX_UPLOAD_MIB` | Single-file import limit in MiB (default `1024`; set `0` to disable the fixed byte cap). |
| `EXAMNOTEBOOK_SOFFICE` | Explicit path to local LibreOffice `soffice.com` for DOC/DOCX/PPT/PPTX paginated previews. |
| `EXAMNOTEBOOK_TESSERACT_PATH` / `EXAMNOTEBOOK_TESSERACT_LANG` | Custom Tesseract OCR binary and language pack (default `chi_sim+eng`; Windows prefers native OCR by default). |
| `EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY=1` | Strict public-egress mode: restricts outbound model/parser/TTS calls to validated public HTTPS endpoints and disables local CLI adapters. |

#### 5. CLI Analytics Export & Automated Tests

All tests run against isolated temporary SQLite databases and ports without touching your personal workspace:

```powershell
# Export Pandas learning analytics report for the active course
.\.venv\Scripts\python.exe -X utf8 scripts/analyze_learning.py

# Backend unit tests, frontend build + Vitest, and Playwright E2E suite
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

## Supported Formats & Model Ecosystem

### Document & Study Material Formats

| Category | Supported Extensions | Reading & Indexing Highlights |
| :--- | :--- | :--- |
| **Documents & E-books** | `PDF`, `MD`, `TXT`, `HTML`, `EPUB`, `DOC`, `DOCX`, `ODT`, `RTF` | Continuous vertical scrolling, physical page jump, resume across refreshes, built-in parser / MinerU (auto-segmented large PDFs) / Docling |
| **Presentations** | `PPT`, `PPTX`, `PPS`, `PPSX`, `ODP` | Static slide previews (via local LibreOffice), slide citations, and embedded image inspection |
| **Spreadsheets** | `XLS`, `XLSX`, `ODS`, `CSV`, `TSV` | Read-only sheet browsing and structured text indexing |
| **Images & Scans** | `PNG`, `JPG`, `WebP`, `BMP`, `GIF`, `JP2` | Smooth zoom, fit-to-window, Windows native OCR / Tesseract / vision model extraction |

### AI Providers & Local Runtimes

| Category | Supported Integrations |
| :--- | :--- |
| **Global Providers** | OpenAI, Anthropic Claude, Google Gemini, xAI Grok, Mistral, Groq, Perplexity, OpenRouter, Together, Fireworks |
| **Regional & Open-Weight Hubs** | DeepSeek, Alibaba DashScope (Qwen), Zhipu GLM, Moonshot Kimi, Volcengine, MiniMax, SiliconFlow, Baichuan, Yi |
| **Local & Private Hosting** | Ollama, LM Studio, vLLM, and any OpenAI-compatible server; local BGE ONNX embeddings & PageIndex TOC retrieval |
| **Parsing & Audio** | Built-in extractors, MinerU (local CLI / cloud segmented), Docling, MarkItDown, multi-provider TTS |

---

## Local-First & Privacy

- **Loopback Only by Default**: Both the desktop app and local server bind exclusively to `127.0.0.1` — no account sign-up is required, and reading/note-taking works 100% offline.
- **Explicit Context Boundaries**: Offline reading and Free Q&A never send course files externally. Grounded modes transmit only the selected excerpts and active conversation context to the provider you explicitly configure.
- **Separated Credentials**: API keys are encrypted locally with `master.key` inside the config directory, decoupled from your workspace folder so sharing or backing up course files never leaks plaintext credentials.

---

## License & Acknowledgments

- Released under the **[MIT License](LICENSE)** (`Copyright (c) 2026 Skrch`).
- Built on top of React, FastAPI, KaTeX, Mermaid, Typst, PDF.js, Noto Sans/Serif SC (OFL-1.1), and other open-source projects listed in **[Third-Party Licenses & Credits (docs/THIRD_PARTY.md)](docs/THIRD_PARTY.md)**.
