# ExamNotebook 全项目系统性质量治理与排查总纲（2026-12）

> **文档定位**：本文件为 ExamNotebook 全栈质量治理专项的唯一活文档（Living Blueprint），基于当前 `v1.0.5` 基线（全量历史演进、15 个公开 PR、多轮独立对抗盲审记录、高频热点文件与测试体系盘点）提炼而成，用于直接驱动后续 Wave 1–4 排查修复、测试补齐、多端实测、盲审终审及断点续跑。
> **基线快照**：`v1.0.5`（非测试源码约 **26.3 万行**：Backend Python `98,179` 行 / Frontend TS+TSX `118,347` 行 / Frontend CSS `42,199` 行 / Desktop C# `2,124` 行 / Mobile-Web Java `2,150` 行；自动化测试基线：Backend pytest `87` 文件 `828` 用例、Frontend Vitest `80` 文件 `430` 用例、Playwright E2E `71` 文件 `251` 用例、DesktopChecks `145` 断言、Mobile-Web `6` 测试类）。

---

## 1. 背景、目标与治理原则

### 1.1 背景与目标
ExamNotebook 历经从 Phase 0/1 单机原型到 V2 多厂商 Provider Hub、Generative UI v4、三层课程记忆、Forge 9 类学习工坊、Obsidian 零插件融合、Windows `.NET 10 + WebView2` 桌面壳、个人云网关及 Android 轻量壳的密集迭代（`v1.0.0` → `v1.0.5`）。功能覆盖度已趋完整，但多轮高速迭代也累积了跨层契约漂移、同族入口漏修、巨石文件耦合并发竞态、样式退化与局部测试盲区。

本轮质量治理的明确目标：
1. **消除系统性根因**：以历史反复复发的缺陷家族为抓手，按“发现一处、排查同族、固化回归”闭环清理隐患。
2. **加固核心安全与数据边界**：重点复核个人云/严格云网关隔离、向后/冷回退兼容、并发状态机、跨课程隔离与资源生命周期。
3. **收敛多端一致性体验**：打通桌面端（`1440×900`）与移动端（`390×844`）在浅/深色主题下的核心学习闭环，消除明显交互阻断、视觉溢出与样式漂移。
4. **建立可复用的验收与回归基线**：补齐高价值“假安全区”测试盲区，形成可交付公开 PR 的高质量稳定基线。

### 1.2 六项治理原则
- **实事求是，证据优先**：所有缺陷必须以源码证据、隔离复现探针或真实浏览器截图为准；区分“已实测 / 模拟覆盖 / 静态审阅 / 未覆盖”。
- **真实用户场景与风险导向**：优先解决会导致数据损坏、权限越界、主链路卡死、移动端不可用或隐蔽崩溃的问题，按 P0 / P1 / P2 严格分级。
- **根因治理与同族扫雷**：拒绝在单点打临时补丁；涉及 9 类 Forge、多端偏好、网关路由、富文本渲染或手势监听的缺陷，必须同步核查同族全部入口。
- **拒绝刷数量式重构**：不因“文件行数大”做无业务收益的机械拆分，不改变既有产品定位与松青书页设计规范（`DESIGN.md`），对低收益改动登记至“延后/不修台账”。
- **不破坏既有兼容与冷回退**：任何持久化 schema/JSON 键增改必须核对老库升级与旧版本回退兼容性，防止 `extra="forbid"` 或迁移顺序引发启动崩溃。
- **全程 0 隐私与物理隔离**：所有排查文档、测试夹具与修复提交严禁包含本机绝对路径、个人账号信息、私网域名/端口、真实课程内容或凭据；所有实验与验证严格在隔离临时目录执行。

---

## 2. 历史问题全景归纳：8 大高频缺陷家族与系统性根因

综合分析近期百余项迭代任务、公开 PR（`#4`–`#15`）、多轮独立盲审 `NO-GO` 拦截记录及最近 150 次提交的高频热点文件（Top 热点：`Workspace.tsx`、`ConversationThreadView.tsx`、`fusion.css`、`forge.css`、`workspace.css`、`gateway.py`、`CuratedReportView.tsx`、`ExamPaperView.tsx`、`PresentationView.tsx`、`subscription.py`、`llm_bridge.py`、`routes.py`、`MainActivity.java`、`registry.py`、`book_service.py`、`router.py`），项目历史缺陷高度收敛于以下 **8 类结构性缺陷家族**：

### 家族 1：跨端 / 个人云边界、网关契约与版本回退兼容性分叉
- **代表性历史复发案例**：
  - 分设备偏好采用 `?profile=...` 查询参数，单测只校验了 `routes.permitted()` 而未经过真实 `Gateway`，结果在个人云网关被防伪造黑名单无条件拦截返回 `403`（PR `#13` 首审 P0）。
  - 静态字体开放 `/fonts/*.woff2` 长期不可变缓存，但网关顶层响应头包装逻辑仅豁免了 `/assets/`，导致同时下发 `immutable` 与 `no-store`，缓存完全失效（PR `#12` 首审 P1）。
  - 新增字段 `pdfFlowSize` 镜像写入旧键 `desktop_preferences_v1`，而旧版 `DesktopPreferences` 定义了 `extra="forbid"`，冷回退后直接触发 `HTTP 500`（PR `#13` 首审 P1）。
  - 个人联网模式下 `strict` 与 `personal` 路由、只读/写动词、`local_cli` 直调入口状态码（`503` vs `403`）不一致或漏拦空目录外发请求（PR `#4`、`#6`、`#11`）。
- **共同深层根因**：网关策略（`gateway.py`）、路由白名单（`routes.py`）、业务层守卫（`policy.py`）与 199 处 `extra="forbid"` Pydantic 契约分散在多处，新增接口/字段常绕过完整网关栈与旧版反序列化验证。
- **举一反三必查同类入口**：
  - `backend/cloud/gateway.py`（查询参数黑名单、响应头包装、静态资源白名单、流式超时与鉴权复核）；
  - `backend/cloud/routes.py` 与 `backend/cloud/policy.py`（逐条核对 `COMMON_ROUTES` / `PERSONAL_ROUTES` 与 FastAPI 路由注册表、写操作 `verify_workspace_action` 覆盖率）；
  - 所有写入 `workspace_settings` JSON 键的读写点（核对旧版 `extra="forbid"` 模型是否会在降级/老数据读回时崩溃）。

### 家族 2：9 类 Forge 服务复制粘贴演进导致的局部修复漏网与行为漂移
- **代表性历史复发案例**：
  - 随堂测验分批生成在第 1 批锁死模型自拟的 `（20题）` 标题导致 30 题误显 20 题；普查发现教学 PPT 分批模式存在完全同构缺陷（PR `#9`）。
  - 全 9 类 Forge 接入动态上下文预算时，22 处调用在预计算后又被 `collect_course_evidence` 二次重算，导致低基准工具预算虚增、`max_output_tokens` 安全帽丢失、8K 小模型被 `floor_chars` 倒灌撑爆 422（PR `#9` 首审 P1）。
  - 移动端 390px 收拢折叠面板时，`AudioOverviewView` 用条件渲染卸载了 `<ForgeModelPicker>`，导致 `modelAvailable` 恒为 `false`、主生成按钮永久置灰（PR `#13` 首审 P1）。
  - 9 类 Forge 在标题校验、参考资料覆盖提示、模型选择器置顶、微调指令输入框与移动端布局上多次出现“修了 2 个漏了 7 个”的漂移。
- **共同深层根因**：`backend/workspace/forge/`（36 文件、`31,350` 行）与 `frontend/src/workspace/forge/`（59 文件、`40,361` 行）包含 9 套高度相似但各自维护的服务与视图，共享抽象（预算、标题校准、模型就绪检测、错误分类、微调栏）落地后缺乏横向一致性契约测试。
- **举一反三必查同类入口**：
  - 全部 9 类后端服务：`book_service.py`、`exam_service.py`、`quiz_service.py`、`flashcard_service.py`、`content_service.py`（报告/导图）、`ppt_service.py`、`audio_service.py`、`html_service.py` 及 `batch_service.py` / `jobs.py` / `execution_plan.py` / `llm_bridge.py`；
  - 全部 9 类前端创建/阅读/微调视图（重点核查折叠态隐藏挂载、`modelAvailable` 初始化、错误横幅、取消与重试状态复位）。

### 家族 3：并发、取消、崩溃恢复与进程级共享资源竞态（TOCTOU / IDOR / 循环错配）
- **代表性历史复发案例**：
  - 批量任务 `cancel_batch` 先把 `batch_id` 加入取消集并 `task.cancel()`，之后才查库校验是否属于当前 `notebook_id`，导致跨课程越权终止他人活跃任务（PR `#10` 首审 P0）。
  - 批量列表读接口在无锁状态下触发崩溃恢复，与 `create_batch` 先写库后登记 `_active_batch_ids` 形成 TOCTOU 竞态，误杀刚创建的合法任务；早取消未走 `try/finally` 导致内存集合永久泄露卡死 `409`（PR `#10` 首审 P1）。
  - `agy_cli` 并发护栏按 `asyncio` 事件循环建信号量，被后台线程 `asyncio.run(...)` 绕过突破进程上限；`/usage?refresh=1` 缺少 singleflight 导致并发击穿（PR `#11` 首审 P1）。
  - `local_cli` 实时防工具熔断在 `read_stderr` 仍阻塞时并发调用 `_reap_process` 排空管道，触发 `StreamReader` 并发读取 `RuntimeError`（PR `#6` 首审 P1）。
  - SQLite 事务内或高并发写入的锁冲突、OCC `revision` 冲突、Windows 8.3 短路径并发归一化误报 500、优雅停服把运行任务误写为 `cancelled`。
- **共同深层根因**：混合使用 FastAPI 异步事件循环、AnyIO 线程池（同步 `def` 路由）、独立后台线程（`learning_profile.py` 等）与进程级外部子进程（CLI / LibreOffice / Typst / Playwright），内存状态机与 SQLite 持久化状态之间缺乏统一锁序与完成回调清理。
- **举一反三必查同类入口**：
  - `jobs.py`（纯内存 `ForgeJobManager` 并发/取消/跨课鉴权）、`batch_service.py`、`local_cli.py`、`office_preview.py`、`subscription.py`（并发续期单飞锁）、`learning_profile.py`（后台线程 `asyncio.run`）、`turns.py`（流式取消/超时/重试事务边界）、`sources.py`（索引队列与删除竞态）。

### 家族 4：多真相源状态失步、前端异步竞态与跨设备偏好/离线缓存串写
- **代表性历史复发案例**：
  - 手机端与桌面端共用单桶 `desktop_preferences_v1`，移动端改字号/缩放直接覆盖电脑端；PDF 重排字号仅存内存未持久化；平板布局键存裸 `localStorage` 未做账号隔离（PR `#13`）。
  - 切课（`A → B → A`）、慢请求回包、切换设备档位时未递增请求序号或未清空待写草稿/缓存，导致旧课程列表、旧偏好编辑或旧模型目录覆写新状态（`Workspace.tsx`、`ForgeBatchProgressPanel.tsx`、`useWorkspacePreferences.ts`、`ConversationThreadView.tsx`）。
  - 历史失败回合点击「重试」误读修改后的新草稿而非原提交不可变快照；空对话清理误删尚未加载完草稿/附件的会话；离线整课只读缓存与可写暂存包混用存储键或清理互相误伤。
