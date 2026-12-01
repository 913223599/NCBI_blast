# 菌毒种库重构、配型谱与在线文档插件实施过程留档

> 对应计划：[biobank_matching_upgrade_plan.md](biobank_matching_upgrade_plan.md)
> 启动时间：2026-12-01
> 当前状态：已完成并通过全仓 CI 门禁验证（2026-12-01）

---

## Step 0：计划留档与契约准备

- 已建立正式实施计划 [biobank_matching_upgrade_plan.md](biobank_matching_upgrade_plan.md) 与过程留档日志 [biobank_matching_upgrade_record.md](biobank_matching_upgrade_record.md)。
- 下一步：启动 Wave 1（W1-A 与 W1-B 双路文件互斥子智能体）并行构建后端配型谱、干湿基因组桥接、本地资料归档、在线文档连接器及插件体系（遵循先写离线测试后实现）。

---

## Wave 1：后端配型谱、归档、干湿基因组桥接与在线文档插件底座

### 1. 并行实施文件清单
- **W1-A（配型谱、本地归档与干湿基因组桥接）**：
  - `src/backend/services/biobank/schema.py`、`src/backend/services/biobank/__init__.py`、`src/backend/strain_db.py`（仅接入 `ensure_biobank_schema` 与级联清理）
  - `src/backend/services/biobank/matching_store.py`、`matching_analytics.py`、`genomic_bridge.py`、`storage_archive.py`
  - `src/backend/routes/biobank_matching.py`
  - `tests/test_biobank_matching_and_archive.py`
- **W1-B（在线文档连接器、密钥隔离、插件体系与同步流水线）**：
  - `src/backend/services/biobank/secret_store.py`、`sync_pipeline.py`
  - `src/backend/services/biobank/connectors/{__init__,base,local_file_sync,clipboard_tabular,tencent_docs,feishu_bitable,plugin_manager}.py`
  - `src/backend/routes/biobank_connectors.py`
  - `.gitignore` & `electron-shell/main.js`（`.biobank_secrets.json` 隔离与拦截）
  - `tests/test_biobank_connectors_and_plugins.py`
- **路由挂载**：`src/backend/api_server.py` 注册 `biobank_matching.router` 与 `biobank_connectors.router`

### 2. 阶段实测验证结果
- `ruff check src tests`：`All checks passed!`
- `pyright -p pyrightconfig.ci.json` & `pyright -p pyrightconfig.ci.json src/backend/services/biobank`：`0 errors, 0 warnings, 0 informations`
- `pytest tests/test_biobank_matching_and_archive.py tests/test_biobank_connectors_and_plugins.py tests/test_phase3_strain_assets.py tests/test_core_layer_and_task_db.py tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_resource_guard_and_hygiene_p2.py tests/test_security_and_lan_guard.py -q`：`72 passed in 24.88s`
- `node --check electron-shell/main.js`：退出码 `0`

---

## Wave 2 & Wave 3：前端 6 卡片工作台重构、配型谱、在线文档插件与干湿双向闭环

