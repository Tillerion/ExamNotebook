<div align="center">

<img src="docs/screenshots/logo.svg" width="84" height="84" alt="ExamNotebook Logo" />

<h1>ExamNotebook</h1>

<p><strong>Local-First AI Study & Exam Preparation Workbench</strong></p>
<p>Organize course handouts, notes, grounded Q&A, interactive study books, verified mock exams,<br />mistake logs, and FSRS flashcards — with built-in Pandas learning analytics and plugin-free Obsidian sync.</p>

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
  <a href="README.md">简体中文</a>
  &nbsp;|&nbsp;
  <strong>English</strong>
</p>

<p>
  <strong><a href="https://github.com/Tillerion/ExamNotebook/releases">⬇ Download Windows Portable v1.1.0 + Android APK v1.0.0</a></strong>
  &nbsp;·&nbsp;
  <a href="#feature-highlights">Feature Highlights</a>
  &nbsp;·&nbsp;
  <a href="#connect-a-phone-or-tablet">Mobile Sync & Offline</a>
  &nbsp;·&nbsp;
  <a href="#quick-start">Quick Start</a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md">Changelog</a>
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

### 2. Forge 9-Tool Content Studio & Multi-Stage Exam Verification
Transform course materials from the right-hand Forge rail into **9 study formats**: **interactive study books**, **standard mock exams**, **interactive quizzes**, **FSRS flashcards**, **curated PDF reports**, **mind maps**, **16:9 lecture slides**, **duo-host audio overviews**, and **sandboxed interactive study pages**. For STEM and programming exams, preview the question blueprint first, verify solutions automatically via local `SymPy` symbolic math and isolated Python/Pandas/SQL sandboxes, run an independent AI blind critic check, and refine papers conversationally.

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

## Connect a phone or tablet

Open **Settings → Workspace & Account** in the Windows desktop app and switch to personal networking without restarting. You can minimize to the tray on close. Keep the PC awake and join both devices to the same private Tailscale network, then scan the QR code in a browser or connect via the **ExamNotebook Android APK**. See the [setup and troubleshooting guide (Chinese)](docs/PERSONAL_SYNC_GUIDE.md).

- **Lightweight GMS-Free Android Client**: Requires no Google Play Services. Supports **local offline QR scanning** to pre-fill and review your PC's HTTPS address before connecting, removes the persistent top bar once connected for full-screen reading, and keeps address switching inside **Settings → Workspace & Account**.
- **Lockscreen Keystore Offline Key Custody**: On Android devices with a system lockscreen, offline course caches can be protected by Android Keystore (fingerprint, face, or device PIN/password) so you don't need to invent or re-enter a 12-character passphrase (browsers and devices without a lockscreen fall back to passphrase encryption).
- **Streaming Offline Reading & All-Format Pinch Zoom**: Course offline downloads stream progress per file with an 80 MiB single-file safety guard so oversized files are cleanly skipped without hanging; mobile readers support smooth content-only pinch-to-zoom across PDF, Markdown, Office documents, and tables.
- **Remote access password** protects remote sign-in only. Reset it on the PC in the same settings without the old password. The originals stay on the PC. Other devices must sign in again. Sync pending edits before resetting, switching or signing out.
- **Offline flashcards and notes** let you review due cards and edit a note. Sync manually when back online. To reset this separate passphrase, clear the offline pack (unsynced changes will be lost). Clearing either offline store leaves the other intact.

## Quick Start

### Option 1: Windows Portable Desktop App (Recommended)

> [!NOTE]
> The Windows portable app uses WebView2 on Windows 10/11 and needs no separate Python or Node.js installation.

1. Download the Windows x64 portable archive from **[GitHub Releases](https://github.com/Tillerion/ExamNotebook/releases)** (verify the checksum against `SHA256SUMS.txt` on the same page).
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

- Released under the **[Apache 2.0 License](LICENSE)** (`Copyright (c) 2026 Skrch`).
- Built on top of React, FastAPI, KaTeX, Mermaid, Typst, PDF.js, Noto Sans/Serif SC (OFL-1.1), and other open-source projects listed in **[Third-Party Licenses & Credits (docs/THIRD_PARTY.md)](docs/THIRD_PARTY.md)**.