- **共同深层根因**：前端同时维护服务端持久化、内存 React state、`scopedStorage`（`localStorage`/`sessionStorage`）、IndexedDB 离线包及 URL/Tab 状态，切换课程/账号/设备档位/网关源时的清理与代次校验（epoch / `AbortController`）分散在各组件中。
- **举一反三必查同类入口**：
  - `Workspace.tsx`、`useWorkspacePreferences.ts`、`ConversationThreadView.tsx`、`SourcesPanel.tsx`、`NotesPanel.tsx`、`CourseMemoriesView.tsx`、`ForgeBatchProgressPanel.tsx`、`EvidenceCoverageNotice.tsx`、`cloud/client.ts`、`cacheDownload.ts`、`readerHot.ts`、`OfflinePack.tsx`。

### 家族 5：多端 CSS 样式漂移、未定义类名与窄屏 / 暗色视觉退化
- **代表性历史复发案例**：
  - 全站 CSS 规模达 **42,199 行（43 个 CSS 文件）**，仅 `forge.css` 即 `11,361` 行；专项普查一次即发现 **17 个 TSX 引用但全站未定义的 Forge CSS 类名**（如 `.sn-forge-inline-controls` 缺失致上下表单间距塌陷为 `0px`）。
  - 移动端 390px 下 40 处长文本误用单行 `<input>`、横向按钮裁切/溢出、底部浮动提示与滑动显隐顶栏反复触发画面抽搐、常驻顶栏遮挡顶部通知且无法关闭。
  - 字号扩至 `10–36px` 前存在大字号标题倒挂（正文大于 H3–H6）、非层叠规则覆盖字重、暗色模式弱化元素对比度不足、字体切换污染 UI 壳层。
  - CSS 规则互相覆盖（如 `desktop.css` 覆写字体变量、`forge.css:273` 误隐藏 StudyBook 桌面左栏、`.sn-audio-models-body` 的 `display: flex` 盖过原生 `[hidden]`）。
- **共同深层根因**：桌面三栏样式（`workspace.css` / `desktop.css` / `desktop21.css`）、移动端融合覆写（`fusion.css` / `reader.css` / `study.css`）与各功能域巨型样式表（`forge.css` / `journal.css` / `learning-profile.css` / `v2-settings.css`）层叠叠加，缺乏死类名/未定义类名静态检查与跨视口视觉基线回归。
- **举一反三必查同类入口**：
  - 全量 TSX `className` 与全量 CSS 选择器交叉比对（未定义类与 `[hidden]` 被 `display: flex/grid` 覆盖核查）；
  - `z-index` 层级表（顶栏、弹窗、划词条、全屏沙箱、右键菜单、Toast、灯箱）；
  - `390×844` 窄屏与深色主题下的全部设置页、9 类 Forge 表单/阅读页、课程首页、笔记/错题/闪卡/图谱。

### 家族 6：手势、缩放、焦点、快捷键与输入法（IME）多监听器冲突
- **代表性历史复发案例**：
  - 桌面 WebView2 原生 `ZoomFactor` 与应用内 `uiScale` 脱节、移动端来源页可被双指误捏合整页放大；修复后二轮盲审又捕获 Mermaid 灯箱打开时按 `Ctrl++/-`/`0` 触发 `useGlobalUiZoom` 与 `MermaidDiagramView` 双倍同时缩放（PR `#15` 首审 P1）。
  - 移动端正文划词弹出系统原生菜单与自绘条冲突、电脑端划词条缺少复制/粘贴、WebView2 默认右键泄露或一刀切禁用影响编辑体验（PR `#7`）。
  - React Portal 冒泡触发外层点击关闭导致按钮回调未执行就被卸载；`AutoGrowTextarea` / 快捷键录制 / 聊天框需严防中文 IME（`isComposing` / `keyCode === 229`）回车误发送、欧洲键盘 `AltGr`（`Ctrl+Alt`）误触发缩放。
  - `usePlotPinch` / `WideViewer` / `TabZoomBoundary` / `MindMapView` / `BookPaginatedReader` 之间 `wheel`、`touchstart`/`touchmove`（`passive: false`）监听泄漏或事件冒泡冲突。
- **共同深层根因**：全局 `window`/`document` 级监听器（缩放、快捷键、划词、右键、防捏合）与局部交互容器（PDF/导图/灯箱/沙箱/翻页书/编辑器）并存，缺少统一的事件消费优先级约定（`defaultPrevented`、修饰键过滤、卸载清理、选择器排除白名单）。
- **举一反三必查同类入口**：
  - 全仓 `addEventListener("keydown"|"wheel"|"touchstart"|"touchmove"|"selectionchange"|"contextmenu"|"pointerdown")` 注册点；
  - `desktop/MainWindow.cs`、`ZoomPolicy.cs`、`ContextMenuPolicy.cs`；
  - `mobile-web/MainActivity.java`、`offline-reader.html`。

### 家族 7：输入边界校验缺失、正则回溯（ReDoS）、脱敏遗漏与静默吞错
- **代表性历史复发案例**：
  - `ForgeEvidenceCoverageRequest` 与 `GET /batch-scope-suggestions` 未限制 `source_ids` 数量，传入超限 ID 列表直接撞穿 SQLite `SQLITE_MAX_VARIABLE_NUMBER` 返回 `HTTP 500`（PR `#9`、`#10` 首审 P1）。
  - 题号锚点正则与标题后缀剥离正则存在相邻量词导致的 $O(N^2)$ ReDoS，2 万空格串阻塞事件循环达 1.2 秒（PR `#9` 首审 P1）。
  - 重复查询参数（`?device_profile=invalid&device_profile=mobile`）被 FastAPI 静默取末值放行；含空格 Windows 路径与混合斜杠 UNC 路径（`/\evil\share`）绕过脱敏或路径拦截。
  - 后端现存约 **210 处宽泛 `except Exception / OperationalError`**，历史上多次掩盖函数签名错配、未定义 logger `NameError` 或上游 402/SSE 内嵌错误；测试/探针脚本漏设 `EXAMNOTEBOOK_CONFIG_DIR` 曾引发测试数据误写进真实库的风险（后建立四层隔离铁闸）。
- **共同深层根因**：入口层边界校验（列表长度、字符串长度、重复 query 参数、正则线性度、路径规范化）未沉淀为共享校验器，局部容错习惯用宽泛异常吞掉非预期程序错误。
- **举一反三必查同类入口**：
  - 全部接收列表/字符串 query/body 并拼装 `IN (?,...)` 的 FastAPI 路由与服务；
  - 全部解析用户上传文档/LLM 输出的复杂正则（`grounding.py`、`v4_protocol.py`、`exam_service.py`、`typst_compiler.py`、`ooxml.py`、`extract.py`）；
  - 后端宽泛 `except Exception` 块（区分合法降级与应暴露的编程错误/数据损坏）及错误文本脱敏函数。

### 家族 8：巨石文件演化遗留的死代码、过时兼容逻辑与“假安全”测试盲区
- **代表性历史复发案例**：
  - 多个核心入口已膨胀为超大型单文件：`forge.css`（`11,361` 行）、`Workspace.tsx`（`8,306` 行）、`ConversationThreadView.tsx`（`7,002` 行）、`StudyBookView.tsx`（`4,837` 行）、`turns.py`（`4,729` 行）、`journal.css`（`4,201` 行）、`book_service.py`（`3,731` 行）、`workspace.css`（`3,700` 行）、`CourseMemoriesView.tsx`（`3,082` 行）、`db.py`（`3,045` 行）。
  - 多轮迭代（Phase 1 → V2-3 → V2-4 → V2-8 → v1.0.5）遗留了多代渲染器/兼容分支（如 `journal/rich` v1–v3 与 `journal/v4` 并存、`/playground/genui`、旧设置键迁移、多处已弃用 CSS 覆写）。
  - “假安全区”测试盲区反复导致首轮盲审 `NO-GO`：单测只验 `routes.permitted()` 不经真实 `Gateway`；只测已结束批次的跨课取消不测运行中批次；只测 `in` 子串不测重复 HTTP 响应头；只测桌面展开态不测 390px 折叠态。
- **共同深层根因**：功能快速交付时优先在现有巨石文件追加分支，且测试侧重“自己刚写的 happy path”，缺少跨层集成（Gateway + Guard + App）、对抗边界与多视口真实渲染闭环。
- **举一反三必查同类入口**：
  - 全仓未被引用的前端组件/Hook/CSS 类/后端死函数与孤立路由；
  - 仅靠 mock 通过但从未走通真实网关/真实 DOM/真实折叠态的核心测试文件。

---

## 3. 项目模块风险热力表（P0 / P1 / P2 优先级排序）

