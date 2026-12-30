# 前端基础组件库 (BioUI) 设计与全局复用重构留档

## 1. 背景与问题诊断

对 `src/web-next/src`（226 个 Vue SFC）进行全量 UI 模式审计发现：
- 项目此前无统一组件库概念与强制复用规范，虽已有 `global.css`、`workbench-shared.css`、`AnalysisWorkbenchShell.vue` 与 `SearchableSampleSelect.vue`，但在业务高速迭代过程中沉淀了大量跨模块重复 UI 代码：
  - **5 份重复排队卡片**（`Assembly/Annotation/PhageDiscovery/Structure/SyntenyQueueCard`，合计 1,314 行）；
  - **5 份重复运行进度与日志面板**（`Assembly/Annotation/PhageDiscovery/Structure/SyntenyProgress`，合计 1,199 行）；
  - **7 份独立分析/进化历史侧栏**，各自手写状态徽章、空状态、旋转动画与搜索/刷新栏；
  - **20+ 处独立与内联模态弹窗、4 处侧边抽屉**采用手写 `<div class="modal-backdrop">` / `drawer-overlay` 遮罩，缺少原生 `<dialog>` 顶层渲染、焦点管理与背景滚动阻断；
  - 15+ 处重复状态徽章、19+ 处自定义空态、14+ 处 KPI 统计条、8+ 处重复 `@keyframes spin`。

---

## 2. 组件库分层建设 (`BioUI`)

正式确立四层轻量基础组件库架构（详见 [frontend_component_library_spec.md](../../specs/frontend_component_library_spec.md)），并通过 [components/index.ts](../../../src/web-next/src/components/index.ts) 提供唯一导出索引：

1. **第 0 层（CSS Tokens & 全局动画，`assets/styles/global.css`）**：
   - 新增 `--status-{completed,running,queued,failed,paused,cancelled}-{bg,fg,border}` 语义状态色 Token；
   - 新增全站唯一共享动画 `@keyframes bio-spin` / `bio-pulse` / `bio-ring-pulse` 及 `prefers-reduced-motion` 降级。
2. **第 1 层（9 大高价值基础 UI 原语，`components/ui/`）**：
   - `BioDialog.vue`（原生 `<dialog>` + `safeShowModal` + `v-if="open"`/`mountWhenClosed` + KeepAlive 唤醒 + `titleId` + `teleport` + `dialogClass`/`surfaceClass` + `closedby="any"` 坐标回退 + jsdom Esc 回退 + `overscroll-behavior: contain`，严格遵守禁冗余 `role`/`aria-modal` 红线）；
   - `BioDrawer.vue`（左右侧边滑出抽屉，支持遮罩/Esc 关闭、`#header`/`#header-actions`/`#footer` 插槽与滚动链阻断）；
   - `BioAlertBanner.vue`（`info`/`warning`/`error`/`success` 四语义横幅，自动切换 `role="alert"` / `role="status"`）；
   - `BioCard.vue`（标准与可折叠面板卡片，带 `aria-expanded` 与 `toggleClass`）；
   - `BioStatusBadge.vue`、`BioEmptyState.vue`（含 `loader`/`document` 图标）、`BioMetricStrip.vue`（含 `valueTestId`）、`BioTabs.vue`（含 `sm`/`md` 尺寸）、`BioPagination.vue`（全站统一分页原语，支持 `-1` 全部展开、页码与紧凑双态）。
3. **第 2 层（5 大工作台模式标准件，`components/workbench/`）**：
   - 新增 `WorkbenchQueueCard.vue`、`WorkbenchProgressCard.vue`、`WorkbenchHistoryList.vue`、`WorkbenchHistoryCard.vue`，与既有 `AnalysisWorkbenchShell.vue` 共同构成工作台标准件套装。
4. **第 3 层（全站通用交互件与生信领域件）**：
   - 登记并固化既有唯一历史任务选择器 `SearchableSampleSelect.vue`（`dropdown` + `inline` 双形态）、`AppConfirmDialog.vue`、`SendToMenu.vue`、`UniversalUpload.vue`、`TaskSampleLinkBadge.vue`、`UnifiedBioInput.vue`、`ContigSelector.vue`、`BatchDirectoryPicker.vue`。

---

## 3. 三轮全局结构化复用重构落地范围

