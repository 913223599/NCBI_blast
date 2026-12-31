# 前端内部基础组件库规范 (BioUI)

本文档定义 `src/web-next/` 的前端基础组件库分层体系、公共组件注册清单、CSS Tokens 约定与强制开发准入红线，用于彻底杜绝跨模块重复造轮子、布局溢出与无障碍退化。

---

## 1. 设计理念与准入原则

1. **不做无行为薄壳**：不强行将原生 `<button>` / `<input>` 包一层空壳组件（历史上零引用的 `BaseButton`/`BaseInput` 已在 v2.7.106 清理）；基础表单与简单按钮通过 CSS 基座类（`global.css` + `workbench-shared.css`）保持一致。
2. **只沉淀高复用结构/行为/A11y 资产**：进入公共组件库的组件必须具备至少以下两项价值：
   - 跨 2 个及以上业务模块复用；
   - 内置无障碍语义（WAI-ARIA / 原生 `<dialog>`）、防溢出网格护栏（`min-width: 0` / `minmax(0, 1fr)`）、或完整交互状态（检索/排序/日志滚动/模态与抽屉关闭回退）。
3. **单一出口索引**：所有跨模块公共组件统一经 [src/web-next/src/components/index.ts](../../src/web-next/src/components/index.ts) 暴露索引，新建或改造任何界面前必须先核对本清单。

---

## 2. 四层组件库体系

### 第 0 层：三层 Design Tokens 与共享 CSS 基座 (`src/web-next/src/assets/styles/`)

- **`tokens.css`**（单一设计令牌事实源）：
  - **Tier 1 基础色板**：中性灰阶（Slate 序列）与品牌蓝/青/红/琥珀/绿/紫等原色；仅允许被 Tier 2 语义层引用，组件内严禁直接引用 Tier 1 裸原色变量。
  - **Tier 2 语义令牌**：表面/文字/边框（`--surface-*` / `--text-*` / `--border-*`）、四语义提示（`--tone-{info,warning,error,success}-{bg,border,fg,accent}`）、任务生命周期（`--status-{completed,running,queued,failed,paused,cancelled}-{bg,fg,border}`）及品牌主色（`--accent-blue` 等）。
  - **Tier 3 几何与动效令牌**：排版字族、圆角梯度（`--radius-*`）、多层阴影（`--shadow-*`）、遮罩与毛玻璃（`--backdrop-*`）、过渡时序（`--ease-*` / `--duration-*`）及堆叠层级（`--z-{base,sticky,dropdown,popover,overlay,modal,blocking,toast}`）。
  - **明确边界（不侵入范围）**：科研图表专属配色（Nature/NPG、Okabe-Ito）、生物序列碱基配色、基因组功能分类着色与 3D 渲染材质色值不在 `tokens.css` 统一范围，仍由各自图表/渲染模块独立维护。
  - **渐进落地原则**：`components/{ui,workbench,common,bio,layout}/` 与 `global.css` / `workbench-shared.css` 须维持 100% Token 化（零硬编码 UI hex 色值与散落 `z-index`）；新增或修改业务样式时优先消费语义 Token（不盲目批量替换未涉及的存量业务 CSS），杜绝主色、圆角、阴影与层级风格分裂。
- **`global.css`**：
  - 顶部 `@import './tokens.css';`，维护全局基础重置、顶层原生 `<dialog.bio-dialog>` 的 `@starting-style` + `transition-behavior: allow-discrete` 入场过渡（含 `prefers-reduced-motion` 降级）；
  - 全站唯一标准动效原语：`@keyframes bio-spin`、`@keyframes bio-pulse`、`@keyframes bio-ring-pulse`（严禁业务 SFC 或 CSS 重复定义任何 `*spin*` 动画）。
- **`workbench-shared.css`**：`.wb-card`、`.wb-btn-primary`、`.wb-btn-outline`、`.wb-chip`、`.wb-drop-zone` 等轻量共享类（全面消费 `tokens.css` 变量）。

### 第 1 层：基础 UI 原语层 (`src/web-next/src/components/ui/`)

统一出口：`src/web-next/src/components/ui/index.ts`（9 大核心原语）

