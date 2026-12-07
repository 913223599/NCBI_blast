# 配型谱信息密度重构、无裂解统计口径修复与在线双工作表同步留档

## 1. 背景与问题诊断

1. **无裂解能力噬菌体被统计为“裂解/被裂解”**：
   - `MatchingStore.get_lysis_link_summary()` 原先直接按 `phage_sample_id` / `host_strain_id` 对 `phage_host_assays` 全部记录计数，未过滤 `lysis_score == 0`（点滴等级 `-` 且无正 `EOP`）的阴性测定，导致只做了阴性测试的菌株仍显示「被裂解 N」。
   - `sync_pipeline._SPOT_GRADE_SCORES` 存在旧映射偏差（`+++=3, ++=2, +=1`），与 `matching_analytics.SPOT_GRADE_TO_SCORE`（`CL=4, +++=4, ++=3, +=2, ±=1, -=0`）不一致。
2. **配型谱二维矩阵视觉卡片过大、信息密度过低**：
   - `MatchingMatrixGrid.vue` 表格设置了 `width: 100%`，列头 `min-width: 96px`、单元格高 `44px`、内边距偏大，在 10+ 宿主菌与多株噬菌体下需频繁横向/纵向滚动且单屏可见矩阵面积过小；`0` 分单元格对比度过重。
3. **配型谱缺乏在线表格建表、推送与双向拉取闭环**：
   - 远端尚无配型在线表格模板与初始化能力，同步链路在 `matching_assays` 场景缺少 `噬菌体编号/宿主菌编号/点滴等级/复孔序号` 等列对齐、去重接管及远端删行同步机制。

## 2. 方案设计与核心改造

### 2.1 无裂解能力统计口径统一（前后端全链路）
- 后端 [matching_store.py](../../../src/backend/services/biobank/matching_store.py)：
  - 新增纯函数 `is_assay_lytic(lysis_score, eop, spot_grade)`：仅当 `lysis_score > 0` 或 `eop > 0`（或无分值时 `spot_grade` 推导评分 `> 0`）才判定具备裂解能力。
  - `get_lysis_link_summary()` 改为按 `(phage_id, host_key)` 最新测定归并并仅统计 `is_assay_lytic == True` 的配对；`list_lysis_links()` 保留无裂解记录以便在弹窗编辑或解除，同时新增 `is_lytic`、`positive_as_phage_count`、`positive_as_host_count` 等字段。
- 后端 [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py)：`_SPOT_GRADE_SCORES` 统一复用 `matching_analytics.SPOT_GRADE_TO_SCORE`。
- 前端 [lysisGrading.ts](../../../src/web-next/src/utils/lysisGrading.ts)、[StrainListTable.vue](../../../src/web-next/src/components/strain/list/StrainListTable.vue)、[SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue)、[LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue)：
  - 台账计数为 `0` 时渲染浅灰 `empty` 样式；详情页区分「裂解 / 无裂解」和「被裂解 / 不被裂解」并附注无裂解测定条数；弹窗内对 `0` 分测定标注「无裂解（不计入裂解数）」。

### 2.2 配型矩阵高密度展示重构
- 重构 [MatchingMatrixGrid.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue)：
  - 取消 `width: 100%` 强行撑宽，改用 `width: max-content`；补齐粘性表头与首列冻结；
  - 新增「极简 / 紧凑（默认）/ 舒适」三档密度切换器，持久化至 `localStorage` (`biobank_matching_matrix_density`)；
  - `OD` / `H` 微标改为右上角绝对定位胶囊避免撑高单元格，弱化 `0` 分单元格边界与灰度。

### 2.3 双工作表配型在线表格与双向同步闭环
- 新建 [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py)：
  - 定义双工作表结构：`配型明细`（17 列长表主同步表，含示例参考行）与 `配型矩阵`（二维 `噬菌体 × 宿主菌` 直观总览表）。
  - 提供 `build_matching_workbook_xlsx_bytes()`（延迟导入 `openpyxl`，支持含现有数据或空模板下载）与 `push_matching_to_remote()`（支持腾讯文档 `TencentDocsSheetDBSession` 初始化空默认表、扩列、清理多余尾行/旧列、写双表、冻结窗格、回读校验与同步指纹回写）。