### 第一轮（Wave 1 – Wave 3：工作台模式套装与首批原语落地）
- **Wave 1 — 5 大工作台队列与进度全量收口**：
  - `Assembly/Annotation/PhageDiscovery/Structure/SyntenyQueueCard` 全部重构为 `WorkbenchQueueCard` 薄适配层；
  - `Assembly/Annotation/PhageDiscovery/Structure/SyntenyProgress` 全部重构为 `WorkbenchProgressCard` 薄适配层。
- **Wave 2 — 6 大分析工作台历史侧栏与共线性 KPI/Tabs 收口**：
  - `Assembly/Annotation/PhageDiscovery/Structure/SyntenyHistory` 全部复用 `WorkbenchHistoryList` + `WorkbenchHistoryCard`；
  - `PanGenomicsHistoryPanel` 在严格保持既有防压扁 CSS 契约的前提下接入 `BioStatusBadge` 与 `BioEmptyState`；
  - `SyntenyResults` 接入 `BioMetricStrip` + `BioTabs`，`SyntenySetup` 接入 `BioTabs`。
- **Wave 3 — 首批跨模块手写遮罩弹窗升级原生 `<dialog>`**：
  - `CleanupDialog`、`BlastDetailDialog`、`BlastVisualModal`、`SangonIgnoreModal`、`EditFreezerDialog` 全部切换至 `BioDialog`。

### 第二轮（Wave 4 – Wave 6：全站遮罩/抽屉清零、高频面板收口与规范强制固化）
- **Wave 4 — 全站侧边抽屉与残余手写遮罩弹窗彻底清零**：
  - **4 个侧边抽屉 -> `BioDrawer`**：`PhyloHistoryDrawer`、`DiversityHistoryDrawer`（+ `BioStatusBadge` / `BioEmptyState`）、`TaskCenterDrawer`（+ `BioStatusBadge` / `BioAlertBanner` / `BioEmptyState`）、`WorkspaceCocktailDeRedundancy` 证据决策抽屉；`GeneClusterDetailDrawer` 接入 `BioStatusBadge`。
  - **11 个独立手写弹窗 -> `BioDialog`**：`DiversityGroupModal`、`AllocationReceiptDialog`、`RemoteLoginQrModal`、`SangonAccountModal`（+ `BioAlertBanner` / `BioStatusBadge`）、`MailComposeModal`、`AddFreezerDialog`、`BatchImportDialog`、`PlateOrderDialog`、`BatchLinkTasksModal`（+ `BioEmptyState`）、`LysisLinkDialog`、`SampleDetailDialog`。
  - **5 个视图内联手写遮罩弹窗 -> `BioDialog`**：`UpdatePanel` 重启弹窗（+ `BioAlertBanner`）、`BatchSampleSelector` 样本批量选择弹窗、`MailAutoPipelineModule` 邮箱配置/授权码/批次重跑 3 弹窗。
  - **全仓清除剩余 4 处重复 `@keyframes spin`**：`UnifiedBioInput.vue`、`DictionaryPanel.vue`、`BlastResultsTable.vue`、`updatePanel.css`。
- **Wave 5 — 高频业务面板全面接入 BioUI**：
  - 共线性：`SyntenyResults`（告警 -> `BioAlertBanner`）、`SyntenyBlocksTable`（双子标签 -> `BioTabs`）；
  - 系统发育：`modules/phylo/components/HistoryPanel`（-> `WorkbenchHistoryList` + `WorkbenchHistoryCard`）、`DeliveryQcPanel`（-> `BioEmptyState` + `BioAlertBanner` + `BioStatusBadge`）、`DataIntakePanel`（-> `BioEmptyState` + `BioMetricStrip` + `BioAlertBanner`）、`ReferenceCurationPanel`（-> `BioAlertBanner` + `BioEmptyState`）；
  - 系统设置与 BLAST：`DbBackupPanel`（-> `BioTabs` + `BioStatusBadge` + `BioEmptyState`）、`CloudDbPanel`（-> `BioStatusBadge` + `BioAlertBanner`）、`BlastHistoryPanel`（-> `BioStatusBadge` + `BioEmptyState`）；
  - 科研绘图工坊：`SyntenyRibbonTool`（数据来源三切 -> `BioTabs variant="pill"`）。