| 组件 | 核心职责与适用场景 | 强制规范与关键特性 |
| :--- | :--- | :--- |
| **`BioDialog.vue`** | 全站统一模态弹窗底座（`sm`/`md`/`lg`/`xl`/`full`） | 基于原生 `<dialog>` + `safeShowModal()`；**禁加** `role="dialog"` / `aria-modal`；支持 `teleport`、`mountWhenClosed`（兼容 KeepAlive/常驻 DOM 场景）、`titleId`、`dialogClass`/`surfaceClass`、`closedby="any"` + 指针坐标回退、jsdom Esc 回退与 `overscroll-behavior: contain` |
| **`BioDrawer.vue`** | 全站统一侧边滑出抽屉底座（左右滑出，`sm`/`md`/`lg`/`xl`） | 支持遮罩与 Esc 关闭、`#header`/`#header-actions`/`#footer` 插槽、`teleport`、`panelClass`/`drawerTestId`/`closeTestId` 透传与滚动链阻断 |
| **`BioAlertBanner.vue`** | 统一信息/告警/错误/成功提示横幅（`info`/`warning`/`error`/`success`） | 自动映射 ARIA `role="alert"`（warning/error）或 `role="status"`（info/success）；支持 `title`、`compact`、`dismissible` 与 `#actions` 插槽 |
| **`BioCard.vue`** | 统一标准内容卡片与可折叠面板容器 | 支持标题、副标题、`#actions` 操作区、`collapsible` / `defaultCollapsed` 折叠切换（`aria-expanded`）、`toggleClass` 与 `noPadding` |
| **`BioStatusBadge.vue`** | 统一任务与运行状态徽章（completed/running/queued/failed/cancelled/paused/info/warning/neutral） | 自动映射语义色 Token，支持 `xs`/`sm`/`md` 尺寸、`pill` 形态与运行态脉冲圆点（`pulse`） |
| **`BioEmptyState.vue`** | 统一空状态/无结果引导占位（标准面板态 + `compact` 侧栏紧凑态） | 内置矢量 SVG 图标（`inbox`/`search`/`history`/`alert`/`loader`/`document`/`none`）与 `#actions` 操作插槽，禁 Emoji |
| **`BioMetricStrip.vue`** | 统一 KPI/统计指标卡条（自适应或固定列数 + 可选点击联动） | 网格强制 `minmax(0, 1fr)` 与窄屏 2 列回退，数值启用 `tabular-nums` 防抖动，支持 `valueTestId` 透传 |
| **`BioTabs.vue`** | 统一无障碍单行选项卡（`underline` 下划线 / `pill` 胶囊，`sm`/`md` 尺寸） | `role="tablist"` + `<button type="button" role="tab" :aria-selected>`；单行水平滚动不折行；下划线用 `::after` 边框实现以兼容高对比模式 |
| **`BioPagination.vue`** | 全站统一分页导航条（标准/紧凑双态） | 支持 `total`/`page`/`pageSize`、`pageSizeOptions`（含 `-1` 全部展开）、`showFirstLast`/`showPageNumbers`、`#summary`/`summaryText` 与 `barTestId`/`prevTestId`/`nextTestId` 透传 |

### 第 2 层：工作台模式层 (`src/web-next/src/components/workbench/`)

统一出口：`src/web-next/src/components/workbench/index.ts`（5 大工作台标准件）

| 组件 | 统一收口的业务场景 | 关键能力 |
| :--- | :--- | :--- |
| **`AnalysisWorkbenchShell.vue`** | 桌面端双栏分析/组装工作台主骨架（`sticky` / `full`） | 左侧历史栏 + 新建/排队角标 + 右侧 5 态（`setup`/`queued`/`running`/`results`/`failed`）互斥调度 |
| **`WorkbenchQueueCard.vue`** | 异步队列等待卡片（拼接/注释/前噬菌体/结构/共线性 5 大工作台统一复用） | 脉冲动效、挂起态切换、排队位次、前序运行预览跳转、等待列表、详情网格与取消/挂起/恢复/新建按钮 |
| **`WorkbenchProgressCard.vue`** | 运行进度与终端日志面板（5 大工作台统一复用） | 百分比进度条、可选阶段步骤条（`phases`）、自动滚底日志终端、一键复制日志与中止/查看结果按钮 |
| **`WorkbenchHistoryList.vue`** | 左侧历史记录通用列表容器（6 大分析/进化工作台复用） | 计数/搜索/时间排序/刷新按钮、加载态、空态（`BioEmptyState`）与防压扁滚动区 |
| **`WorkbenchHistoryCard.vue`** | 左侧历史记录统一卡片壳 | `flex: 0 0 auto` 防压扁、`min-width: 0` 防溢出、选中态、状态徽章（`BioStatusBadge`）、运行迷你进度条与底部操作槽 |

