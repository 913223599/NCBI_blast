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
2. **第 1 层（8 大高价值基础 UI 原语，`components/ui/`）**：
   - `BioDialog.vue`（原生 `<dialog>` + `safeShowModal` + `v-if="open"` + `teleport` + `dialogClass`/`surfaceClass` + `closedby="any"` 坐标回退 + jsdom Esc 回退 + `overscroll-behavior: contain`，严格遵守禁冗余 `role`/`aria-modal` 红线）；
   - `BioDrawer.vue`（左右侧边滑出抽屉，支持遮罩/Esc 关闭、`#header`/`#header-actions`/`#footer` 插槽与滚动链阻断）；
   - `BioAlertBanner.vue`（`info`/`warning`/`error`/`success` 四语义横幅，自动切换 `role="alert"` / `role="status"`）；
   - `BioCard.vue`（标准与可折叠面板卡片，带 `aria-expanded`）；
   - `BioStatusBadge.vue`、`BioEmptyState.vue`、`BioMetricStrip.vue`、`BioTabs.vue`（遵循 Modern Web Guidance `dialog` / `tabs` / `css-layout` 规范）。
3. **第 2 层（5 大工作台模式标准件，`components/workbench/`）**：
   - 新增 `WorkbenchQueueCard.vue`、`WorkbenchProgressCard.vue`、`WorkbenchHistoryList.vue`、`WorkbenchHistoryCard.vue`，与既有 `AnalysisWorkbenchShell.vue` 共同构成工作台标准件套装。
4. **第 3 层（全站通用交互件与生信领域件）**：
   - 登记并固化既有唯一历史任务选择器 `SearchableSampleSelect.vue`（`dropdown` + `inline` 双形态）、`AppConfirmDialog.vue`、`SendToMenu.vue`、`UniversalUpload.vue`、`TaskSampleLinkBadge.vue`、`UnifiedBioInput.vue`、`ContigSelector.vue`、`BatchDirectoryPicker.vue`。

---

## 3. 两轮全局结构化复用重构落地范围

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

---

## 4. 验证与门禁记录

- **BioUI 专项与架构守卫测试**：`bioUiLibrary.test.ts`（9 项）与 `workbenchComponents.test.ts`（3 项）；
- **前端全量单元测试**：`npx vitest run`（全量 96 文件 554+ 用例全绿）；
- **静态检查与类型构建**：`npm run lint`（0 errors）、`npm run build`（`vue-tsc -b && vite build` 成功刷新 `src/web-next/dist/`）；
- **仓库卫生守卫**：`pytest tests/test_repo_hygiene.py -q` 全绿。