| 优先级 | 层级 | 模块与代表文件 | 历史缺陷密度 | 当前测试覆盖度 | 核心风险点 | 所属波次 |
| :---: | --- | --- | :---: | :---: | --- | :---: |
| **P0** | Backend | **云端网关与权限策略**<br>`backend/cloud/{gateway,routes,policy,auth,worker,backup,personal}.py` | **极高** | **中高**（`test_cloud` / `test_personal*` 共 ~45 用例，但部分新功能未走全栈网关） | query 黑名单与业务参数冲突、响应头（CSP/Cache-Control）叠加、路由白名单漂移、`strict` 越权、长流续期中断、冷备校验与锁 | **Wave 1** |
| **P0** | Backend | **核心存储、迁移、设置与隔离铁闸**<br>`backend/workspace/{db,settings,preferences,sources}.py` | **极高** | **中高**（`test_workspace_storage*` / `test_device_preferences` / `test_workspace_test_isolation_guard`） | 38 版迁移老库升级、199 处 `extra="forbid"` 冷回退崩 500、OCC `revision` 并发冲突、跨课 404 隔离、Windows 路径规范化与磁盘锁 | **Wave 1** |
| **P0** | Backend | **9 类 Forge 引擎与持久化批量队列**<br>`backend/workspace/forge/{book,exam,quiz,ppt,batch,grounding,router,jobs,llm_bridge,execution_plan,verifier,typst_compiler}.py` | **极高** | **中**（~180+ 用例，但 9 类横向一致性与并发/取消对抗仍有缺口） | 9 类预算/标题/错误分类漂移、`jobs.py` 纯内存任务并发与跨课取消、`source_ids` 超限 500、ReDoS、L2 沙箱安全与 8K 小模型溢出、Typst/PPT 导出边界 | **Wave 1** |
| **P0** | Backend | **多厂商 Provider Hub、SIWC 订阅与本机 CLI**<br>`backend/workspace/providers/{adapters,registry,local_cli,routes}.py`、`backend/subscription.py` | **高** | **中高**（~70+ 用例，CLI/订阅均以 mock 为主） | 进程级并发护栏与单飞锁、防工具四重熔断、流式超时/401/402/SSE 内嵌错误、凭据/路径脱敏、云端禁止外发与 SSRF | **Wave 1** |
| **P0** | Frontend | **核心工作台外壳、偏好同步、标签分屏与全局缩放**<br>`Workspace.tsx`、`useWorkspacePreferences.ts`、`useGlobalUiZoom.ts`、`tabs/*`、`cloud/client.ts` | **极高** | **中**（单测+E2E 较多，但 8.3K 行巨石组件交互组合极多） | 多端偏好分桶竞态、切课/切源旧状态残留、标签保护丢草稿、`Ctrl+wheel`/快捷键/IME 冲突、跨账号存储污染 | **Wave 2 + Wave 3** |
| **P0** | Frontend | **主对话、V4 富文本、交互微件沙箱与划词**<br>`ConversationThreadView.tsx`、`journal/v4/*`、`markdown/*`、`selection/*` | **极高** | **中**（`v4Renderer`/`turnStream`/`math`/`selection` 覆盖较好，7.0K 行主视图组合盲区多） | 流式取消/重试快照污染、未闭合围栏、个人云沙箱隔离、划词浮条与输入框/灯箱/右键冲突、长对话窄屏滚动与键盘遮挡 | **Wave 2 + Wave 3** |
| **P1** | Backend | **资料解析、检索、PDF/Office 预览与 OCR**<br>`backend/workspace/knowledge/{turns,retrieval_v2,extract,ooxml,index_store,v4_protocol}.py`、`office_preview.py`、`sheets.py` | **高** | **中高**（~130+ 用例，含 10 情境检索矩阵与大文件边界） | `turns.py` 4.7K 行流式状态机复杂度、Office COM/LibreOffice 并发槽饥饿、防 IDM 预览头、坏文件/超大文件解析、短文档与多页引用锚点 | **Wave 1** |
| **P1** | Backend | **笔记、概念图谱、课程记忆、技能库与 Obsidian**<br>`notes.py`、`concept_graph.py`、`learning_profile.py`、`skills.py`、`obsidian/*` | **中高** | **中偏低**（`concept_graph`/`learning_profile`/`notes` 专项对抗用例偏少） | 笔记与 Markdown 来源双向同步版本冲突、`learning_profile` 后台线程事件循环并发、Obsidian 路径穿越与只读防覆盖、Skill 导入 SSRF 与脚本剥离 | **Wave 1** |
| **P1** | Frontend | **9 类 Forge 创建/阅读/微调 UI 与批量弹窗**<br>`frontend/src/workspace/forge/*`（59 文件 + `11.4K` 行 `forge.css`） | **极高** | **偏低**（仅 16 个单测文件，报告/试卷/PPT/导图/闪卡/错题本缺少独立组件单测） | 折叠态卸载关键组件、390px 窄屏挤压与单行输入截断、未定义 CSS 类、`[hidden]` 被覆写、微调与历史版本切换竞态、导图/翻页手势冲突 | **Wave 2 + Wave 3** |
| **P1** | Frontend | **资料列表、阅读器（PDF/EPUB/MD/表格）、批注与离线缓存**<br>`sources/*`、`cacheDownload.ts`、`CourseCache.tsx`、`OfflinePack.tsx`、`readerHot.ts` | **高** | **中**（`sources/` 9 个单测 + `reader-cache`/`fusion-reader` E2E） | PDF 画布重绘闪白、双指缩放与滚动锚点、非破坏性批注未保存丢失、离线流式下载取消/401 清密钥与 80 MiB 护栏、只读缓存与暂存包隔离 | **Wave 2 + Wave 3** |
| **P1** | Frontend | **笔记、错题本、收藏夹、闪卡与知识图谱/学情**<br>`NotesPanel.tsx`、`MistakeBookView.tsx`、`FlashcardDeckView.tsx`、`CourseMemoriesView.tsx`、`ConceptGraphCanvas.tsx` | **中高** | **偏低**（`studio/` 仅 1 个单测文件，`CourseMemoriesView` 3.1K 行缺组件测试） | 笔记跨签草稿修订号、CodeMirror 滚动、FSRS 状态写回、图谱 SVG 导出 XML 合法性与暗色对比度、薄弱点跳转参数透传 | **Wave 2 + Wave 3** |
| **P1** | Frontend | **设置中心全标签页与样式体系**<br>`settings/*`（`ProvidersSettingsPanel` 2.3K 行）及全站 43 个 CSS 文件 | **中高** | **偏低**（`settings/` 6 个单测，多标签切换与个人云只读态覆盖不全） | 个人云下越权按钮露出、字体/字号/行距/缩放联动回归、自定义主题色同步、全站未定义类名与暗色模式可读性 | **Wave 2 + Wave 3** |
| **P1** | Desktop | **Windows Desktop C# 壳（WebView2 + 托盘 + 热切换）**<br>`desktop/*.cs`（12 源码文件 `2,124` 行） | **中高** | **中**（`DesktopChecks` 145 断言 + `smoke.py`，真机窗口交互需专项触发） | 静默启动窗口坐标、单机/个人云热切换进程与端口占用、代理绕过回环保护、右键白名单与缩放复位、`IsDisposed`/关闭态竞态 | **Wave 2** |
| **P2** | Mobile | **Android 轻量 WebView 壳与离线阅读器**<br>`mobile-web/src/main/java/**/*.java`、`offline-reader.html` | **中** | **偏低（环境受限）**（6 个 Java 测试类；本机环境若缺 Android SDK 仅可静态审阅） | Keystore 锁屏托管异步回调竞态、WebView 禁用缩放与内嵌手势兼容、二维码离线解析与 Origin 校验、消息端口导出安全、与前端契约漂移 | **Wave 2** |

---

## 4. 分波次可执行排查与修复路线图（Wave 1 – Wave 4）

### Wave 1：后端核心、云端安全边界、数据完整性与 9 类 Forge 一致性

> **执行原则**：先做全量静态扫雷 + 隔离对抗探针，按风险从高到低批量修复并补齐永久回归测试；严禁触碰前端业务代码（除非后端契约修正必须联动最小适配，需显式说明）。

- **W1-A · 云端网关、权限策略与脱敏边界**
  - [x] 核对 `backend/cloud/routes.py` 与 FastAPI 实际注册路由全集：识别“前端个人云会调但漏注册”以及“敏感路由误入 `COMMON_ROUTES`/`PERSONAL_ROUTES`”的条目；核验所有写路由均挂载 `verify_workspace_action`（CSRF/Origin 守卫）。
  - [x] 审计 `backend/cloud/gateway.py`：核查 query 参数黑名单与全站业务查询参数是否存在第二个 `?profile=` 类冲突；核查静态资源（`/assets/`、`/fonts/`、`.mjs`）响应头是否单一且无 `no-store` 冲突；核查 `/sandbox/frame` 与 `/sandbox/html-host` 在 `personal` 与 `strict` 下的 CSP 隔离（禁 `allow-same-origin`）。
  - [x] 运行隔离 `Gateway + Guard` 全栈对抗探针：验证 `strict` 模式对敏感路由、`agy_cli`、沙箱、偏好写入 100% 拒绝（`403`）；验证 `personal` 模式对隐私红线（改密钥/改 Base URL/改搜索配置/本地路径/Obsidian/存储迁移/Codex OAuth）100% `403` 且零敏感路径/凭据回显。
- **W1-B · 数据完整性、迁移、OCC 并发与向后/冷回退兼容**
  - [x] 审查 `backend/workspace/db.py` 全部 38 版迁移、外键级联删除（删课程/删来源后是否残留孤儿行或孤儿文件）与 `PRAGMA integrity_check` / `foreign_key_check`。
  - [x] 扫描 `backend/workspace/settings.py` 与 `preferences.py` 中所有写入 `workspace_settings` 的 JSON 载荷：结合全仓 `extra="forbid"` 模型，排查新增字段是否污染旧版持久化键导致冷回退 `HTTP 500`。
  - [x] 检查 OCC 乐观锁（`desktop-preferences`、笔记与 Markdown 来源双向编辑、学习简报）及重复查询参数校验一致性（如 FastAPI `getlist` 校验）。
  - [x] 审计 `backend/workspace/notes.py`、`concept_graph.py`、`learning_profile.py`、`obsidian/sync_service.py`、`skills.py` 的跨课程 `404` 隔离、路径穿越/符号链接拦截与 SSRF 防护。
- **W1-C · 9 类 Forge 横向一致性、输入预算与任务队列并发**
  - [x] 横向比对全部 9 类 Forge 服务（`book`/`exam`/`quiz`/`flashcard`/`content(report,mindmap)`/`ppt`/`audio`/`html`）：核查动态预算 `budget=` 透传、小模型（8K/16K/32K）上下文安全帽、标题计数校准、跨课 `source_ids` 过滤、归档课程校验与失败错误码分类是否一致。
  - [x] 深度审计 `backend/workspace/forge/jobs.py`（纯内存 `ForgeJobManager`）：比照 `batch_service.py` 曾暴露的 5 大并发/IDOR 漏洞，逐项排查运行中跨课取消 IDOR、早取消泄露内存集、已终态任务被取消覆写、`aclose()` 停服语义及并发锁保护。
  - [x] 扫描全部 Forge / 知识接口接收的列表参数（`source_ids`、`conversation_ids`、`item_ids`、`node_ids` 等）：确认均有 `max_length` 上限与 SQLite `IN (?,...)` 变量数防 500 保护。
  - [x] 核查 `verification_sandbox.py`（L2 代码验算沙箱逃逸与超时）与 `typst_compiler.py` / `ppt_exporter.py` 外部工具调用资源回收。
- **W1-D · Providers、SIWC 订阅、Local CLI 与检索/解析稳定性**
  - [x] 审计 `backend/workspace/providers/{adapters,registry,local_cli}.py` 与 `backend/subscription.py`：核查进程级并发锁、缓存击穿 singleflight、子进程树回收（Windows/POSIX）、云端 `403` 一致性、混合斜杠 UNC/路径脱敏及上游 401/402/429/SSE 内嵌错误传播。
  - [x] 审计 `backend/workspace/knowledge/turns.py`（4.7K 行）与 `office_preview.py`：核查流式取消/超时清理、后台线程与主循环交互、前台预览优先让行、防 IDM 响应头一致性及坏文件解析容错。
- **W1-E · 静默吞错、ReDoS 与回归验证**
  - [x] 专项扫描后端宽泛 `except Exception / sqlite3.OperationalError`：排查是否存在吞掉编程错误、缺 logger `NameError`、或吞掉数据库损坏/约束异常的高危点。
  - [x] 扫描 `grounding.py`、`v4_protocol.py`、`exam_service.py`、`ooxml.py`、`extract.py`、`typst_compiler.py`、`html_bundler.py` 中处理大文本的高风险正则，使用 20,000 字符病态输入离线探针验证线性耗时。
  - [x] 隔离跑通受影响后端回归套件 + 本波次新增对抗回归测试，更新本文档第 5 节台账。

---

### Wave 2：前端核心逻辑、跨模块交互、历史遗留死代码、桌面壳与 Android 壳一致性