### 第 3 层：全站通用交互件与生信领域件 (`components/common/`, `components/bio/`)

| 组件 | 位置 | 唯一事实源范围 |
| :--- | :--- | :--- |
| **`SearchableSampleSelect.vue`** | `components/common/` | **全站唯一历史任务/样本选择器**：默认 `displayMode="dropdown"`（单选下拉），`displayMode="inline"` 支持卡片式单/多选、分类过滤、时间排序、引擎/类型徽章与指标胶囊条 |
| **`AppConfirmDialog.vue`** | `components/common/` | 全局异步确认/输入弹窗（配合 `useConfirmDialog()`，禁原生 `alert`/`confirm`/`prompt`） |
| **`SendToMenu.vue`** | `components/common/` | 跨模块工作流流转菜单（配合 `workflowBus`） |
| **`UniversalUpload.vue`** | `components/common/` | 通用文件拖拽/选择上传区 |
| **`TaskSampleLinkBadge.vue`** | `components/common/` | 任务与菌毒种库样本关联徽章 |
| **`WorkbenchHubLayout.vue`** | `components/layout/` | 顶部卡片导航工作台布局壳（分析/菌毒种库/科研绘图/其他工具复用） |
| **`OperationOverlay.vue`** | `components/common/` | 长时间异步操作阻塞遮罩（提交保藏/重算预检等复用） |
| **`AppIcon.vue`** | `components/common/` | 全站统一矢量图标组件（11+ 模块复用） |
| **`CopyAboveButton.vue`** | `components/common/` | 表格「同上一行」快捷复制按钮 |
| **`AsyncModuleLoading.vue`** | `components/common/` | 路由懒加载统一占位态（复用 `bio-spin`） |
| **`AsyncModuleError.vue`** | `components/common/` | 路由懒加载错误降级提示态 |
| **`UnifiedBioInput.vue`** | `components/bio/` | 本地上传 + 序列粘贴 + 历史导入 + `ContigSelector` 多 Contig 预检四合一输入件 |
| **`ContigSelector.vue`** | `components/bio/` | FASTA 多 Contig 长度预检与勾选器 |
| **`BatchDirectoryPicker.vue`** | `components/bio/` | 递归目录扫描与批量入队选件 |

> **App 顶层单例壳专有（不经 `components/index.ts` 对业务页导出）**：`AppConfirmDialog.vue`（经 `useConfirmDialog()` 调用）、`CitationsDialog.vue`、`CommandPaletteDialog.vue`、`NotificationStack.vue`、`TaskCenterDrawer.vue`。业务页面禁止直接 import 以上壳组件，如需交互须走对应 composable / store。

---

## 3. 防溢出与无障碍硬红线

1. **网格与 Flex 防撑破**：多列网格一律使用 `minmax(0, ...)`；所有 Flex/Grid 子项容器与 `<select>`/`<input>` 须含 `min-width: 0; max-width: 100%; box-sizing: border-box;`。
2. **禁止新增手写遮罩弹窗或侧边抽屉**：新建模态弹窗必须复用 `BioDialog.vue`，新建侧边抽屉必须复用 `BioDrawer.vue`；严禁新增 `<div class="modal-backdrop">` / `modal-overlay` / `drawer-overlay` / `drawer-backdrop` 或伪 `<div role="dialog">`，禁止使用 `width: 100vw`。
3. **禁止新增重复历史选择器 / 排队卡 / 进度卡 / 状态徽章 / 空态 / 动画**：新增异步分析工作台必须组合 `AnalysisWorkbenchShell` + `WorkbenchQueueCard` + `WorkbenchProgressCard` + `WorkbenchHistoryList`/`Card`；选择历史任务统一使用 `SearchableSampleSelect`；旋转动画统一使用 `global.css` 的 `bio-spin`。
4. **按钮与 IME 规范**：非提交 `<button>` 显式声明 `type="button"`；输入框回车提交一律经 `shouldSubmitOnEnter(event)` 过滤 IME 组字态。
5. **可编辑 SVG/PNG 导出统一复用**：前端所有 SVG 序列/图谱导出必须复用 [svgExport.ts](../../src/web-next/src/utils/svgExport.ts)（`exportSvgString` / `exportSvgElementAsSvg` / `exportSvgElementAsPng`），保留原生可编辑 `<text>` 节点与 XML 命名空间，严禁重复手写 `new XMLSerializer()` + `image/svg+xml` 下载；后端所有 Matplotlib 出版级导出统一复用 [figure_export.py](../../src/utils/figure_export.py)（`save_matplotlib_figure`），强制 `svg.fonttype="none"`。

