# 基因组共线性分析功能设计与实施留档

## 1. 需求背景与架构定位

围绕“将拼接得到的若干基因组数据进行共线性比较，并复用和联动其他相关模块”的核心目标，项目采用**分析工作台与科研绘图工坊协同的双入口架构**：

1. **交互式共线性分析工作台**（`/comparative/synteny`，挂载于「组装分析工作台」第 7 张卡片）：负责多份未注释拼接 FASTA、已注释 GBK、菌毒种库已测序样本及本地文件的混合比对、多 Contig 参考引导重排与定向、单条环状噬菌体起点自动对齐、倒位/易位/特异插入缺失岛识别、交互式线性丝带与成对点阵图（Dotplot）探索，以及异步持久化队列调度与导出。
2. **科研绘图工坊 · 比较基因组共线性丝带图升级**（`/studio/synteny`）：直接复用共线性分析任务结果或基因组拼接任务，新增 `nucleotide_ribbon` 全基因组核酸双色丝带出版出图模式（正向蓝、倒位红、易位紫、Contig 翻转/未定位标记及可选 CDS 轨道，支持 300/600 DPI PDF/SVG/PNG 导出）。

---

## 2. 后端核心实现 (`src/analysis/synteny/` & `src/backend/routes/synteny.py`)

严格遵守单向分层红线（`src/analysis/synteny/` 仅依赖 `src/core/`、`src/analysis/`、`src/assembly/utils/`、`src/workbench/`，零反向导入 `src/backend/`）：

- **数据契约 (`types.py`)**：定义 `SyntenyGenomeSource`、`SyntenyRunRequest`（支持 2–20 条基因组混排）、`ContigSegment`、`SyntenyFeature`、`SyntenyAlignmentHit`、`SyntenyBlock`、`SyntenyUnalignedIsland`、`SyntenyPairMetrics` 与 `SyntenyResult`。
- **多源加载与序列还原 (`loader.py`)**：
  - `assembly` 来源直读 `assembly_db` 与 `AssemblyStorage`（优先 `assembly_phage_standardized.fasta`，兼容多级产物目录），完整保留 Contig 边界、长度、GC、深度与环状标记；
  - `annotation` 来源复用 `AnnotationManager` 读取全序列与 PHROGs 特征；
  - `biobank` 来源聚合 `strain.db`（`sample_analysis_links`）与 `sequences.db`（WGS 序列）；
  - 可选函数内延迟导入 `pyrodigal` 对未注释拼接 FASTA 原位预测 ORF（兼容离线 CI 降级）；
  - 提供 `reconstruct_reordered_fasta()`（导出参考引导重排定向后的组装 FASTA）与 `extract_region_fasta()`（按区间提取特异岛/倒位 DNA 序列）。
- **多核并行比对与离线降级 (`aligner.py`)**：
  - 主引擎经 `ToolConfig.resolve_bio_tool` 调用本机 NCBI BLAST+（`blastn` / `tblastx` / `blastp` / `makeblastdb`），大基因组自动启用 `megablast` 与索引库，Windows 传递 `CREATE_NO_WINDOW`，`text=True, encoding="utf-8"`；
  - 通过 `ActiveProcessRegistry` 追踪活跃子进程，取消任务时立即终止底层进程防空转；
  - 无 BLAST+ 时自动降级至内置正反链 15-mer 种子对角线分桶 + 延伸精算引擎（蛋白级复用 `pan_genomics/fast_matcher.py`）。
- **多 Contig 重排定向与结构变异链化 (`chaining.py`, `engine.py`)**：
  - 基于加权中位数与方向权重比自动判定 Contig 翻转与参考顺序，未匹配 Contig 置于末尾并标为 `unplaced`；
  - 单条环状 Contig 支持跨末端回绕偏移投票自动旋转起点；
  - 基于坐标单调性与自适应间隙将 HSP 链化为宏观区块，通过加权最长递增子序列（Weighted LIS）区分 `collinear` / `inversion` / `translocation`，并识别单侧未覆盖的 `unaligned_island`；
  - 复用 `OrthoANICalculator` 同步计算全两两 ANI / AF 矩阵并生成按相似度梯度排列的推荐轨道顺序。