> **执行原则**：聚焦逻辑正确性、状态竞态、样式/DOM 结构卫生、多监听器手势冲突与跨端壳一致性，并运行 `tsc --noEmit`、Vitest 与 `DesktopChecks` 验证。

- **W2-A · 前端异步竞态、偏好分桶与离线缓存一致性**
  - [x] 审计 `Workspace.tsx`、`ConversationThreadView.tsx`、`SourcesPanel.tsx`、`NotesPanel.tsx`、`CourseMemoriesView.tsx`、`ForgeBatchProgressPanel.tsx` 及全部 Forge 视图：定位 5 个 Forge 视图缺切课请求序列守卫与 2 处缓存未随删除同步问题（`W2-02`），全部补齐并固化回归测试。
  - [x] 核查 `useWorkspacePreferences.ts` 与 `preferences.ts`：确认跨 `640px` 切换设备档位、个人云 `focus` 回拉与状态同步正常，为 `copyDesktopAppearance` 补齐跨档位/代次竞态守卫（`W2-02`）。
  - [x] 核查 `cloud/client.ts`、`cacheDownload.ts`、`CourseCache.tsx`、`OfflinePack.tsx`、`readerHot.ts` 与全仓裸 `localStorage`/`sessionStorage`：确认全站无漏隔离的业务存储键，全仓 `createObjectURL`/`revokeObjectURL` 100% 配对无泄漏。
- **W2-B · 全站 CSS 漂移、未定义类名与层叠卫生**
  - [x] 脚本化静态交叉扫描：比对 `frontend/src/workspace/**/*.tsx` 中 `sn-*`/`fusion-*` 类名与 43 个 CSS 文件（2,879 个已定义类），核查全部 16 处真实 HTML `hidden={...}` 属性，根治全局 `[hidden]` 被 `.sn-btn` 等 `display: inline-flex` 覆盖失效问题（`W2-03`），并补齐影响错误提示、危险按钮与状态栏视觉的 6 个未定义 CSS 类（`W2-04`）；确认 `test_forge_content_containers_enforce_canvas_max_width` 失败为过时测试断言并修复（`W2-01`）。
  - [x] 核查全局 `z-index` 层级表与硬编码浅色背景：确认图片灯箱/PDF 画布/开关滑块等白底均属设计意图，无暗色模式文本不可读冲突。
  - [x] 核查全站表单与阅读区排版：确认 `AutoGrowTextarea` 已覆盖核心多行输入、标题比例尺与双区字体隔离保持完整。
- **W2-C · 手势、缩放、焦点、快捷键与 IME 多监听器冲突矩阵**
  - [x] 盘点全仓 `keydown` / `wheel` / `touchstart` / `touchmove` / `selectionchange` / `contextmenu` / `message` 监听器：确认所有事件均配对清理无泄漏，根治 `PresentationView`、`InteractiveHtmlView`、`BookPaginatedReader` 缺 IME/模态框/分屏焦点/修饰键守卫导致的快捷键串扰（`W2-05`）。
  - [x] 复核桌面端 `useGlobalUiZoom` × `TabZoomBoundary` × `WideViewer` × `MermaidDiagramView` × `MindMapView` × `ConceptGraphCanvas` × `PdfCanvasViewer` × `BookPaginatedReader` 缩放边界：将 `.sn-kg-viewport` 加入局部滚轮缩放白名单、将 `.sn-html-view.is-fullscreen` 纳入移动端双指画布白名单（`W2-05`）。
  - [x] 复核 `selection/` 统一划词内核、`AutoGrowTextarea` 中文 IME 防误发及 `WidgetSandboxFrame`/`HtmlSandboxFrame` 的 `sandbox="allow-scripts"` 与 `ev.source` 严格校验：确认无越权与监听泄漏。
- **W2-D · 9 类 Forge、设置中心与学习资产前端横向一致性**
  - [x] 横向核查 9 类 Forge 创建/阅读/微调视图：确认移动端折叠态均不再卸载 `<ForgeModelPicker>`，5 处漏网的切课加载竞态与缓存同步已统一拉齐（`W2-02`）。
  - [x] 核查 `ProvidersSettingsPanel.tsx` 及全部设置 Tab 在单机 / 个人云 / 严格云三态下的只读降级：确认均正确按 `personalMode`/`remote` 隐藏本机敏感配置与 403 写按钮。
  - [x] 核查 `CourseMemoriesView.tsx` / `ConceptGraphCanvas.tsx` / `MistakeBookView.tsx` / `FlashcardDeckView.tsx` / `LearningAnalyticsView.tsx` 的空态、错态与异步加载保护。
- **W2-E · 历史遗留死代码与冗余兼容评估**
  - [x] 静态检索全仓未引用 TS/TSX 文件：确认扫描出的候选均为 `React.lazy` 懒加载模块、`.d.ts` 环境声明或仍有测试/历史引用入口（`MarketChart.tsx`、`RetrievalTracePill.tsx`），不盲删（记入 `DEF-06`）。
- **W2-F · Desktop C# 壳与 Mobile-Web Android 壳一致性核查**
  - [x] 逐文件审阅 `desktop/*.cs`（12 文件 `2,124` 行）：定位并修复 `Downloads.cs` 关闭态 `BeginInvoke`/WebView 销毁边界竞态、`Switching.cs` 托盘菜单 `Region` GDI 句柄泄漏及 `MainWindow.cs` 托盘菜单释放遗漏（`W2-06`），隔离编译 `0` 错 `0` 警且 `DesktopChecks` `145/145` 全绿。
  - [x] 逐文件静态审阅 `mobile-web/src/main/java/**/*.java`（11 文件）、`export.js` 与 `offline-reader.html`：确认与前端 `androidKeystore.ts` / `readerSession.ts` 事件、消息协议、Origin/绑定校验与防缩放策略 100% 对齐（本机无 Android SDK，标注仅静态审阅，不触碰原生代码以复用现行签名 APK）。

---

### Wave 3：真实浏览器多端实测与视觉体检（Playwright 实拍巡检）

> **执行原则**：在 100% 隔离的本地构建服务（生产 `frontend/dist` + 隔离 SQLite + 隔离端口，0 真实 LLM 付费调用，使用确定性模拟/离线夹具与模拟个人云网关）下，驱动真实 Chromium 实拍并**逐图目检**以下矩阵：
> - **视口矩阵**：桌面端 `1440×900` + 手机端 `390×844`（关键三栏/分屏页补拍 `991×779` 挤压态）；
> - **主题矩阵**：浅色（Light） + 深色（Dark）；
> - **全局硬断言**：全程 `0 pageerror`、`0 console.error`、页面根与主容器 `0px` 横向溢出（`scrollWidth <= clientWidth`）、交互按钮可命中不被顶栏/底栏/Toast 遮挡。

| 旅程编号 | 覆盖页面 / 核心用户旅程 | 桌面 `1440×900`（浅/深） | 手机 `390×844`（浅/深） | 关键实测验收点 |
| :---: | --- | :---: | :---: | --- |
| **J1** | **空白新手入口与课程首页**（首次引导、创建课程、课程列表、搜索） | 必测 | 必测 | 引导文案自然无黑话、卡片对齐无溢出、空态清晰 |
| **J2** | **资料管理与多格式阅读器**（PDF 连续滚动、MD 原地编辑、表格预览、批注层） | 必测 | 必测 | 防 IDM 预览正常渲染零白屏、MD 跟随阅读字号/行距、手机无误捏合 |
| **J3** | **主对话与富文本/微件沙箱**（多轮流式、LaTeX/代码/图表/Mermaid、划词追问、引用回跳、转存笔记） | 必测 | 必测 | 无裸露公式/误判删除线、划词浮岛不遮输入框、灯箱缩放不污染 `uiScale`、转存笔记保留富组件 |
| **J4** | **Forge 9 类创建配置区巡检**（精讲教材两步、试卷、测验、闪卡、报告、导图、PPT、音频、交互网页 + 批量弹窗） | 必测 | 必测 | 390px 折叠态主生成按钮可用、表单间距正常无塌陷、多行自适应输入不截断、模型选择置顶可用 |
| **J5** | **Forge 核心阅读与微调页**（精讲教材翻页/伴读、测验答题/「我不会」、试卷预览、导图复位、PPT、交互网页全屏） | 必测 | 必测 | 全屏沙箱不重载 iframe、测验题数与标题一致、滚动无底栏抽搐、导出按钮可触达 |
| **J6** | **笔记、错题本、收藏夹与 FSRS 闪卡** | 必测 | 必测 | CodeMirror 长笔记正常滚轮、错题筛选与再练、闪卡翻面与评分手感正常 |
| **J7** | **概念图谱、课程记忆与学情分析看板** | 必测 | 必测 | 图谱画布滚轮不带偏外页、暗色节点对比度可读、四象限路径不截断 |
| **J8** | **设置中心全标签页**（外观与阅读双区字体/字号 `12px`/`28px`/缩放、模型与厂商、解析检索、技能库、工作区与存储） | 必测 | 必测 | 真实字体名、大字号标题严格单调不倒挂、UI 壳层稳定、分设备独立偏好不互覆 |
| **J9** | **个人云隔离态前端巡检**（登录、只读厂商/槽位、微件沙箱运行、隐藏本机敏感按钮） | 必测 | 必测 | 个人云下无 403 死入口、字体切片单条 `immutable` 缓存、沙箱不透明源隔离 |
| **J10** | **交互韧性专项**（多标签/分屏/缩放同步/顶栏通知关闭/键盘与焦点回归） | 必测 | 按需 | 分屏切换保草稿、通知可关闭且不被顶栏遮挡、Esc 分层退出 |

> **Wave 2 移交 Wave 3 实拍重点清单（1440×900 + 390×844 · 浅/深色）**：
> 1. **隐匿按钮与恢复类目视觉核对（`W2-03` / `W2-04`）**：实拍检验 `OfflinePack`（`hidden` 按钮在非对应态彻底隐藏不占位）、`LeftConversationsDrawer` 删除二次确认栏（`.sn-btn-danger` 浅/深色红色警示对比度）、`StorageSettings` 底部目录操作按钮（`.sn-btn-outline`）、`ChatMistakeImportModal` 错误提示框（`.sn-journal-inline-error`）、`AudioOverviewView` 缓冲状态与 `FlashcardDeckView` 选入来源复选行（`.sn-forge-choice-hint`）。
> 2. **分屏 & 快捷键零串扰实测（`W2-05`）**：在桌面分屏同时打开「教学 PPT + 笔记（CodeMirror）」或「交互网页 + 弹窗」时，实操在笔记区输入空格/方向键及中文输入法组词，验证不误翻 PPT 页；在概念图谱画布（`.sn-kg-viewport`）内 `Ctrl+滚轮` 验证只缩放画布不改动全局 `uiScale`。
> 3. **快速切课防串写实操（`W2-02`）**：在两门课间快速切换收藏夹、精选报告、模拟试卷、教学 PPT、音频概览，确认无旧课内容回写或已删收藏回闪。
> 4. **窄屏 `390×844` 深浅色全巡检**：重点覆盖全部 9 类 Forge 创建配置区与设置中心所有 Tab，确认 `0px` 横向溢出、`0 console.error`、`0 pageerror`。