- **Wave 6 — 开发规范硬约束与自动化静态守卫**：
  - 更新 [AGENTS.md](../../../AGENTS.md)（硬约束第 10 条）、[project-standards/SKILL.md](../../../.agents/skills/project-standards/SKILL.md)（前端契约第一条）与 [frontend_component_library_spec.md](../../specs/frontend_component_library_spec.md)（第 4 节「强制开发准入流程与缺件先确认协议」），强制后续开发必须先查先用 BioUI 组件库，组件库不存在或尚未开发时须先向用户确认方案；
  - 在 `bioUiLibrary.test.ts` 新增 5 项全仓静态扫描架构守卫（`index.ts` 全导出、原生 `<dialog>` 禁冗余 ARIA、禁伪 `<div role="dialog">`、禁新增手写 `modal-backdrop`/`modal-overlay`/`drawer-overlay`、禁重复 `@keyframes spin`）。

### 第三轮（Wave 7 – Wave 11：全站审查深化、外置 CSS 清零、新建 `BioPagination` 与全面收口）
- **Wave 7 — 外置 CSS 死样式与重复旋转动画彻底清零 + 守卫升级**：
  - 清除 5 处外置 `.css` 重复旋转动画并统一至 `global.css` 的 `bio-spin`（`databasePanel.css`、`annotationSetup.css`、`batchSampleSelector.css`、`genomeViewer.css`、`matrix.css`）；
  - 清除 7 处已迁弹窗/抽屉遗留的废弃遮罩死样式（`workbench-shared.css`、`group-modal.css`、`cocktailDeRedundancy.css`、`mailPipeline.css`、`PlateOrderDialog.css`、`LysisLinkDialog.css`、`batchSampleSelector.css`）；
  - 清理 `AddFreezerDialog.vue` 废弃 `100vw` 并将 `App.vue` 调整为 `100%`/`100dvh`；
  - 将 `bioUiLibrary.test.ts` 静态守卫扩展至全仓 `.css` 文件；在 `components/index.ts` 补充登记 `WorkbenchHubLayout` 与 `OperationOverlay`。
- **Wave 8 — 新增第 9 原语 `BioPagination.vue` 并统一全仓 8 个分页模块**：
  - 新增 `BioPagination.vue` 并在 `ui/index.ts` 与 `components/index.ts` 注册、补齐单测；
  - 全仓 8 个分页模块收口（`SangonMailRecords`、`MailAutoPipelineModule` 5 处、`Sangon16SPipelineModule` 2 处、`DictionaryPanel`、`AnnotationResults`、`DeconvResultsTable`、`MatchingModule`、`PhenotypeSimilarityPanel`），并物理删除冗余 `views/OtherTools/components/PaginationBar.vue`。
- **Wave 9 — 剩余 14 个原生 `<dialog>` 弹窗/抽屉全面统一至 `BioDialog` / `BioDrawer`**：
  - 扩展 `BioDialog` 支持 `mountWhenClosed`、`titleId` 与 KeepAlive `onActivated` 唤醒；
  - 12 个独立与内嵌原生 `<dialog>` 迁入 `BioDialog`（`CitationsDialog`、`LabelPrintQuickModal`、`LegacyClaimModal`、`MoveBoxesModal`、`SangonMailConfigModal`、`PhotoCropDialog`、`Protein3DViewerModal`、`PreservationWorkbenchModal`、`ConnectorConfigModal`、`EntityResolveModal`、`StepGroupingAndReview` 病原依据弹窗、`ConnectorsModule` 快照回看弹窗）；
  - 2 个原生 `<dialog>` 侧边抽屉迁入 `BioDrawer`（`SyncPreviewDrawer`、`AssayCellDrawer`）。
- **Wave 10 — 全站 KPI、告警横幅、状态徽章与 `BioCard` 全面落地**：
  - 自定义告警横幅全仓清零（0 残留，共 35 处统一使用 `BioAlertBanner`）；
  - 全部核心业务 KPI 指标栏迁入 `BioMetricStrip`（12 处：`AssemblyResults`、`AnnotationResults`、`PhageDiscoveryResults`、`StructureResults`、`StatisticsPanel`、`AnalyticsModule`、`CustomCoverageSimulator`、`CoverageAndBridgePanel`、`StepGroupingAndReview`、`SyncPreviewDrawer` 等）；
  - `BioCard` 消除零引用，落地 `ReferenceCurationPanel`、`SyntenySetup`、`AnnotationSetup` 3 处高频可折叠面板；
  - `BioStatusBadge` 扩展至 21 处（含 `PlateReadingBoard`、`BlastInputPanel`、`HeadlessBrowserPanel`、`AssemblyView` 等）。