- **持久化、队列与接口 (`db.py`, `queue.py`, `manager.py`, `routes/synteny.py`, `api_server.py`)**：
  - `SyntenyDB(BaseTaskDB)` 落库 `database/synteny.db`（WAL 模式 + 启动/关闭 `reset_interrupted_tasks()`）；
  - `SyntenyQueue(BaseAsyncTaskQueue)` 实现串行排队、挂起/恢复、取消与 WS 事件广播（`synteny_queue_update` / `synteny_progress` / `synteny_completed` / `synteny_error`）；
  - 薄路由 `/api/analysis/synteny/*` 提供数据源聚合、提交、历史、状态、重命名、取消、删除、TSV/PAF/重排 FASTA 导出与区间 DNA 提取。

---

## 3. 前端交互工作台与全系统联动 (`src/web-next/`)

- **共线性分析工作台 (`views/Analysis/modules/synteny/`)**：
  - `SyntenySetup.vue`：四标签多源选样（拼接任务 / 注释任务 / 菌毒种库 / 本地文件）、轨道拖拽排序、设参考基因组、自动/核酸/混合/六框翻译/蛋白比对模式及折叠高级阈值区；
  - `SyntenyLinearCanvas.vue`：复用 `genomeTrackKernel.ts` 纯 SVG 渲染贝塞尔/梯形丝带、真实比例/等宽切换、Contig 边界与翻转/未定位标色、实时一致度与最小长度筛选滑块、CDS 基因箭头叠加、Ctrl+滚轮缩放平移及 SVG/PNG 导出；
  - `SyntenyDotplotCanvas.vue`：任意两株切换的成对点阵图（正对角蓝/反对角红/离轴紫）与 Contig 分隔网格；
  - `SyntenyBlocksTable.vue`：符合无障碍规范的可排序区块/结构变异表与特异插入缺失岛表（支持一键提取区间发往 BLAST）；
  - `SyntenyOverviewMatrix.vue`：成对 ANI/AF 统计与各拼接基因组 Contig 重排定向诊断及单株重排 FASTA 下载。
- **跨模块双向联动**：
  - **基因组拼接**：`AssemblyHistory.vue` 新增「共线性多选」批量模式，勾选 2 株以上已完成拼接任务即可一键发起共线性比较；`AssemblyResults.vue` 的 `SendToMenu` 新增「基因组共线性分析」目标；
  - **全基因组注释与泛基因组**：`AnnotationResults.vue` 与 `PanGenomicsModule.vue` 支持通过 `workflowBus` 直接将单株或样本集送入共线性工作台；
  - **科研绘图工坊**：`SyntenyRibbonTool.vue` 支持切换「共线性任务 / 拼接任务 / 注释任务」三种来源，消费 `workflowBus` 时直接接收共线性任务或拼接 FASTA 出图；
  - **全局基础设施**：同步接入 `router/index.ts`（`/comparative/synteny`）、`AppSidebar.vue`、`AnalysisView.vue`、`CommandPaletteDialog.vue`、`taskCenter.ts`、`TaskCenterDrawer.vue` 及中英文 1:1 对称词条（`workbench.json`、`shell.json`、`studio_tools.json`）。

---

## 4. 验证与门禁记录

- **后端定向验证**：
  - `tests/test_synteny_engine.py`（5 项）：覆盖多 Contig 乱序/反链/未定位质粒重排、单条序列 6kb 倒位与插入岛、环状噬菌体跨末端自动旋转、本地 BLAST+ `blastn` 路径与离线降级路径、以及 `SyntenyDB`/`SyntenyQueue`/`SyntenyManager` 全生命周期与 TSV/PAF/重排 FASTA 导出；
  - `tests/test_synteny_routes_and_studio.py`（3 项）：覆盖全部 `/api/analysis/synteny/*` REST 接口、`/api/figure-studio/render/synteny` 共线性任务与 FASTA 核酸丝带渲染，以及同名基因组标签消歧与真实任务名解析；
  - `ruff check`、`pyright -p pyrightconfig.ci.json`、定向 `pyright`、`test_repo_hygiene.py`、`test_core_layer_and_task_db.py`、`test_static_safety_guards.py` 全部通过。