---

### Wave 4：独立盲审终审与统一收口交付

1. **独立只读终审**：由与开发/修复完全独立的只读审计角色，对整合分支的完整 `git diff main..HEAD` 执行交叉盲审与关键对抗复测（重点复核 Wave 1 安全/并发/回退改动与 Wave 2 跨端交互改动）。
2. **合理交付门槛（严禁陷入无限微调）**：
   - **必达硬门槛**：`0 P0`、`0 P1`、所有受影响后端 `pytest` / 前端 `tsc` + `Vitest` + 定向 Playwright E2E + `DesktopChecks` 全绿、Wave 3 关键截图目检无明显回归、全仓 `git diff` 隐私门禁 `0` 命中。
   - **P2 处理原则**：高性价比、低风险的 P2 随手修完；低收益或涉及大面积架构重构的 P2 统一登记至第 5.3 节“延后/不修台账”并阐明风险边界，不再无限拉长轮次。
3. **收口产物**：更新本文档动态进度与修复台账 → 确认工作树干净 → 汇报统一交付摘要（供后续决定合入与脱敏公开 PR 节奏，本分支严禁擅自合入或推送）。

---

## 5. 动态进度看板与发现 / 修复台账

### 5.1 阶段状态看板（Stage 1 – Stage 5）

| 阶段 | 范围 | 当前状态 | 负责波次 | 关键交付与验证基线 |
| :---: | --- | :---: | :---: | --- |
| **Stage 1** | 历史问题全景梳理、架构/测试盘点与排查总纲建档 | **已完成** | 基线筹备 | 本文档 `docs/quality-governance-2026-12.md` 已落盘分支 `neon/quality-governance-2026-12`（0 业务源码改动，0 隐私命中） |
| **Stage 2** | 后端核心、云端安全边界、数据完整性与 9 类 Forge 一致性排查修复 | **已完成** | Wave 1 | 完成 W1-A 至 W1-E 系统扫雷，实锤并根治 5 项 P1 缺陷，新增 `backend/tests/test_wave1_quality_governance.py`（32 用例全绿），受影响 21 组后端离线回归全绿，0 隐私命中 |
| **Stage 3** | 前端逻辑竞态、CSS/交互卫生、死代码评估与桌面/安卓壳核查 | **已完成** | Wave 2 | 完成 W2-A 至 W2-F 全线核查，实锤并根治 3 项 P1 + 3 项 P2 缺陷（`W2-01`–`W2-06`），新增 `frontend/src/workspace/wave2QualityGovernance.test.tsx`（9 用例）；`tsc --noEmit` 0 错、全量 Vitest `81` 文件 `490/490` 全绿、隔离 Vite 构建通过、`dotnet build` 0 错 0 警、`DesktopChecks` `145/145` 全绿、`test_forge_content_containers_enforce_canvas_max_width` 绿灯，0 隐私命中 |
| **Stage 4** | 真实浏览器桌面/手机 × 浅/深色核心旅程 Playwright 实拍巡检与修补 | **已完成** | Wave 3 | 在完全隔离环境（随机回环端口、0 次真实 LLM 调用）跑通桌面 `1440×900` + 手机 `390×844` × 浅/深色 `72/72` 实测项，全程 `0 console.error`、`0 pageerror`、`0` 非预期 HTTP 4xx/5xx、`0px` 横向溢出；逐张目检 19 张关键截图，捕获并根治 1 项真实 P1 缺陷（`W3-01`）并重拍复检通过；新增 `wave3QualityGovernance.test.tsx`（4 用例），`tsc --noEmit` 0 错、全量 Vitest `82` 文件 `494/494` 全绿、隔离 Vite 构建通过、定向 Playwright E2E `3/3` 全绿，0 隐私命中 |
| **Stage 5** | 独立只读盲审终审、返工清零与收口交付 | **返工已完成，待复核转 GO** | Wave 4 | 独立盲审捕获 2 项 P1（`AUD-P1-01..02`）与 4 项 P2（`AUD-P2-01..04`），已一次性全部修透并补齐永久回归；后端 6 套核心回归 `178/178` 全绿（含 `test_wave1_quality_governance.py` `36/36` 及 2 项 Playwright 栅格导出）、前端 `tsc --noEmit` 0 错、全量 Vitest `82` 文件 `497/497` 全绿、隔离 Vite 构建通过，0 隐私命中 |

### 5.2 已确认问题与修复台账（供 Wave 1–4 实时追加）