---

## 4. 强制开发准入流程与「缺件先确认」协议

后续所有前端新功能开发、页面改造与 Bug 修复必须严格执行以下流程：

1. **先查后写（强制检索）**：
   - 动手编写任何 UI 模板前，必须先查阅本规范与 [src/web-next/src/components/index.ts](../../src/web-next/src/components/index.ts)，逐项对照弹窗、抽屉、标签页、告警条、状态徽章、空状态、KPI 指标条、折叠卡片、工作台骨架/队列/进度/历史栏、历史选择器等模块，**只要组件库已有对应组件，必须直接复用**。
2. **缺件先确认（未开发组件阻断协议）**：
   - 当遇到某类复用 UI 模式在 BioUI 组件库中**尚不存在或现有组件能力不足**（例如需要新增日期范围选择器、虚拟滚动数据表、步骤引导条、树形选择器等通用组件）时，**严禁直接手写一套私有实现或未经同意新增组件**。
   - 必须先暂停编码，向用户简明列出以下三项并等待确认后再实施：
     1. **缺失组件与使用场景**：需要解决什么交互/展示问题，预计会在哪些模块使用；
     2. **候选落地方案（3 选 1）**：
        - 方案 A：抽象为新基础组件沉淀至 `components/ui/` 或 `components/workbench/`，并在 `index.ts` 注册、补齐单测与文档；
        - 方案 B：向现有 BioUI 组件（如 `BioDialog` / `BioTabs` / `BioCard`）扩展向后兼容的 props 或插槽；
        - 方案 C：确认为单一业务强耦合特例，仅在当前模块局部实现（不进入公共组件库）。
     3. **预期影响范围**：涉及的文件、无障碍与防溢出护栏要点。
3. **触达顺手收敛（存量渐进迁移）**：
   - 在修改既有业务模块或修复 Bug 时，若同一区域存在直接相关的未组件化代码（如手写 `.btn-primary`/`.btn-outline`/`.form-input`、自定义空态/徽章/切换栏/提示条）或未 Token 化的硬编码 UI `#hex` 色值、`box-shadow` 与 `z-index`，应顺手一并调整至 BioUI 组件、`wb-*` 共享基座类与 `tokens.css` 语义令牌。
   - 收敛边界限于本次改动触达的组件或样式块，不扩散修改无关模块；科研图表/序列/3D 专属色板维持豁免。
4. **新组件入库验收标准**：
   - 经用户确认新增进入 `components/ui/` 或 `components/workbench/` 的组件，必须同步完成：① 在对应 `index.ts` 与 `components/index.ts` 注册导出；② 补充单元测试；③ 更新本文档组件清单。

---

## 5. 自动化架构守卫

[src/web-next/src/components/ui/__tests__/bioUiLibrary.test.ts](../../src/web-next/src/components/ui/__tests__/bioUiLibrary.test.ts) 内置全仓静态扫描守卫，在每次测试门禁中自动拦截以下违规：
- `components/ui/*.vue` 或 `components/workbench/*.vue` 未在 `index.ts` 注册导出；
- 全仓任意原生 `<dialog>` 附加冗余 `role="dialog"` 或 `aria-modal`；
- 全仓任意非 `<dialog>` 元素使用 `role="dialog"` 或 `aria-modal`（封堵伪弹窗回流）；
- 全仓业务 `.vue` 与 `.css` 文件新增或残留手写 `modal-backdrop` / `modal-overlay` / `drawer-overlay` / `drawer-backdrop` / `order-overlay` / `group-modal-backdrop` / `wb-dialog-overlay` 遮罩（唯一白名单为支持 `embedded` 页面嵌入双态的 `DiversityAnalysisModal.vue` 及其 `shell.css`）；
- 全仓任意 `.vue` 与 `.css` 文件重复声明任何 `@keyframes *spin*`（统一复用 `global.css` 的 `bio-spin`）；
- 全仓模板与 CSS 残留手写 `dr-banner` 类名；
- 非白名单 `.vue` 文件新增常规原生 `<dialog>` 标签（须复用 `BioDialog`；白名单：`BioDialog.vue`、`AppConfirmDialog.vue`、`CommandPaletteDialog.vue`）。