- 完善拉取同步闭环：
  - [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 扩展 `_ASSAY_LONG_ALIASES`（支持 `噬菌体编号`、`宿主菌名称`、`点滴等级`、`复孔序号`、`所属面板` 等），跳过 `示例` 行，拉取时自动按 `sample_code -> accession -> name` 绑定台账实体并接管既有关联，同时支持远端删行精准清理（带 0 行防误清空保护）。
  - [sync_scheduler.py](../../../src/backend/services/biobank/sync_scheduler.py) 支持按 `mapping_profile` 回退解析 `配型明细`、`layout_mode` 与 `panel_id`。
  - [biobank_connectors.py](../../../src/backend/routes/biobank_connectors.py) 新增 `GET /api/biobank/matching/online-template/download` 与 `POST /api/biobank/connectors/{connector_id}/push-matching`，并在同步后同时广播 `strains` 与 `biobank_matching`。
- 前端入口整合：
  - 新建 [MatchingOnlineSyncBar.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue) 并接入 [MatchingModule.vue](../../../src/web-next/src/views/Strain/modules/matching/MatchingModule.vue) 顶栏，支持导出 `.xlsx` 一键在腾讯文档建表、跳转预填新建配型连接器、一键推送双工作表与拉取同步；
  - [ConnectorsModule.vue](../../../src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue) 支持路由参数预填与连接器卡片一键推送。

## 3. 验收结果

- **后端静态检查**：`ruff check`、`ruff check --select C901 <= 25` 全部通过；`pyright` 0 errors, 0 warnings。
- **后端定向单元测试**：
  - `pytest tests/test_biobank_lysis_links.py tests/test_biobank_matching_and_archive.py tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py tests/test_biobank_online_sync_and_scheduler.py tests/test_tencent_docs_sheet_db.py -q`：**69 passed**。
- **前端静态、单元测试与构建**：
  - `npx eslint ...`：0 errors；
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/views/Strain/__tests__/connectorsModule.test.ts src/components/strain/__tests__/lysisLinkDialog.test.ts`：**3 test files passed (30 tests)**；
  - `npm run build` (`vue-tsc -b && vite build`)：构建成功。

## 4. 后续迭代：列头竖排排布与全站裂解评分标准统一

### 4.1 二维矩阵竖排表头
- 改造 [MatchingMatrixGrid.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue)：
  - 为 `<table class="matching-matrix-table">` 绑定 `:data-header-orientation="density === 'comfortable' ? 'horizontal' : 'vertical'"`；
  - 在 `compact`（紧凑）与 `ultra`（极简）密度下，通过 `.col-header-stack` 底部对齐并结合 `writing-mode: vertical-rl; text-orientation: mixed;` 将列名与副标签竖排展示，完整显示编号同时将列宽收窄至 `34px~44px`（紧凑）与 `26px~32px`（极简，单元格宽 `24px`）；`comfortable`（舒适）保留横向表头；行列转置视角同步生效。

### 4.2 全站裂解评分（0-5 唯一映射）与点滴法等级单一事实源
- 全栈拉开并统一为 **0–5 制**，实现等级符号与分值严格一一对应：`5分 · CL（全裂解）`、`4分 · +++（强裂解）`、`3分 · ++（中等裂解）`、`2分 · +（弱裂解）`、`1分 · ±（临界裂解）`、`0分 · -（无裂解）`：
  - 后端 [matching_analytics.py](../../../src/backend/services/biobank/matching_analytics.py) 将 `SPOT_GRADE_TO_SCORE["CL"]` 调整为 `5`（`+++` 保持 `4`）；
  - 后端 [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 扩展 `_ASSAY_LONG_ALIASES["lysis_score"]` 兼容 `裂解评分(0-5)` 与旧 `裂解评分(0-4)`，并将 `_parse_assay_cell` 分值上限及 EOP 阶梯推导升级至 `0-5` 制；
  - 后端 [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py) 同步示例行 `CL -> 5`；
  - 前端 [lysisGrading.ts](../../../src/web-next/src/utils/lysisGrading.ts) 更新 `SPOT_GRADE_SCORE_MAP`、`SPOT_GRADE_OPTIONS` 与 `scoreToSpotGrade()`（`>=5 -> CL, >=4 -> +++, ...`），供 [LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue) 等下拉自动继承；
  - 同步升级 [MatchingMatrixGrid.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue) 指标文案与 `/ 5` 色阶归一化、[AssayCellDrawer.vue](../../../src/web-next/src/views/Strain/modules/matching/components/AssayCellDrawer.vue)（复用 `SPOT_GRADE_OPTIONS` 且 `max="5"`）、[CoverageAndBridgePanel.vue](../../../src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue)（最低裂解分 `max="5"`）、[HostMatrixTool.vue](../../../src/web-next/src/modules/figure_studio/components/HostMatrixTool.vue)（`裂解评分 (0-5)`）以及 [SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue) / [useSampleDetail.ts](../../../src/web-next/src/components/strain/detail/useSampleDetail.ts)（复用 `SPOT_GRADE_OPTIONS` 并双向同步提交 `spot_grade` 与 `lysis_score`）。

### 4.3 本轮验收结果
- **后端静态与定向单元测试**：
  - `ruff check ...`：All checks passed；
  - `pyright ...`：0 errors；
  - `pytest tests/test_biobank_lysis_links.py tests/test_biobank_matching_and_archive.py tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py -q`：**32 passed**；
- **前端 ESLint 静态检查**：
  - `npx eslint src/utils/lysisGrading.ts src/views/Strain/modules/matching/ src/components/strain/ src/modules/figure_studio/components/HostMatrixTool.vue src/views/Strain/__tests__/matchingModule.test.ts`：**0 errors**；
- **前端定向 Vitest 单测**：
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/components/strain/__tests__/lysisLinkDialog.test.ts src/components/strain/__tests__/phase3StrainUpgrade.test.ts`：**3 test files passed (30 tests)**；
- **全量类型检查与构建**：
  - `npm run build`（`vue-tsc -b && vite build`）：构建通过。

---

## 5. 按种属分类查看覆盖率、关联弹窗默认对应种属与画板色块化

### 5.1 按宿主种属分类查看覆盖率与测序统计
- **后端引擎与路由**：
  - [matching_analytics.py](../../../src/backend/services/biobank/matching_analytics.py)：新增 `_build_species_breakdown()` 与 `filter_assays_by_host_species()`，`compute_coverage_and_set_cover()` 支持可选 `host_species` 过滤，并始终随结果返回全量 `available_species` 与各物种分组统计 `species_breakdown`（含 `total_phages`、`total_hosts`、`covered_hosts_count`、`coverage_pct`、`positive_assays`、`total_assays`、`positive_rate_pct`）。
  - [genomic_bridge.py](../../../src/backend/services/biobank/genomic_bridge.py)：`get_panel_genomic_bridge()` 复用 `filter_assays_by_host_species()` 支持按种属过滤测序进度汇总。
  - [biobank_matching.py](../../../src/backend/routes/biobank_matching.py)：`GET /api/biobank/matching/coverage` 与 `GET /api/biobank/matching/genomic-bridge` 透传 `host_species` 查询参数。
- **前端展示与切换**：
  - [biobankMatching.ts](../../../src/web-next/src/bridge/domains/biobankMatching.ts)：新增 `SpeciesCoverageStat` 类型与接口 `host_species` 参数传递。
  - [AnalyticsModule.vue](../../../src/web-next/src/views/Strain/modules/analytics/AnalyticsModule.vue)：「在库统计」页顶部「配型与测序概览」新增「宿主种属」下拉筛选与「按宿主种属分类统计」交互表，点击任意种属行或下拉即可切换上方 4 项测序与覆盖率 KPI。
  - [CoverageAndBridgePanel.vue](../../../src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue)、[useMatchingWorkspace.ts](../../../src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts) 与 [MatchingModule.vue](../../../src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)：「覆盖度与基因组关联」试算栏新增宿主种属选择与多物种快捷切换胶囊，支持按单个种属重新试算鸡尾酒推荐。

### 5.2 登记关联弹窗默认匹配种属与画板色块化
- 新建 [biobankSpeciesMatcher.ts](../../../src/web-next/src/utils/biobankSpeciesMatcher.ts)：基于属码（如 `SMBS`/`SMPS`、`HJBV`/`HJPV`、`YLBE`/`YLPE`）及归一化物种名称自动对应候选池中的同种属目标；无对应种属数据时回落「全部种属」。
- 改造 [LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue) 与 [LysisLinkDialog.css](../../../src/web-next/src/components/strain/LysisLinkDialog.css)：
  - 打开弹窗默认预选对应种属，支持随时切换为其它种属或一键点按「查看全部种属」；跨种属切换保留当前已勾/已画笔标记对象；
  - 将「画笔标记」与底部「默认裂解程度」的收起 `<select>` 菜单替换为平铺画板色块（`5分·CL` ~ `0分·-` 对应绿/蓝/黄/橙/灰语义色块 + 画笔模式虚线「橡皮擦 · 清除」工具块），点选任意色块即自动退出橡皮擦。

### 5.3 本轮增量验收结果
- **后端检查与单测**：
  - `ruff check` 与 `ruff check --select C901 <= 25`：All checks passed；
  - `npx pyright`：0 errors, 0 warnings；
  - `pytest tests/test_biobank_lysis_links.py tests/test_biobank_matching_and_archive.py tests/test_biobank_matching_online_sync.py -q`：**18 passed**。
- **前端检查与单测**：
  - `npx eslint ...`：0 errors；
  - `npx vitest run src/views/Strain/__tests__/strainHubRouting.test.ts src/views/Strain/__tests__/matchingModule.test.ts src/components/strain/__tests__/lysisLinkDialog.test.ts`：**3 test files passed (23 tests)**。
  - `npm run build`（`vue-tsc -b && vite build`）：构建通过。

---

## 6. 配型在线推送防覆盖冲突拦截与单元格级 Diff 增量写入

### 6.1 后端实现
- [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py)：
  - 新增 `_compute_remote_detail_fingerprint()` 与 `_check_remote_conflict()`：推送前先读取远端 `配型明细` 现存有效数据，按与拉取一致的归一化口径计算远端指纹；当非强制覆盖（`force_overwrite=False`）且远端存在有效记录、远端指纹不等于本次本地指纹、且无基准指纹或远端指纹偏离上次同步基准指纹 `last_fingerprint` 时，不执行任何写入并直接返回 `error_code="remote_conflict"`、`conflict=True` 结构化拦截响应。
  - 将原全量覆写重构为 `_sync_sheet_grid_diff()`：逐格对比新网格与远端旧网格，仅下发值发生变化的单元格（`updated_cells`），跳过未变更单元格（`skipped_unchanged_cells`）并保留旧尾行/旧多余列清理；双表总变更为 0 时跳过 `batch_set_cells` 与多余写后回读。
- [biobank_connectors.py](../../../src/backend/routes/biobank_connectors.py)：`PushMatchingRequest` 新增 `force_overwrite: bool = False` 并透传至 `push_matching_to_remote`。

### 6.2 前端双入口冲突闭环
- [biobankConnectors.ts](../../../src/web-next/src/bridge/domains/biobankConnectors.ts)：`PushMatchingResult` 补充 `conflict`、`updated_cells`、`detail_updated_cells`、`matrix_updated_cells`、`skipped_unchanged_cells` 等字段，推送请求支持 `force_overwrite`。
- [MatchingOnlineSyncBar.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue) 与 [useConnectorsWorkspace.ts](../../../src/web-next/src/views/Strain/modules/connectors/composables/useConnectorsWorkspace.ts)：收到 `remote_conflict` 时通过 `useConfirmDialog()` 弹出冲突拦截提示，默认引导用户取消并先拉取合并；若用户明确确认，则携带 `force_overwrite: true` 执行覆盖推送。

### 6.3 本轮验收结果
- **后端检查与单测**：
  - `ruff check` 与 `ruff check --select C901 <= 25`：`All checks passed!`
  - `npx pyright`：`0 errors, 0 warnings, 0 informations`
  - `pytest tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py tests/test_biobank_online_sync_and_scheduler.py -q`：**27 passed**。
- **前端检查、单测与构建**：
  - `npx eslint`：0 errors；
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/views/Strain/__tests__/connectorsModule.test.ts`：**2 test files passed (22 tests)**；
  - `npm run build`（`vue-tsc -b && vite build`）：构建通过（19.98s）。
- **明细表结构与兜底反查增补**：
  - [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py)：将 `配型明细` B/D 列升级为 `噬菌体原编号` 与 `宿主菌原编号`（通过 `_extract_original_code()` 从台账 `metadata` / `strain` 提取并跳过 `-` 及与正式编号重复项），通过 `_resolve_record_info()` 为未绑定实体 ID 的测定记录兜底反查补全编号，并统一复用 `_normalize_assay_long_rows()` 保证推送与拉取指纹严格同源。
  - 验证：`ruff check` 与 `C901 <= 25` 全通过，`npx pyright` 0 errors，`pytest tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py tests/test_biobank_online_sync_and_scheduler.py -q`：**27 passed**。

---

## 7. 配型谱在线工作簿按种属分表分离与双向同步

### 7.1 核心设计（与菌株/噬菌体入库表属码一致）
- **成对分属工作表**：每个存在配型数据的种属独立成对生成 `<前缀>-明细`（长表主同步表）与 `<前缀>-矩阵`（该属专属 `噬菌体 × 宿主菌` 二维矩阵），消除跨属混杂：
  - 按 `宿主编号属码 -> 宿主物种关键词（biobank_genus_rules + 内置表） -> 噬菌体属码 -> 安全清洗物种名 -> 未分类` 解析分组，`ZJ` 映射 `杂菌-明细`/`杂菌-矩阵`，常规属映射 `SMBS-明细`/`SMBS-矩阵`、`HJBV-明细`/`HJBV-矩阵`、`QDBA-明细`/`QDBA-矩阵` 等，同时满足 Excel 表名 31 字符上限并保留 `split_by_species=False` 兼容。
- **全部分属多表合并标识 `ALL_MATCHING_SHEETS_ID`（`__all_matching_sheets__`）**：
  - [strain_sheet_normalizer.py](../../../src/backend/services/biobank/strain_sheet_normalizer.py) 新增 `is_matching_matrix_sheet_title()`、`is_matching_detail_sheet()` 与 `merge_matching_workbook_sheets()`，合并拉取全部分属明细并自动跳过 `*-矩阵` 与汇总页，同时支持 `sheet_counts` 按分表统计。
  - [tencent_docs_browser.py](../../../src/backend/services/biobank/connectors/tencent_docs_browser.py) 与 [local_file_sync.py](../../../src/backend/services/biobank/connectors/local_file_sync.py) 均识别配型明细多表并返回 `__all_matching_sheets__` 聚合选项，并在显式传入旧表名 `"配型明细"` 且远端已升级为分属表时无缝回退聚合拉取。
- **跨分表冲突防护、增量写与旧表安全迁移**：
  - [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py) 推送前遍历远端全部分属明细表计算与拉取同口径指纹，拦截未拉取变更（`remote_conflict`）；逐分表按单元格级 Diff 增量写入；分属模式下安全删除或清空已迁移旧单表（`配型明细`/`配型矩阵`）及已清空废弃分属表，并更新连接器 `auto_sync_sheet_id = "__all_matching_sheets__"`。
- **单分表删行防误删与定时同步**：
  - [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) `_collect_scoped_missing_assay_ids()`：当仅对单分表（如 `SMBS-明细`）同步时仅清理归属该分表的缺失配型，严防误删其他种属本地记录。
  - [sync_scheduler.py](../../../src/backend/services/biobank/sync_scheduler.py) 对多表插件下的 `matching_assays` 默认使用 `ALL_MATCHING_SHEETS_ID`。
- **前端桥接与默认选表**：
  - [biobankConnectors.ts](../../../src/web-next/src/bridge/domains/biobankConnectors.ts)、[MatchingOnlineSyncBar.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue)、[SyncPreviewDrawer.vue](../../../src/web-next/src/views/Strain/modules/connectors/components/SyncPreviewDrawer.vue) 与 [useConnectorsWorkspace.ts](../../../src/web-next/src/views/Strain/modules/connectors/composables/useConnectorsWorkspace.ts) 将 `__all_matching_sheets__` 展示为「全部分属明细」，向导抽屉与自动同步默认优先选择全部分属聚合。

### 7.2 本轮全栈验证结果
- **后端静态与复杂度检查**：
  - `ruff check`：All checks passed!
  - `ruff check --select C901 --config "lint.mccabe.max-complexity=25"`：All checks passed!
  - `npx pyright`：0 errors, 0 warnings, 0 informations
- **后端定向单测**：
  - `pytest tests/test_biobank_matching_online_sync.py tests/test_biobank_connectors_and_plugins.py tests/test_biobank_online_sync_and_scheduler.py -q`：**30 passed**
- **前端检查、单测与构建**：
  - `npx eslint ...`：0 errors
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/views/Strain/__tests__/connectorsModule.test.ts`：**2 test files passed (23 tests)**
  - `npm run build`（`vue-tsc -b && vite build`）：构建通过（21.02s）
