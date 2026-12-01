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

### 7. 在线文档连接引导、腾讯文档扫码直连与布局紧凑重构（v2.3.1 增量优化）
- **目标表格权限实测诊断**：
  - 使用 `safe_urlopen` 实测探测用户提供的企业版链接 `https://saas.docs.qq.com/sheet/<企业文档ID>`（【腾讯文档企业版】菌株入库表），请求自动跳转至 `https://docs.qq.com/scenario/login.html`，页面判定为 `userType: guest`。结论：该文档受企业版腾讯文档登录权限保护，匿名 HTTP 请求无法读取表格数据，需依托企业管理员审批的 OpenAPI OAuth2 凭据或用户本人在浏览器完成微信/企业微信扫码后提取。
- **后端能力扩充**：
  - 新增 [url_parser.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/url_parser.py) 与接口 `POST /api/biobank/connectors/parse-url`：一键识别腾讯文档个人版 (`docs.qq.com`)、企业版 (`saas.docs.qq.com`) 与飞书多维表格 URL，提取 `file_id` / `doc_type` / `sheet_id` / `table_id` 并推荐连接器预填配置。
  - 新增 [tencent_docs_browser.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs_browser.py) (`TencentDocsBrowserConnector`, `plugin_id="tencent_docs_browser"`) 并注册至 [plugin_manager.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/plugin_manager.py)：复用 `get_launch_options(headless_override=False)` 启动可见浏览器供用户微信/企业微信扫码认证，会话档案持久化于 `storage/biobank/browser_profiles/tencent_docs/`（未登录抛出明确 `PermissionError`，不绕过认证/验证码，延迟导入 `playwright` 与 `openpyxl` 兼容离线 CI）。
  - 更新 [base.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/base.py) 新增 `ConfigFieldSchema.advanced` 字段，并在 [tencent_docs.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs.py) 中将 7 个 OAuth2/开发者高阶字段标记为 `advanced=True` 及补充填写提示。
  - 在 [biobank_connectors.py](file:///f:/NCBI%20blast/src/backend/routes/biobank_connectors.py) 补齐 `GET /api/biobank/oauth/callback`（HTML XSS 转义、零 Emoji、授权码展示页）、`POST /api/biobank/connectors/parse-url`、`GET /api/biobank/connectors/{connector_id}/browser-status` 与 `POST /api/biobank/connectors/{connector_id}/browser-login`。
- **前端界面布局与引导流程重构**：
  - [StrainView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/StrainView.vue)：仅在工作台首页、`storage`（保藏拓扑）与 `catalog`（台账）子页面展示 `#header-extra` 的 `+ 快速入库` 按钮，在 `matching`/`connectors`/`analytics`/`taxonomy` 等子页面自动隐藏，消除跨界面按钮干扰。
  - [ConnectorsModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue)：消除与工作台顶栏三重重复的标题头卡片，整合 3 个标签页与右侧按钮为单行工具栏；将空白页升级为 3 张场景卡片（腾讯文档扫码直连 [推荐]、零配置剪贴板/本地 Excel、企业 OpenAPI/飞书多维表格），并为扫码连接器卡片提供扫码状态徽章与一键触发按钮。
  - [MatchingModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)：将配型谱空态重整为 3 卡片入门引导（手工录入测定、同步在线表格/本地 Excel、自动解析关联菌株库）。
  - [ConnectorConfigModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/ConnectorConfigModal.vue) 与新抽出组件 [ConfigFieldRow.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/ConfigFieldRow.vue)：顶部增加智能链接解析栏（粘贴链接一键预填并推荐插件）、动态按插件展示参数获取步进指南（OpenAPI 附带一键切到扫码直连按钮）、默认折叠 `advanced` 开发者参数于 `<details>` 中，并支持在弹窗内直接点击「保存并打开浏览器扫码登录」。
- **本轮验证实测结果（最终编辑后实测）**：
  - `node scripts/sync_version.mjs --check`：`2.3.1` 全仓库一致（退出码 `0`）
  - `ruff check src tests`：`All checks passed!`（退出码 `0`）
  - `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
  - 核心后端 5 套件 `pytest`（含 [test_biobank_connectors_and_plugins.py](file:///f:/NCBI%20blast/tests/test_biobank_connectors_and_plugins.py)、[test_biobank_matching_and_archive.py](file:///f:/NCBI%20blast/tests/test_biobank_matching_and_archive.py)、[test_core_layer_and_task_db.py](file:///f:/NCBI%20blast/tests/test_core_layer_and_task_db.py)、[test_static_safety_guards.py](file:///f:/NCBI%20blast/tests/test_static_safety_guards.py)、[test_repo_hygiene.py](file:///f:/NCBI%20blast/tests/test_repo_hygiene.py)）：**`50 passed in 25.77s`**
  - 前端 `npm run lint:electron && npm run lint && npm run test -- --run && npm run build`：**`Test Files 41 passed (41)`，`Tests 195 passed (195)`，`built in 32.77s`**（退出码 `0`）。

### 8. 全仓库静态检查错误清零与 IDE 配置优化（v2.3.1）
- **新增连接器方法签名与配置修补**：
  - [tencent_docs_browser.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs_browser.py#L447-L454)：补齐 `fetch_sheet(..., **kwargs: Any)` 参数，对齐 `BaseDocConnector` 抽象契约，防止同步流水线透传参数时触发 `TypeError`，并在 [test_biobank_connectors_and_plugins.py](file:///f:/NCBI%20blast/tests/test_biobank_connectors_and_plugins.py#L710-L716) 补充 `raw_text=None` 回归校验。
  - [pyrightconfig.json](file:///f:/NCBI%20blast/pyrightconfig.json#L22-L29)：将 `executionEnvironments[0].extraPaths` 设为 `[".", "./vendor/ete4"]`，彻底消除 `src/` 内跨模块相对包导入的 79 条误报导入警告。
- **既有代码、测试与辅助脚本全量清零**：
  - 清理 10 个核心业务模块中遗留的 21+ 处 Pyright 类型报错：[pipeline.py](file:///f:/NCBI%20blast/src/analysis/annotation/pipeline.py)、[exporter.py](file:///f:/NCBI%20blast/src/analysis/phage_finder/exporter.py)、[manager.py](file:///f:/NCBI%20blast/src/assembly/manager.py)、[preprocess.py](file:///f:/NCBI%20blast/src/assembly/phage/preprocess.py)、[strain_db.py](file:///f:/NCBI%20blast/src/backend/strain_db.py)、[assembly_db.py](file:///f:/NCBI%20blast/src/core/assembly_db.py)、[orf_predictor.py](file:///f:/NCBI%20blast/src/core/bio_services/orf_predictor.py)、[ref_curator.py](file:///f:/NCBI%20blast/src/phylo/engines/reference/ref_curator.py)、[types.py](file:///f:/NCBI%20blast/src/analysis/pan_genomics/types.py)、[db.py](file:///f:/NCBI%20blast/src/analysis/annotation/db.py)。
  - 清理 3 个既有测试文件中的 81 处类型检查报错（[test_phase1_database_providers.py](file:///f:/NCBI%20blast/tests/test_phase1_database_providers.py)、[test_phase2_pangenomics_and_phylo_queue.py](file:///f:/NCBI%20blast/tests/test_phase2_pangenomics_and_phylo_queue.py)、[test_queue_cancel_recovery_suspend.py](file:///f:/NCBI%20blast/tests/test_queue_cancel_recovery_suspend.py)）以及 [generate_help_docs.py](file:///f:/NCBI%20blast/tools/generate_help_docs.py) 的 2 处 Ruff 问题。
- **最终静态与离线回归实测结果**：
  - `pyright -p pyrightconfig.ci.json`：**`0 errors, 0 warnings, 0 informations`**
  - `pyright -p pyrightconfig.json`：由 **`103 errors, 95 warnings`** 降至 **`0 errors, 17 warnings, 0 informations`**（仅余懒加载 `__all__` 与可选外部包提示）
  - `ruff check src tests tools/generate_help_docs.py`：**`All checks passed!`**
  - 受影响模块 8 个测试套件 `pytest`：**`75 passed in 28.93s`**
  - 前端 `vue-tsc -b --force --noEmit`、`eslint src --max-warnings=0`、`lint:electron`、Node 语法与版本一致性校验：全部退出码 `0`。

### 9. 扫码崩溃加固、全仓真实地址脱敏与插件市场边距优化（v2.3.1）
- **全仓脱敏清除**：替换 6 处代码、测试及记录文档中的真实企业表格示例地址/ID 为 `DExampleSheetId0001` 与 `<企业文档ID>`；重新构建前端产线 `dist/` 后全仓扫描命中数为 `0`。
- **扫码登录 500 崩溃修复与 File ID 容错**：
  - [tencent_docs_browser.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs_browser.py)：扩充企业微信/OneID 登录中转与会话 Cookie 识别；启动前先用 `inspect_headless_browser` 探测已有内核或系统浏览器以避免重复阻塞下载，失败自动回退系统浏览器；过滤无头专用参数并设置视口大小；抽取活跃页追踪、`_is_target_closed_error` 与 `_safe_close_context`，将用户提前关闭窗口时的 `TargetClosedError` 转为可读中文提示返回（`ok=False, closed_by_user=True`），彻底消除 HTTP 500。
  - [tencent_docs.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs.py)：新增 `_extract_clean_file_id()` 自动从误贴 URL 中提取纯 File ID，并在 [test_biobank_connectors_and_plugins.py](file:///f:/NCBI%20blast/tests/test_biobank_connectors_and_plugins.py) 补充对应离线回归测试。
- **插件市场边距与防错指引**：
  - [PluginCatalogPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/PluginCatalogPanel.vue)、[ConnectorsModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue)、[MatchingModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)：将已安装插件区统一包裹进 `.wb-card` 卡片并为工作台外框补充 `padding: 16px 20px 24px` 呼吸间距。
  - [ConnectorConfigModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/connectors/components/ConnectorConfigModal.vue)：新建切换插件时自动保留并剥离 `file_id`；明确指引区分腾讯云 OneID 与腾讯文档开放平台，避免错填 SSO 端点。
- **验证实测**：`ruff check src tests`（All checks passed!）、`pyrightconfig.ci.json`（0 errors）、`pyrightconfig.json`（0 errors, 17 warnings）、核心 5 套件 `pytest`（`51 passed in 17.49s`）、前端 `lint:electron && lint && test --run && build`（`Test Files 41 passed (41)`, `Tests 195 passed (195)`, `built in 17.95s`）。

### 10. 腾讯文档企业版菜单导出修复、非标准 `.xlsx` XML 回退引擎与短缓存（v2.3.1）
- **原因与修复（[tencent_docs_browser.py](file:///f:/NCBI%20blast/src/backend/services/biobank/connectors/tencent_docs_browser.py)）**：
  - 修复原选择器将 CSS 与 `text=` 混写且等待时机不足导致的导出菜单点击失败：新增 `_ensure_submenu_visible()` 先稳定等待并用独立定位器（`.menu-button-file` -> `.mainmenu-submenu-exportAs` -> `.mainmenu-item-export-local`）验证二级菜单真实可见后再触发下载。
  - 修复 `openpyxl` 解析腾讯文档导出工作簿非标准 `styles.xml`（`Fill() takes no arguments`）触发 `TypeError` 引发 500：改为内存字节流读取释放 Windows 文件锁，当遇到样式或结构解析异常时自动回退至纯标准库 XML 工作簿解析引擎（`_parse_xlsx_bytes_xml`）；在 [test_biobank_connectors_and_plugins.py](file:///f:/NCBI%20blast/tests/test_biobank_connectors_and_plugins.py) 新增对应离线回归测试。
  - 增加 120 秒导出字节短缓存（`export_cache.xlsx` / `export_cache_meta.json`），避免向导选表与差异预览期间重复启停浏览器。
- **端到端及门禁实测**：
  - 本地已扫码连接器端到端实测 `BiobankSyncPipeline().list_connector_sheets(...)`：首次 8.97 秒拉出全部 **20 张工作表**（1 张 `编码汇总` + 19 张属级菌株分表，合计 **503 株有效已入库菌株**），命中 120 秒短缓存后二次调用耗时 **0.069 秒**。
  - `ruff check src tests`：`All checks passed!`；`pyrightconfig.ci.json`：`0 errors`；`pyrightconfig.json`：`0 errors, 17 warnings`；核心 5 套件 `pytest`：**`52 passed in 16.37s`**。