- **前端定向验证**：
  - `syntenyModule.test.ts`（5 项）及联动受影响套件（`unifiedBioInput.test.ts`、`phase0IntegrityUi.test.ts`、`phase3WorkbenchPolish.test.ts`、`phase3WorkflowHandoff.test.ts`、`phase3RoutingAndNav.test.ts`、`taskCenter.test.ts`、`workflowBus.test.ts`）共 48 项用例全部通过；
  - `npm run lint`（ESLint）与 `npm run build`（`vue-tsc -b && vite build`）全部零报错通过。

---

## 5. UI 比例/溢出修复、唯一公共历史选择器收敛与图件标签修复

针对真实运行截图反馈的三类问题完成二轮收口：

1. **修复共线性工作台与绘图工坊横向溢出与布局比例**：
   - `SyntenyModule.vue` 将 `AnalysisWorkbenchShell` 调整为 `layout-mode="sticky"` + `:compact="true"` + `:sidebar-width="252"`，消除嵌套滚动与横向挤压；
   - `SyntenySetup.vue` 将两列布局与表单行改为 `minmax(0, 1.15fr) minmax(0, 1fr)` / `minmax(0, 1fr) minmax(0, 1fr)`，所有容器与 `<select>`/`<input>` 强制 `min-width: 0; max-width: 100%; box-sizing: border-box`，精简下拉选项文案，并同步加固 `SyntenyResults.vue` 长标题防溢出；
   - `SyntenyRibbonTool.vue` 左侧参数栏调整为 `364px / min-width: 332px`，同步精简中英文 `studio_tools.json` 风格选项文案防截断。
2. **收敛全站唯一公共历史任务选择器（无冗余分支）**：
   - 不保留额外新建的 `HistoryTaskSelector.vue`，改为直接扩展全仓既有主力公共组件 `src/web-next/src/components/common/SearchableSampleSelect.vue`（样式拆至同目录 `searchableSampleSelect.css`）：
     - 默认 `displayMode="dropdown"` 100% 保持既有 8+ 处单选下拉调用兼容；
     - 新增 `displayMode="inline"` + `multiple` + `compact` + `showSort` + `showSelectAll` + `tags`/`stats` 指标胶囊条（展示任务名、时间、引擎/类型/环状/标准化徽章与 Contigs/N50/总长/GC/CDS 指标）。
   - `SyntenySetup.vue`、`SyntenyRibbonTool.vue`（共线性/拼接/注释三源）与 `DiversityWindowTool.vue`（多株比对勾选）全部统一接入 `SearchableSampleSelect.vue`，轨道排序列表同步附带引擎/类型徽章以便区分同名任务。
3. **修复绘图工坊渲染标签退化为 `task_id` 与同名任务无法区分问题**：
   - `src/backend/routes/figure_studio.py` 构造 `SyntenyGenomeSource` 时改传 `label=""`，交由 `loader.py` 解析真实可读任务名（不再显示 `Assembly_1798559865819`）；
   - `src/analysis/synteny/engine.py` 新增 `_disambiguate_duplicate_labels()`，同批存在同名基因组时自动附加 `(<sample_type>·#<idx>)` 后缀便于图件区分，并补齐 `test_duplicate_genome_labels_disambiguated_and_studio_assembly_labels_resolved` 单测验证。
4. **修复运行中历史卡片底部操作按钮溢出（公共底座根治 + Token 收敛）**：
   - 根因：`WorkbenchHistoryCard.vue` 的 `.wb-hcard-foot` 缺少 `flex-wrap: wrap`，且 `.wb-hcard-actions` 固定 `flex-shrink: 0` 且无 `flex-wrap: wrap`，当共线性运行态同时展示「取消 / 复用 / 改名 / 删除」4 个按钮与时间戳时，「删除」按钮直接超出卡片右边框。
   - 修复：在 `WorkbenchHistoryCard.vue` 为 `.wb-hcard-foot` 与 `.wb-hcard-actions` 补齐 `flex-wrap: wrap`、`max-width: 100%`、`min-width: 0` 与 `margin-inline-start: auto`（单行放得下时保持右对齐，放不下时自动折行右对齐，6 大分析工作台同步受益）；同步将 `SyntenyModule.vue` 侧栏宽度微调为 `268px`，为 `SyntenyHistoryPanel.vue` 与 `HistoryPanel.vue` 的迷你操作按钮补齐 `white-space: nowrap` 防折字并收敛硬编码色值至 `tokens.css` 语义令牌；在 `bioUiLibrary.test.ts` 新增防溢出回归守卫单测。