### 1. 共享契约、路由与词典对齐
- 新增强类型桥接域：[biobankMatching.ts](file:///f:/NCBI%20blast/src/web-next/src/bridge/domains/biobankMatching.ts) 与 [biobankConnectors.ts](file:///f:/NCBI%20blast/src/web-next/src/bridge/domains/biobankConnectors.ts)，并聚合挂载至 [electron-bridge.ts](file:///f:/NCBI%20blast/src/web-next/src/bridge/electron-bridge.ts)。
- 新增通用工作台卡片组件：[WorkbenchHubCard.vue](file:///f:/NCBI%20blast/src/web-next/src/components/layout/WorkbenchHubCard.vue)。
- 对称扩充双语词典：[zh_CN/strain.json](file:///f:/NCBI%20blast/src/resources/locales/zh_CN/strain.json)、[en_US/strain.json](file:///f:/NCBI%20blast/src/resources/locales/en_US/strain.json)、[zh_CN/shell.json](file:///f:/NCBI%20blast/src/resources/locales/zh_CN/shell.json)、[en_US/shell.json](file:///f:/NCBI%20blast/src/resources/locales/en_US/shell.json)（中英键 1:1 完全对称）。
- 扩充正式路由与全局命令跳转：[router/index.ts](file:///f:/NCBI%20blast/src/web-next/src/router/index.ts) 新增 `/strain/{storage,catalog,matching,connectors,analytics,taxonomy}`；[CommandPaletteDialog.vue](file:///f:/NCBI%20blast/src/web-next/src/components/common/CommandPaletteDialog.vue) 新增 6 个直达入口。

### 2. 三路并发前端模块交付
- **W2-A（Hub 壳层 + 4 子模块 + 孤儿清理）**：
  - 重构 [StrainView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/StrainView.vue) 为 `WorkbenchHubLayout` 6 卡片工作台，保留 `[data-testid="quick-entry-btn"]` 懒挂载快速入库、唯一挂载 `SampleDetailDialog`、接入 `workflowBus.consume('strain')` 与 `pendingBlastDraft`。
  - 解耦 [FreezerDetailPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/FreezerDetailPanel.vue) & [useFreezerDetail.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/freezer/useFreezerDetail.ts) 重复弹窗。
  - 新建 [StorageModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/storage/StorageModule.vue)、[CatalogModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/CatalogModule.vue)（正式挂载 `StrainImportPanel`）、[AnalyticsModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/analytics/AnalyticsModule.vue)（接入实测配型与测序资产概览）、[TaxonomyModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/taxonomy/TaxonomyModule.vue) 及单测 [strainHubRouting.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/strainHubRouting.test.ts)。
  - 物理清理 10 个确认零引用孤儿遗留文件：`DragDropOverlay.vue`、`Freezer3DView.vue`、`FreezerSidebar.vue`、`PositionActionsMenu.vue`、`SearchFilterPanel.vue`、`SearchResultsList.vue`、`StrainDetailPanel.vue`、`StrainFilterPanel.vue`、`StrainHistoryPanel.vue`、`src/web-next/src/utils/mockStrainData.ts`。
- **W2-B（菌株-噬菌体配型谱子工作台）**：
  - 新建 `src/web-next/src/views/Strain/modules/matching/` 下的 [MatchingModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)、[useMatchingWorkspace.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts)、[MatchingMatrixGrid.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue)、[AssayCellDrawer.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/components/AssayCellDrawer.vue)、[CoverageAndBridgePanel.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue)、[EntityResolveModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/components/EntityResolveModal.vue) 及单测 [matchingModule.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/matchingModule.test.ts)。
- **W2-C（在线文档与数据插件子工作台）**：
  - 新建 `src/web-next/src/views/Strain/modules/connectors/` 下的 [ConnectorsModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue)、[useConnectorsWorkspace.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/composables/useConnectorsWorkspace.ts)、[ConnectorConfigModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/ConnectorConfigModal.vue)、[SyncPreviewDrawer.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/SyncPreviewDrawer.vue)、[PluginCatalogPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/PluginCatalogPanel.vue) 及单测 [connectorsModule.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/connectorsModule.test.ts)。

### 3. 前后端契约对齐与干湿分析回写闭环（Wave 3）
- 对齐 [matching_analytics.py](file:///f:/NCBI%20blast/src/backend/services/biobank/matching_analytics.py)（`total_assays`、`positive_assays`、`total_covered`）与 [genomic_bridge.py](file:///f:/NCBI%20blast/src/backend/services/biobank/genomic_bridge.py)（`total_assays`），并在前端 `CoverageAndBridgePanel.vue` / `AnalyticsModule.vue` / `biobankMatching.ts` 兼容对接。
- 修复 4 处 `useConfirmDialog()` 解构命名以满足 `phase3UiAndA11y.test.ts` 原生弹窗禁用静态门禁。
- 在 [PanGenomicsModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Analysis/modules/pan_genomics/PanGenomicsModule.vue) 与 [PhyloWorkbench.vue](file:///f:/NCBI%20blast/src/modules/phylo/components/PhyloWorkbench.vue) 补齐 `recordSampleAnalysisLink()` 幂等回写，打通从配型谱/样本库流转后的分析成果自动追溯。
- 在 [biobank_connectors.py](file:///f:/NCBI%20blast/src/backend/routes/biobank_connectors.py) 同步提交端点补齐 `invalidate_cache()` 与 WS 广播。

### 4. Electron 与前端全量门禁实测结果（最终编辑后实测）
- Electron 语法校验（`main.js` / `preload.js` / `dev-runner.js` / `electron-builder.config.js`）与 `node scripts/sync_version.mjs --check`：`[OK] 2.2.1`（退出码 `0`）
- `npm run lint:electron` & `npm run lint`：零错误零警告（退出码 `0`）
- `npm run test -- --run`：**`Test Files 41 passed (41)`，`Tests 194 passed (194)`**
- `npm run build`（`vue-tsc -b && vite build`）：**`built in 21.97s`**（退出码 `0`）

### 5. 后端全量离线回归与静态检查最终实测结果（最终编辑后实测）
- `ruff check src tests`：`All checks passed!`（退出码 `0`）
- `pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
- `python -m pytest -m offline -q`：**`397 passed in 247.62s (0:04:07)`**（退出码 `0`，零失败、零跳过）

### 6. 版本升级与路由挂载复核（v2.3.0）
- 递增 [version.json](file:///f:/NCBI%20blast/version.json) 至 `2.3.0`，执行 `node scripts/sync_version.mjs --write` 同步 3 处包清单，并对齐 4 处运行时兜底常量（`app_metadata.py`、`electron-shell/main.js`、`electron-builder.config.js`、`appMeta.ts`）。
- 复核并确认 [api_server.py](file:///f:/NCBI%20blast/src/backend/api_server.py) 正确挂载 `biobank_matching.router` 与 `biobank_connectors.router`。
- 提交前复跑：`ruff check src tests`（All checks passed!）、`pyright -p pyrightconfig.ci.json`（0 errors）、56 项核心后端测试全通过、`npm run lint:electron && npm run lint && npm run test -- --run && npm run build`（built in 18.39s，退出码 `0`）。