- **Wave 11 — 高频页签（`BioTabs`）与空状态（`BioEmptyState`）全站收口**：
  - `BioTabs` 从 3 处扩展至 **39 处**（覆盖 `CatalogModule`、`MatchingModule`、`ConnectorsModule`、`MailAutoPipelineModule`、`StructureSetup`、`StructureResults`、`UnifiedBioInput`、`PathogenLibraryPanel`、`SampleDetailDialog`、`BatchLinkTasksModal`、`StrainImportPanel`、`LabelDataSourcePanel`、`GenusRulesPanel`、`StepAiKnowledgeReview`、`GenomeViewerModule`、`GapPredictionPanel`、`SentinelPanelDesigner`、`PlateReadingBoard`、`Sangon16SPipelineModule`、`PanGenomicsModule`、`PanGenomicsChordDiagram`、`BatchSampleSelector`、`PreservationWorkbenchModal`、`CustomCoverageSimulator`、`PhenotypeSimilarityPanel`、`AlignmentMap`、`PhyloReviewSidebar`、`PhyloTopBar`、`PanGenomicsHistoryPanel`、`StrainSidebar`、`TaskSampleLinkBadge`、`TreeViewport`、`BlastInputPanel`、`CoverageAndBridgePanel` 等），仅保留 4 处合理特例（`AuthGateOverlay`、`CitationsDialog`、`CloudDbPanel`、`DiversityAnalysisModal`）；
  - `BioEmptyState` 从 11 处扩展至 **58 处**（新增 `loader`/`document` 图标形态，全面覆盖全站列表、图谱画布、预览台与详情抽屉空态）。

### 第三轮前后量化对比（全仓 238 Vue SFC + 35 CSS）

| 指标 / 组件 | 首两轮后基线 | 第三轮全面落地后 | 变化 |
| :--- | :---: | :---: | :--- |
| `BioDialog` | 21 | **31** | +10（常规弹窗 100% 统一） |
| `BioDrawer` | 4 | **6** | +2（常规抽屉 100% 统一） |
| `BioAlertBanner` | 4 | **35** | +31（自定义告警横幅清零 -> 0） |
| `BioCard` | 0 | **3** | +3（消除零引用） |
| `BioStatusBadge` | 7 | **21** | +14 |
| `BioEmptyState` | 11 | **58** | +47 |
| `BioMetricStrip` | 2 | **12** | +10（业务 KPI 网格全收口） |
| `BioTabs` | 3 | **39** | +36 |
| `BioPagination` | 0（新建） | **8** | +8（全仓分页统一，删冗余组件） |
| CSS 重复 `spin` / 死遮罩 / `100vw` | 14 处 | **0** | 全部清零并纳入自动化静态守卫 |

---

## 4. 验证与门禁记录

- **BioUI 专项与架构守卫测试**：`bioUiLibrary.test.ts`（10 项，覆盖 `.vue` 与 `.css` 全仓守卫及 `BioPagination`）与 `workbenchComponents.test.ts`（3 项）；
- **前端全量单元测试**：`npx vitest run`（全量 96 文件全绿）；
- **静态检查与类型构建**：`npm run lint`（0 errors）、`npm run build`（`vue-tsc -b && vite build` 成功刷新 `src/web-next/dist/`）；
- **仓库卫生守卫**：`pytest tests/test_repo_hygiene.py -q` 全绿。

---

## 5. 第四轮：Design Tokens 抽离、原语视觉精修与残留清零

### 5.1 底层抽象与样式精修
- 新增三层设计令牌文件 [tokens.css](../../../src/web-next/src/assets/styles/tokens.css)（Tier 1 基础色板 → Tier 2 表面/文字/边框与 `--tone-*` / `--status-*` 语义色 → Tier 3 排版/圆角/多层阴影/毛玻璃/过渡时序）；
- `global.css` 通过 `@import './tokens.css'` 引用单一事实源，补充原生 `<dialog.bio-dialog>` 的 `@starting-style` + `transition-behavior: allow-discrete` 入场过渡（兼顾 `prefers-reduced-motion`）；
- `workbench-shared.css` 与全部 9 大 BioUI 原语完成 Token 化与视觉精修：统一 `BioTabs` 的 `pill` 态主色至品牌蓝（消除此前青色 `#0f766e` 与下划线蓝色 `#2563eb` 的分裂）、为 `BioAlertBanner` 增加左语义强调条、为 `BioCard` 引入旋转 SVG 折叠指示器、为 `BioEmptyState` 增加浅灰圆角图标衬底、为 `BioDialog`/`BioDrawer` 增加毛玻璃遮罩与柔和多层阴影；
- 不侵入科研图表专属色板（Nature/NPG、Okabe-Ito）。