| 编号 | 波次 | 级别 | 模块与文件 | 现象与根因 | 同类入口核查结果 | 修复提交 | 自动化/实测验证证据 | 状态 |
| :---: | :---: | :---: | --- | --- | --- | :---: | --- | :---: |
| **W1-01** | Wave 1 | **P1** | 云端严格模式守卫<br>`backend/cloud/worker.py` | 严格云模式下，对话消息切换版本（`PATCH .../messages/:id/active-version`）与重新生成（`POST .../messages/:id/regenerate`）已在 `routes.py`（`COMMON_ROUTES`）与 `gateway.py`（`TURN`）显式放行，但 `worker.py` 的 `ALLOWED` 正则漏写该两个子路径，导致 `Guard.authorize` 静默返回 `403`。 | 核查全部 274 条 `/api/v1/*` 路由：`COMMON_ROUTES` vs `worker.ALLOWED` 仅此 2 处分叉；`query_params` 与网关黑名单 0 冲突；所有写路由 100% 挂载 `verify_workspace_action`；个人云放行路径与网关 `PATH`/`PERSONAL_SKILL_PATH` 0 冲突。 | Wave 1 提交 | `test_wave1_quality_governance.py::test_all_api_routes_gateway_guard_and_csrf_invariants` & `test_strict_gateway_and_guard_allow_regenerate_and_active_version`（真实 `Gateway+Guard` 离线全栈验证通过）；`test_cloud.py`、`test_personal_permissions_pr2.py`、`test_personal_sandbox_pr1.py` 全绿 | **已修复** |
| **W1-02** | Wave 1 | **P1** | Forge 内存任务队列<br>`backend/workspace/forge/jobs.py` | ① `api_list_forge_jobs` 为同步路由（运行在 AnyIO 线程池），而 `start_job`/`cancel_job`/`dismiss_job` 在事件循环无锁读写 `self._jobs`/`self._tasks`，高并发下可能触发字典遍历修改异常；② 任务被 `cancel_job`/`dismiss_job` 标记取消后，`_execute_job` 收尾或捕获 `WorkspaceError`/`Exception` 及 `on_chapter_done` 未复核终态，可将 `cancelled` 覆写为 `completed`/`failed`；③ `rec.error_message` 直接回传原始 `exc.message`，个人云下存在路径/密钥泄漏风险。 | 对照 `batch_service.py` 逐项复核：`get_job`/`cancel_job`/`dismiss_job`/`retry_job` 均已先校验 `rec.notebook_id == notebook_id`（无跨课 IDOR）；本次统一加 `threading.RLock()`、收尾守卫与 `sanitize_error_text()` 脱敏。 | Wave 1 提交 | `test_wave1_quality_governance.py::test_forge_job_manager_cross_notebook_isolation_and_cancel_race` & `test_forge_job_manager_error_redaction_and_thread_safe_listing` 通过；`test_forge_batch_queue.py`、`test_forge_audit_fixes.py`、`test_forge_ux_remediation.py` 全绿 | **已修复** |
| **W1-03** | Wave 1 | **P1** | 全 9 类 Forge & 概念图谱入参<br>`forge/{models,audio_service,book_service,ppt_service}.py`、`concept_graph.py` | PR `#9`/`#10` 仅给 `ForgeEvidenceCoverageRequest` 和 `ForgeBatchCreateRequest` 补齐 `max_length=200`，其余全部 9 类 Forge 生成/大纲请求模型（`source_ids`、`conversation_ids`、`mistake_ids`、`chapter_ids`、`sections`）及 `GenerateConceptGraphPayload`/`EnrichConceptNodesPayload` 均遗漏长度上限；`book_service`、`ppt_service`、`concept_graph` 直接展开 SQL `IN (?,...)`，超限会撞穿 `SQLITE_MAX_VARIABLE_NUMBER` 返回 `HTTP 500`。 | AST+Pydantic 普查全站 116 个请求模型：统一为全部 9 类 Forge 及概念图谱 ID 列表补齐 `max_length=200`（章节 ID `max_length=60`、试卷大题 `max_length=30`、标签 `max_length=32`），并在直接拼 `IN` 的 SQL 入口增加防御性截断；同步核验全部 22 处 `collect_course_evidence` 调用 100% 透传 `budget=`（无回归）。 | Wave 1 提交 | `test_wave1_quality_governance.py::test_forge_and_concept_graph_reject_oversized_id_lists`（24 组参数化 422 校验）& `test_all_forge_collect_course_evidence_calls_pass_budget` 通过；`test_forge_grounding_and_auto_quiz.py`、`test_v2_6b_study_book.py`、`test_v2_5_adaptive_memory_and_paths.py` 全绿 | **已修复** |
| **W1-04** | Wave 1 | **P1** | 错误路径/凭据脱敏边界<br>`common.py`、`forge/batch_service.py`、`forge/jobs.py`、`parsers/{image_parser,optional_parsers,spreadsheet}.py`、`office_preview.py` | ① 图片/表格/MarkItDown/Docling 解析器与 Office 预览初始化在 `WorkspaceError` 中直接拼接原始 `{exc}`/`{err}`，可能将本机绝对路径写入 `sources.index_error` 或透传至云端；② `batch_service.sanitize_batch_text` 未覆盖混合斜杠 UNC 路径（`/\host\share`、`\/host/share`）及引号包裹的含空格 Windows 文件名；③ `handle_workspace_error` 缺少云端兜底脱敏。 | 在 `common.py` 沉淀共享线性时间 `sanitize_error_text()`，覆盖普通/引号含空格 Windows 路径、标准与混合斜杠 UNC 路径、POSIX 本地路径及密钥 Token；接入上述 6 处入口并在 `policy.CLOUD` 下由 `handle_workspace_error` 兜底脱敏，同时保留本机单机 200 正常路径接口不变。 | Wave 1 提交 | `test_wave1_quality_governance.py::test_sanitize_error_text_redacts_paths_and_secrets_in_linear_time` 通过；`test_workspace_office_preview.py`、`test_workspace_sheets.py`、`test_multimodal_extract_and_evidence.py`、`test_large_files_and_mineru_formats.py` 全绿 | **已修复** |
| **W1-05** | Wave 1 | **P1** | Typst 编译器与 HTML 打包器正则 ReDoS<br>`forge/typst_compiler.py`、`forge/html_bundler.py` | 131 个预编译正则与 138 处内联正则压测定位出 10 处真实 $O(N^2)$ 回溯缺陷（`_TRAILING_ANSWER_BLANK_RE`、`_TRAILING_SCORE_DOTS_RE`、`_INLINE_CITATION_NOISE_RE`、`_split_section_heading` 3 处、`_extract_safe_svg_css_rules`、`_infer_standard_subject_footer`、`strip_inline_citation_noise`、`教师解析版` 替换及 `heal_source_html` 的 `<`/`>` 修复），在 `N=3,000` 空白/符号输入下耗时 50–206ms，在 `N=15,000` 下触发数秒级阻塞。 | 全部 10 处改写为等价线性时间正则（前瞻/否定后行断言或消除相邻重叠量词），其余 17 个模块正则均已压测无超线性回溯。 | Wave 1 提交 | `test_wave1_quality_governance.py::test_typst_and_html_bundler_hardened_regexes_linear_and_accurate`（全量功能等价 + `N=20,000` 组合总耗时 `< 80ms`）通过；`test_forge_typst_pdf.py` 全绿 | **已修复** |
| **W2-01** | Wave 2 | **P2** | 阅读宽度契约测试漂移<br>`backend/tests/test_v2_6d_multimedia.py` | 经提交历史核证，分屏容器刻意移除了 `workspace.css` 中强制覆写 `--sn-reading-max-width: 100%` 的旧规则，改为继承用户偏好并在窄栏自然收缩；该后端静态测试仍断言旧文本导致失败（Wave 1 移交项 `DEF-05`）。 | 核查 `preferences.ts`、`workspace.css`、`desktop.css` 与 `forge.css`：全部阅读容器仍绑定 `var(--sn-reading-max-width)`，`full` 模式由 `preferences.ts` 输出 `"100%"`（`workspaceModels.test.ts` 已验）。 | Wave 2 提交 | 隔离 `pytest backend/tests/test_v2_6d_multimedia.py -k test_forge_content_containers_enforce_canvas_max_width` 通过（1 passed） | **已修复** |
| **W2-02** | Wave 2 | **P1** | 5 类 Forge 切课异步竞态与缓存失步<br>`forge/{Bookmarks,CuratedReport,ExamPaper,Presentation,AudioOverview}View.tsx`、`useWorkspacePreferences.ts` | ① 上述 5 个 Forge 视图主列表加载器缺少请求序号/卸载守卫，快速切课 `A → B` 时慢回包 `A` 会覆盖当前课程 `B` 的列表与选中项；② `BookmarksView` 与 `CuratedReportView` 删除/新建/修订后未同步模块级内存缓存，切回时短暂闪现旧数据；③ `AudioOverviewView.handlePreviewVoice` 缺少代次守卫，卸载或切换音色后迟到试听仍可触发播放；④ `useWorkspacePreferences.copyDesktopAppearance` 未校验跨 `640px` 档位切换代次。 | 横向核查全部 14 个 Forge/Studio 视图：其余 9 个（测验/闪卡/交互网页/导图/精讲教材/错题本/学情/课程记忆/批量进度面板）均已有 `seq`/`AbortController`/`cancelled` 守卫；本次将漏网的 5 视图及偏好复制全部补齐。 | Wave 2 提交 | `wave2QualityGovernance.test.tsx` 5 项跨课乱序与缓存同步单测全绿；全量 Vitest `81` 文件 `490/490` 通过 | **已修复** |
| **W2-03** | Wave 2 | **P1** | 全局 `[hidden]` 被 `display` 规则覆写<br>`frontend/src/workspace/workspace.css` | 站内 `.sn-workspace .sn-btn { display: inline-flex }` 等规则优先级高于浏览器默认 `[hidden] { display: none }`，导致 `OfflinePack.tsx` 中带 `hidden={...}` 的 `.sn-btn` 按钮在隐藏态仍可见渲染；此前仅有 `.header-fold` 与 `.sn-audio-models-body` 局部打补丁。 | 全仓扫描全部 16 处真实 HTML `hidden={...}`（排除 `aria-hidden`），确认均意在隐藏；在 `workspace.css` 顶层统一增加 `.sn-workspace [hidden] { display: none !important; }` 根治同类缺陷。 | Wave 2 提交 | `wave2QualityGovernance.test.tsx` CSS 门禁断言通过；全量 Vitest `490/490` 与隔离 Vite 构建通过 | **已修复** |
| **W2-04** | Wave 2 | **P2** | 6 处缺失 CSS 类导致错误提示/危险按钮失样<br>`workspace.css`、`journal/journal.css`、`forge/forge.css` | 交叉扫描 43 个 CSS 文件（2,879 定义类）与全量 TSX 静态类名，定位 6 处实际影响视觉与交互反馈的未定义类：`.sn-btn-danger`（会话删除确认按钮失红）、`.sn-btn-outline`（存储目录操作按钮）、`.sn-journal-inline-error`（聊天导入错题弹窗报错无框无底色）、`.sn-forge-notice`（音频缓冲提示）、`.sn-reader-status`（HTML 沙箱加载态）、`.sn-forge-choice-hint`（闪卡选入来源复选行）。 | 全部基于既有 `--sn-*` 浅/深色主题变量补齐样式，确保暗色模式对比度达标；其余仅作语义钩子且已有基类的类名不动。 | Wave 2 提交 | `wave2QualityGovernance.test.tsx` CSS 存在性断言通过；隔离 Vite 构建通过 | **已修复** |
| **W2-05** | Wave 2 | **P1** | Forge 阅读器快捷键/分屏/IME/模态框冲突与缩放白名单遗漏<br>`forge/{Presentation,InteractiveHtml}View.tsx`、`BookPaginatedReader.tsx`、`useGlobalUiZoom.ts` | ① `PresentationView` 全局 `keydown` 未检查 `defaultPrevented`、`isComposing`/`keyCode===229`、修饰键、`contenteditable`（导致分屏编辑 CodeMirror 笔记按空格/方向键误翻 PPT）、弹窗打开态与分屏焦点归属，且全屏 `Escape` 未 `preventDefault()`；② `InteractiveHtmlView` `F` 全屏键缺少 `defaultPrevented`/IME/弹窗守卫且 `Escape` 未 `preventDefault()`；③ `BookPaginatedReader` 翻页键缺少 IME 守卫；④ `useGlobalUiZoom` 的 `LOCAL_WHEEL_ZOOM_SELECTOR` 漏了概念图谱 `.sn-kg-viewport`，`LOCAL_PINCH_CANVAS_SELECTOR` 漏了 `.sn-html-view.is-fullscreen`。 | 逐一审计全仓 58 处 `keydown`/`wheel`/`touch*`/`selectionchange`/`message` 监听器，确认其余入口（`FlashcardDeckView`、`AutoGrowTextarea`、`MermaidDiagramView`、`WidgetSandboxFrame`、`HtmlSandboxFrame` 等）清理与守卫完整。 | Wave 2 提交 | `wave2QualityGovernance.test.tsx` 3 项键盘/IME/弹窗/缩放选择器回归全绿；`useGlobalUiZoom.test.tsx` `12/12` 通过 | **已修复** |
| **W2-06** | Wave 2 | **P2** | 桌面 C# 壳下载关闭竞态与托盘 GDI 句柄泄漏<br>`desktop/{Downloads,Switching,MainWindow}.cs` | ① `Downloads.cs` 的 `StartDownload` 在窗口关闭/销毁态仍直接调用 `BeginInvoke`，可能抛 `InvalidOperationException` 并泄漏 WebView2 deferral，且 `Allowed()` 未判 `!view.IsDisposed && view.CoreWebView2 != null`；② `Switching.cs` 托盘菜单 `SizeChanged` 每次重设 `menu.Region = new Region(path)` 未释放旧 `Region`（GDI 句柄泄漏）；③ `MainWindow.Dispose` 未显式释放 `tray.ContextMenuStrip`。 | 逐行审阅全部 12 个 C# 源码文件（`2,124` 行）：`ZoomPolicy`、`ContextMenuPolicy`、`WebProxyOptions`、`Links`、`DesktopCommands`、`Backend`、`HostMode`、`PersonalStartup`、`Program` 均无其它边界缺陷。 | Wave 2 提交 | `dotnet build desktop/ExamNotebook.csproj -c Release`（0 错 0 警）+ 隔离运行 `DesktopChecks` **`145/145` PASS** | **已修复** |
| **W3-01** | Wave 3 | **P1** | Forge 视图 `refreshNonce > 0` 或静默刷新抢占致永久骨架屏<br>`forge/{Presentation,AudioOverview,ExamPaper,CuratedReport,InteractiveQuiz}View.tsx` | Wave 3 真实浏览器分屏（教学 PPT + 笔记）与模拟试卷实拍中，首次实锤捕获左侧 PPT 与试卷视图永久卡死在 3 条灰色加载骨架屏。根因：① `PresentationView`、`AudioOverviewView`、`ExamPaperView` 的 `finally` 块在 `W2-02` 加入序号守卫时保留了 `!opts?.silent &&` 条件；② 组件在工作区 `refreshNonce > 0` 状态下挂载时，首挂 Effect 1 触发非静默加载（`setLoading(true)`），同帧 Effect 2 因 `refreshNonce > 0` 立刻触发 `silent: true` 刷新并递增 `seq`，导致 Call 1 退出时因 `seq` 过期跳过 `setLoading(false)`，而 Call 2 退出时又因 `opts.silent === true` 跳过 `setLoading(false)`，最终 `loading` 永久保持 `true`。 | 横向核查全部 9 类 Forge 视图：`CuratedReportView`、`InteractiveQuizView`、`MindMapView`、`StudyBookView` 均在 `finally` 中不以 `!opts?.silent` 拦截 `setLoading(false)`；本次统一移除 `PresentationView` / `AudioOverviewView` / `ExamPaperView` `finally` 中的 `!opts?.silent` 限制，并为 5 个带 `refreshNonce` 的视图（`Presentation`/`AudioOverview`/`ExamPaper`/`CuratedReport`/`InteractiveQuiz`）统一引入 `lastRefreshNonceRef` 避免首挂重复请求与覆写 `focusMode="create"`。 | Wave 3 提交 | 隔离构建后重拍 `08-desktop-light-split-ppt-notes.png`（PPT 1/3 页与笔记分屏渲染正常且输入不串页）、`04-desktop-light-forge-batch-modal.png`（模拟试卷与批量弹窗正常）、`05-desktop-dark-forge-audio.png`（暗色音频概览正常）；新增 `wave3QualityGovernance.test.tsx`（4 用例全绿）；全量 Vitest `82` 文件 `494/494` 通过、定向 Playwright E2E `3/3` 通过 | **已修复** |
| **AUD-P1-01** | Wave 4 终审返工 | **P1** | Typst 末尾答题空位剥离 ReDoS<br>`backend/workspace/forge/typst_compiler.py` | 独立盲审对抗探针发现 `_TRAILING_ANSWER_BLANK_RE` 在外层重复组 `(?: ... )+$` 中前后空白量词重叠，面对 `"答：____ " * 22 + "!"` 退化为 $O(2^N)$ 指数回溯（阻塞 2.22s），面对无空格重复退化为 $O(N^2)$。 | 核查 `typst_compiler.py` 全部调用点（`L1225`、`_clean_question_stem` 与 `L2364` 段落剥离）：统一改为从字符串末尾反向单遍扫描的 `_strip_trailing_answer_blanks()` 严格 $O(N)$ 实现，并将 `_TRAILING_ANSWER_BLANK_RE` 收敛为无外层重复的单段末尾锚定正则。 | Wave 4 返工提交 | `test_wave1_quality_governance.py::test_typst_and_html_bundler_hardened_regexes_linear_and_accurate` 新增正常单/多段剥离与 `"答：____ " * 5000 + "!"`、`"答：____" * 5000 + "!"`、`5000` 全匹配均 `< 50 ms` 断言；`test_forge_typst_pdf.py` 全绿 | **已修复** |
| **AUD-P1-02** | Wave 4 终审返工 | **P1** | 交互式网页详情加载乱序覆写<br>`frontend/src/workspace/forge/InteractiveHtmlView.tsx` | 独立盲审捕获 `loadArtifactDetail` 缺少请求序号与当前课程守卫，快速切换 `focusAssetId` 或版本时，晚返回的旧详情请求会无条件覆写 `activeArtifact`、`viewingRevision` 与 `onTargetTitle`。 | 逐一核查全部 6 处 `loadArtifactDetail` 调用点及修改/恢复/复检/删除状态写回：补齐 `detailSeqRef` 与 `activeNotebookIdRef`（含切课与卸载清理递增），在异步返回/异常后均执行代次与课程双校验，并给按钮直调入口补齐 `.catch` 错误提示。 | Wave 4 返工提交 | `wave2QualityGovernance.test.tsx` 新增 `focusAssetId="html-1"` 慢于 `"html-2"` 返回不覆写回归用例（`10/10` 全绿）；全量 Vitest `82` 文件 `497/497` 通过 | **已修复** |
| **AUD-P2-01** | Wave 4 终审返工 | **P2** | 兄弟 Forge 视图首挂重复拉取去重<br>`forge/{FlashcardDeck,StudyBook}View.tsx` | 两个视图均无骨架屏卡死，但未引入 `lastRefreshNonceRef`，当工作区 `refreshNonce > 0` 时首次挂载会双发列表请求；且 `StudyBookView` Effect 2 未兜底 `recent`。 | 与其余 5 个带 `refreshNonce` 视图拉齐：补齐 `lastRefreshNonceRef` 首挂去重，并为 `StudyBookView` Effect 2 补充 `preferId: activeBookId ?? focusAssetId ?? recent`。 | Wave 4 返工提交 | `wave3QualityGovernance.test.tsx` 新增 `FlashcardDeckView` 与 `StudyBookView` `refreshNonce > 0` 首挂单次请求与加载结束断言（`6/6` 全绿） | **已修复** |
| **AUD-P2-02** | Wave 4 终审返工 | **P2** | 无引号路径同行含 `/` 过度吞掉中文报错<br>`backend/workspace/common.py` | `_WIN_PATH_RE` 与 `_UNC_PATH_RE` 在允许目录段含空格时同时把 `/` 视为分隔符，导致无引号路径后同行出现 `a/b` 或 `HTTP/1.1` 时将中间中文报错一并吞掉。 | 拆分反斜杠与正斜杠分支：反斜杠路径与 UNC 路径仅在非空白词间以空格拼接且须以 `\` 结尾，正斜杠无引号路径仅匹配连续非空段；保留带引号含空格路径、无引号含空格反斜杠路径及 UNC 完整脱敏，且全组压测 `< 5 ms` 线性完成。 | Wave 4 返工提交 | `test_wave1_quality_governance.py::test_sanitize_error_text_redacts_paths_and_secrets_in_linear_time` 补齐 6 组可读性/含空格/UNC 断言与 4 组 `< 5 ms` 线性压测全绿 | **已修复** |
| **AUD-P2-03** | Wave 4 终审返工 | **P2** | 次级请求模型列表长度上限补齐<br>`forge/{models,book_service}.py` | `FlashcardCreateRequest.tags`、`FlashcardUpdateRequest.tags`、`BookmarkCreateRequest.tags` 与 `BookReaderStatePatchRequest.completed_chapters` 未设 `max_length`。 | 统一为 3 处 `tags` 增设 `max_length=50`，为 `completed_chapters` 增设 `max_length=200`。 | Wave 4 返工提交 | `test_wave1_quality_governance.py::test_forge_and_concept_graph_reject_oversized_id_lists` 扩展至 `28` 组参数化（含临界放行 + 超限 1 项 `ValidationError`/422 拒收）全绿 | **已修复** |
| **AUD-P2-04** | Wave 4 终审返工 | **P2** | 错题本文件夹概览态加载态顺序卫生<br>`frontend/src/workspace/forge/MistakeBookView.tsx` | `useEffect` 先调用 `setLoading(true)` 再判断 `if (folderSummary) return`，导致文件夹概览态下内部 `loading` 状态残留为 `true`。 | 将 `if (folderSummary) { setLoading(false); return }` 提前至 `setLoading(true)` 之前，确保退出列表态进入概览态时立即归位。 | Wave 4 返工提交 | `tsc --noEmit` 0 错，全量 Vitest `82` 文件 `497/497` 全绿，隔离 Vite 构建通过 | **已修复** |

### 5.2.1 Wave 3 真实浏览器多端多主题实测与 19 张截图目检汇总（脱敏）

- **实测覆盖与量化结果**：在 100% 隔离的本地构建与隔离 SQLite（随机回环端口、四项隔离环境变量、`EXAMNOTEBOOK_WORKSPACE_RESPONSES=0`、0 次真实 LLM 调用）下执行完整 Playwright 巡检，共 **`72/72`** 项检查全通过；全程 **`0 console.error`**、**`0 pageerror`**、**`0`** 非预期 HTTP `4xx/5xx`；桌面 `1440×900` 与手机 `390×844` 全部页面/弹窗/9 类 Forge 配置与设置页横向溢出均为 **`0px`**（`scrollWidth === clientWidth`）。
- **关键交互专项实证**：① 概念图谱 `.sn-kg-viewport` 内 `Ctrl+滚轮` 仅缩放画布不改变全局 `uiScale`（`before=1, afterKg=1`），外围来源栏 `Ctrl+滚轮` 同步放大至 `1.1` 并实时反映至设置页 `110%`；② 桌面左右分屏（教学 PPT + CodeMirror 笔记）在笔记编辑区连续按 `ArrowRight`/`Space` 并输入中文，PPT 稳定停留 `第 1 / 3 页` 零串键；③ 快速跨课切换（收藏夹）隔离无串写；④ 手机端 `390×844` 来源页 `touch-action: pan-x pan-y` 生效、`.sn-workspace button.sn-btn[hidden]` 计算样式严格为 `display: none` 且高度 `0px`（验证 `W2-03`）；⑤ 设置中心外观页展示真实字体名（`Times New Roman`、`Outfit`、`Segoe UI / SF Pro`、`Cascadia Mono / Consolas`）与分设备作用域提示，手机端独立展示「从电脑端复制外观」与「恢复此设备默认」。
- **逐张目检截图清单（均存仓库外，仅记脱敏文件名与目检结论）**：
  - 桌面 `1440×900` 浅/深色（11 张）：`01-desktop-light-starthub.png`（课程首页/三栏布局清晰无溢出）、`02-desktop-light-chat.png`（主对话表格/Shiki 代码/KaTeX 公式/多行输入框正常）、`03-desktop-dark-chat-danger.png`（真深色 `#1b2424` 纸面对比度佳、会话删除确认 `.sn-btn-danger` 暗红警示清晰）、`04-desktop-light-forge-batch-modal.png`（修复 `W3-01` 后模拟试卷配置与批量生成弹窗布局整齐）、`05-desktop-dark-forge-audio.png`（修复 `W3-01` 后暗色音频概览配置与右侧预览对比度清晰）、`06-desktop-light-concept-graph.png` 与 `07-desktop-dark-concept-graph.png`（概念图谱浅/深色六节点四色与连线清晰可读）、`08-desktop-light-split-ppt-notes.png`（修复 `W3-01` 后重拍：左栏 PPT 第 1/3 页完整渲染、右栏笔记输入零串页）、`09-desktop-light-settings-appearance.png` 与 `10-desktop-dark-settings-appearance.png`（真实字体名预览与深色设置对比度达标）、`11-desktop-dark-settings-storage.png`（暗色存储页 `.sn-btn-outline` 边框与文字清晰）。
  - 手机 `390×844` 浅/深色（8 张）：`12-mobile-light-sources.png` 与 `16-mobile-dark-sources.png`（来源页与底栏浅/深色零溢出）、`14-mobile-light-chat-selection.png` 与 `15-mobile-dark-chat.png`（对话表格/代码/公式与底部输入栏清晰无遮挡）、`17-mobile-light-forge-studybook.png`（精讲教材折叠与展开零横向溢出）、`19-mobile-dark-settings-appearance.png`、`19b-mobile-dark-settings-scope-controls.png` 与 `20-mobile-light-settings-appearance.png`（深/浅色外观、强调色与手机独立作用域按钮无刺眼白块或低对比度文字）。

### 5.3 延后 / 不修项与风险说明台账（防过度工程化）

| 编号 | 发现波次 | 模块 | 问题描述 | 延后 / 不修理由 | 可控风险边界 | 复核触发条件 |
| :---: | :---: | --- | --- | --- | --- | --- |
| **DEF-01** | Stage 1 盘点 | 前端巨石文件（`Workspace.tsx`、`ConversationThreadView.tsx`、`StudyBookView.tsx`、`forge.css`） | 单文件超过 3,000–11,000 行，维护成本偏高 | 本轮目标为“稳健治理、不引入大面积回归风险”；无业务缺陷的纯机械拆文件风险大于收益 | 通过本轮补齐关键组件单测与静态类名检查控制回归风险 | 后续针对对应模块开展独立大重构专项（如 Issue `#1`/`#2`）时按模块拆分 |
| **DEF-02** | Stage 1 盘点 | `mobile-web/` Android APK 编译与真机实测 | 若当前执行机未配置 Android SDK / `adb`，无法现场重编 APK 或跑真机 | 仅针对本轮若未触碰 Android 原生代码可复用既有已签名正式 APK；源码契约仍做逐行静态审查 | 明确标注“未覆盖真机与 Gradle 编译”，不冒充实测 | 改动 `mobile-web/` 源码或发版涉及 Android 变更时在具备 SDK 的环境补验 |
| **DEF-03** | Wave 1 排查 | 后端 42 处单行清理/兜底 `except Exception` | AST 扫雷检出 `backend/cloud` 与 `backend/workspace` 共 42 处单行 `pass`/`return` 宽泛捕获 | 逐一核对均为安全的句柄关闭（`doc.close()`、`app.Quit()`、`p.unlink()`、`root.destroy()`）或明确的容错降级（损毁 JSON 恢复、可选依赖/自动同步跳过），未发现假成功或数据静默丢失 | 保留清理兜底避免破坏现有容错与资源回收稳定性，不做机械改写 | 新增核心写事务或关键业务分支时按规避免吞错 |
| **DEF-04** | Wave 1 排查 | `backend/workspace/db.py`、`settings.py`、`preferences.py`、`local_cli.py`、`web_search.py` | 经隔离实测验证无缺陷项汇总 | ① 新库 `PRAGMA integrity_check=ok`、`foreign_key_check=[]`、`foreign_keys=1`，63 张表外键级联一致（仅 `source_cleanup_jobs` 与 `source_mineru_pdf_parts` 按设计独立存在）；② `desktop_preferences_v1` 镜像已剥离 `pdfFlowSize` 兼容 `v1.0.5` `extra="forbid"` 冷回退；③ `GenerationParams` 已拒收 `NaN`/`Inf`；④ `agy_cli` 进程级并发锁与 `/usage` singleflight、`web_search` 公网出站守卫及 `parsers` 云端密钥/地址隐藏均核验正常 | 已由 `test_wave1_quality_governance.py` 与既有隔离回归测试固化基线 | 后续修改数据库迁移、持久化键或并发模型时复核 |
| **DEF-05** | Wave 1 复跑发现 | `test_v2_6d_multimedia.py::test_forge_content_containers_enforce_canvas_max_width`（前端 `workspace.css` 基线漂移） | Wave 1 移交项：经 Wave 2 核证为过时测试断言，已由 `W2-01` 修复并绿灯通过（1 passed）；另依赖本地 `katex`/Playwright 的 5 个导出用例按需在 Wave 3 浏览器环境覆盖 | **已闭环（`W2-01`）** | 无遗留风险 | 已闭环 |
| **DEF-06** | Wave 2 排查 | 存储隔离、ObjectURL、沙箱、死代码与 Android 壳核验无缺陷汇总 | ① 全仓裸 `localStorage`/`sessionStorage` 均为预认证宿主绑定、设备级离线暂存或一次性旧键迁移，0 漏隔离业务键；② 全仓 12 文件 `createObjectURL` 与 `revokeObjectURL` 100% 配对；③ 9 类 Forge 移动端折叠态均不再卸载 `<ForgeModelPicker>`；④ `WidgetSandboxFrame`/`HtmlSandboxFrame` 严格执行 `sandbox="allow-scripts"` 与 `ev.source` 校验；⑤ `MarketChart.tsx`（懒加载）与 `RetrievalTracePill.tsx`（单测覆盖）均非无主死代码不误删；⑥ `mobile-web/`（11 个 Java 文件 + `export.js` + `offline-reader.html`）经逐行静态审阅，与前端 `androidKeystore.ts`/`readerSession.ts` 事件、消息协议、防缩放及 CSP 完全对齐 | 无真实缺陷项不做过度重构；Android 壳因无本地 SDK 仅完成静态审阅，不触碰原生代码以复用现行已签名 APK | 前端与桌面均已有 `tsc`/Vitest/`DesktopChecks` 覆盖；Android 未执行 Gradle 编译与真机实测（同 `DEF-02`） | 后续改动 Android 壳或新增全局事件/存储键时复核 |