### 5.2 全部残留项清零与双层套框修复
- **原生 `<dialog>` 清零（+3 文件 / 6 处 -> `BioDialog`）**：`PathogenLibraryPanel.vue`、`ReportProjectBar.vue`（2 处）、`LabelPrintModule.vue`（3 处）。
- **剩余告警横幅清零（16 处 -> `BioAlertBanner`）**：`StepAiKnowledgeReview.vue`（4）、`StepGroupingAndReview.vue`（2）、`StepImportAndMeta.vue`（4）、`StepPreviewAndExport.vue`（2）、`DetectionReportPipelineModule.vue`（2）、`PreservationWorkbenchModal.vue`（`missing-sheet-banner`）、`AssemblySetup.vue`（`auto-detected-banner`），同步清理 `detectionReport.css` 中 `.dr-banner` 死样式。
- **主视图 KPI 清零（+3 处 -> `BioMetricStrip`）**：`SangerTraceModule.vue`、`MailAutoPipelineModule.vue`、`Sangon16SPipelineModule.vue`。
- **分页条清零（+3 处 -> `BioPagination`）**：`LabelPrintModule.vue`、`LabelPrintQuickModal.vue`、`StrainSidebar.vue`；为 `BioPagination` 扩展可选 `prevLabel`/`nextLabel`/`indicatorText`/`infoTestId`/`sizeSelectTestId`/`indicatorTestId` 属性以 100% 保留测试锚点与自定义文案。
- **常规切换栏清零（+7 文件 -> `BioTabs`）**：`PhyloWorkbench.vue`、`VisualStylePanel.vue`、`WorkspaceGenomeArchitecture.vue`（2 组）、`WorkspacePopulationLandscape.vue`（3 组）、`PhageOverlayMap.vue`、`SangonMailRecords.vue`、`StorageModule.vue`。
- **带前缀 `*spin*` 动画清零（5 处 -> `bio-spin`）**：`AsyncModuleLoading.vue`、`OperationOverlay.vue`、`StrainListToolbar.vue`、`panGenomicsHistoryPanel.css`、`panGenomicsModule.css`。
- **双层套框与重复底边修复（7 处）**：`TreeViewport.vue`、`WorkspaceGenomeArchitecture.vue`、`AlignmentMap.vue`、`SampleDetailDialog.vue`、`PhyloReviewSidebar.vue`、`PreservationWorkbenchModal.vue`、`LabelDataSourcePanel.vue`。
- **高频公共件登记**：`components/index.ts` 补充导出 `AppIcon`、`CopyAboveButton`、`AsyncModuleLoading`、`AsyncModuleError`。
- **守卫升级**：`bioUiLibrary.test.ts` 静态守卫新增拦截任意 `@keyframes *spin*`、`dr-banner` 类名与非白名单常规原生 `<dialog>` 标签。

### 5.3 第四轮后组件使用计数（全仓 238 Vue SFC + 36 CSS）
- `BioDialog`: 31 -> **34** | `BioDrawer`: **6** | `BioAlertBanner`: 35 -> **38** | `BioCard`: **3** | `BioStatusBadge`: **21** | `BioEmptyState`: **58** | `BioMetricStrip`: 12 -> **15** | `BioTabs`: 39 -> **46** | `BioPagination`: 8 -> **11**。

---

## 6. 第五轮：公共组件全层 100% Token 化与层级令牌

- 在 `tokens.css` 新增 `--z-{base,sticky,dropdown,popover,overlay,modal,blocking,toast}` 层级令牌及补齐标准色阶/深色终端语义令牌；
- 完成 `components/workbench/*.vue`（161 hex -> **0 hex**，0.6% -> **100.0%**）与 `components/{common,bio,layout}/`（18 文件，324+ hex -> **0 hex**，19.0% -> **100.0%**）全部 Token 化与硬编码 `z-index` 清零；
- 同步在 `frontend_component_library_spec.md` 注明 5 个 App 顶层单例壳组件（`AppConfirmDialog`、`CitationsDialog`、`CommandPaletteDialog`、`NotificationStack`、`TaskCenterDrawer`）不对业务页导出；
- 验证：`components/{ui,workbench,common,bio,layout}` 及 `global.css`/`workbench-shared.css` 全部达 100% Token 化（0 hex、0 硬编码 `z-index`）；全量 `vitest run`（96 文件 / 555 用例）、`eslint`、`vue-tsc -b && vite build` 与 `test_repo_hygiene.py` 全部通过。