---

## 6. 测试盲区与验收基线清单

### 6.1 当前自动化测试资产盘点
- **Backend pytest**：`87` 文件、`828` 个测试函数（覆盖存储迁移、云端/个人模式、Provider Hub、本地 CLI、10 情境混合检索、V2-6a/b/c/d Forge、Obsidian、隔离守卫等）。
- **Frontend Vitest**：`80` 文件、`430` 个用例（覆盖 Markdown/LaTeX/SVG、V4 渲染与流式分段、划词、标签分屏、全局缩放、分设备偏好、字体目录等）。
- **Frontend Playwright E2E**：`71` 文件、`251` 个用例（覆盖工作台基础、PDF/Office 阅读、分屏、离线缓存、移动滚动/防误捏合/导出、个人云沙箱、排版比例尺等）。
- **Desktop & Mobile**：`DesktopChecks`（`145` 项 C# 断言 + `smoke.py` + `check_runtime.py`）；Android `6` 个 Java 测试类（`NativeUiTest`、`KeystoreVaultTest`、`BindVerifierTest`、`QrAddressTest`、`ExportFileTest`、`OriginTest`）。

### 6.2 重点测试盲区与“假安全区”（Wave 1–3 优先补齐）
1. **网关全栈透传盲区（高危假安全区）**：多处个人云测试仅断言 `routes.permitted()`，未经过真实 `Gateway` + `Guard`（漏检 query 黑名单、响应头覆盖、HMAC 验签与方法拦截）。→ **Wave 1 已补齐**（`test_wave1_quality_governance.py` 全路由契约断言 + 真实 `Gateway + Guard` 严格模式端到端回归）。
2. **向后/冷回退反序列化盲区**：新版本写入 `workspace_settings` 后，缺少“以旧版 `extra="forbid"` 模型回读验证不崩 500”的契约约束检查。→ **Wave 1 已补齐**（`test_desktop_preferences_mirror_remains_v105_extra_forbid_compatible`）。
3. **跨课程并发与生命周期对抗盲区**：`ForgeJobManager`（`jobs.py`）与后台异步线程缺少运行中跨课取消、取消/终态竞态及多线程并发读压测。→ **Wave 1 已补齐**（`test_forge_job_manager_cross_notebook_isolation_and_cancel_race`、`test_forge_job_manager_error_redaction_and_thread_safe_listing`）。
4. **9 类 Forge 横向一致性盲区**：缺少参数化矩阵测试一次性校验全 9 类 Forge 的 `budget` 透传、ID 列表超限 `422` 与错误脱敏。→ **Wave 1 已补齐**（24 组参数化超限校验 + 全量 AST `budget=` 守卫 + `sanitize_error_text` 与 ReDoS 线性耗时回归）。
5. **前端视图组件单测稀疏区**：`studio/`、`forge/`（报告/试卷/PPT/音频/收藏夹/交互网页）、`settings/`。→ **Wave 2 已针对 6 个核心 Forge 视图补齐跨课竞态、缓存同步与键盘冲突 Vitest 用例**（`wave2QualityGovernance.test.tsx`，全量 Vitest 提升至 `81` 文件 `490` 用例）。
6. **CSS 未定义类名与 `[hidden]` 覆写无门禁**：42K 行 CSS 曾出现未定义类与 `[hidden]` 被 `display: inline-flex` 覆写问题。→ **Wave 2 已在 `workspace.css` 落地全局 `.sn-workspace [hidden]` 保护并由 `wave2QualityGovernance.test.tsx` 固化门禁**。
7. **多监听器冲突盲区**：全局快捷键/缩放/划词/灯箱/全屏沙箱同时激活时的组合交互仅靠单点修复，缺少组合键盘/滚轮/触控回归。→ **Wave 2 已补齐 PPT/交互网页/图谱缩放冲突组合回归**。
8. **真实浏览器 390px + 浅深色视觉全链路覆盖不均**：既有 E2E 偏重单特性回归，缺少覆盖全部 9 类 Forge 创建页与全设置页在 `390×844` 浅/深色下的系统性巡检。→ **Wave 3 & Wave 4 返工已完成**（桌面 `1440×900` + 手机 `390×844` × 浅/深色 `72/72` 项实测、19 张关键截图逐张目检、根治实测捕获的 `W3-01` 与盲审捕获的 `AUD-P1-01..02` / `AUD-P2-01..04`，永久回归提升至 `test_wave1_quality_governance.py` `36` 用例、`wave2QualityGovernance.test.tsx` `10` 用例、`wave3QualityGovernance.test.tsx` `6` 用例，全量 Vitest `82` 文件 `497/497` 全绿）。

### 6.3 离线隔离验收命令基线（示例使用占位隔离变量）

> 所有命令必须在仓库外独立临时目录执行，并同时配置四项隔离环境变量。

```powershell
# 1. 准备任务专属隔离环境变量（禁止指向真实用户目录）
$scratch = "<isolated-temp-dir>"
$env:EXAMNOTEBOOK_TEST_MODE = "1"
$env:LOCALAPPDATA = Join-Path $scratch "local"
$env:EXAMNOTEBOOK_CONFIG_DIR = Join-Path $scratch "config"
$env:EXAMNOTEBOOK_DATA_DIR = Join-Path $scratch "data"
$env:EXAMNOTEBOOK_WORKSPACE_RESPONSES = "0"

# 2. 后端定向 / 全量回归（使用 --basetemp 隔离）
.\.venv\Scripts\python.exe -X utf8 -m pytest -q -p no:cacheprovider --basetemp (Join-Path $scratch "pytest") backend/tests/<target_test>.py

# 3. 前端类型检查、单元测试与生产构建
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend test

# 4. Playwright 定向 E2E（指定空闲临时端口与隔离输出目录）
$env:EXAMNOTEBOOK_TEST_PORT = "<free-loopback-port>"
npm.cmd --prefix frontend run test:e2e -- tests/<target>.spec.ts --output (Join-Path $scratch "pw-out")

# 5. Desktop C# 壳构建与安全/策略检查
dotnet build desktop/ExamNotebook.csproj -c Release
dotnet run --project desktop/tests/DesktopChecks.csproj -c Release
```

---

## 7. 防误触与安全边界约束

1. **真实数据与日用实例零触碰红线**：
   - 严禁读取、写入、备份、清理或连接用户真实课程数据库、真实工作区目录、真实认证/密钥目录及本机日用运行实例。
   - 严禁占用或探测日用常驻服务端口；所有隔离服务与 Playwright 测试必须使用动态分配或任务专属临时回环端口。
2. **四项环境变量强制隔离铁闸**：
   - 任何涉及 `WorkspaceManager`、FastAPI `app`、SIWC 订阅或磁盘落盘的测试与只读/对抗探针脚本，**必须同时设置** `EXAMNOTEBOOK_TEST_MODE=1`、`EXAMNOTEBOOK_CONFIG_DIR`、`EXAMNOTEBOOK_DATA_DIR`、`LOCALAPPDATA` 全部指向当前任务临时目录，并在写入前校验实际数据路径严格位于该临时目录内。
   - 严禁仅设 `EXAMNOTEBOOK_DATA_DIR` 而漏设 `EXAMNOTEBOOK_CONFIG_DIR` 或 `LOCALAPPDATA`。
3. **模型调用与费用边界红线**：
   - 本治理专项原则上 **0 真实付费 LLM 调用**，全部功能与对抗验证使用离线确定性替身、本地 mock 上游与隔离合成夹具，测试环境强制设置 `EXAMNOTEBOOK_WORKSPACE_RESPONSES=0`。
   - 严禁在任何聚合 API 平台私自调用高价旗舰推理模型；如未来确需实模抽检，必须事先获明确授权并仅使用指定低价轻量模型。
4. **分支与发布安全红线**：
   - 全部治理工作仅在专用治理分支 `neon/quality-governance-2026-12` 推进；未经明确授权，**严禁合入 `main`、严禁推送任何远端分支、严禁修改正式发布版本号或日用安装包**。
   - 不删除任何既有正式回归测试，临时沙箱与多余截图在阶段验证后按规清理。
5. **0 隐私与可公开提交门禁**：
   - 所有写入仓库的文档、源码、注释、测试数据与提交信息必须保持 100% 脱敏：严禁出现本机盘符绝对路径、系统用户名、真实课程库名或讲义原文、私网域名与端口、个人邮箱、API Key / Token / 凭据样本及内部编排句柄 ID。
   - 每次提交前必须执行正则隐私门禁扫描，确认 **0 命中** 方可提交。
