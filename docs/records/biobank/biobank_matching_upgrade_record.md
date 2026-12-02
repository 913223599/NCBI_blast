# 菌毒种库重构、配型谱与在线文档插件实施留档

> 对应计划：[biobank_matching_upgrade_plan.md](../../plans/biobank_matching_upgrade_plan.md)
> 周期：2026-12-01（v2.2.1 -> v2.4.0） | 状态：已完成并通过全仓 CI 门禁

## 1. 计划准备与 Wave 1 后端底座
- 建立实施计划 [biobank_matching_upgrade_plan.md](../../plans/biobank_matching_upgrade_plan.md) 与留档记录 `docs/records/biobank/biobank_matching_upgrade_record.md`。
- **配型谱、归档与干湿桥接**：
  - 新增 `src/backend/services/biobank/{schema.py,__init__.py,matching_store.py,matching_analytics.py,genomic_bridge.py,storage_archive.py}`、`src/backend/routes/biobank_matching.py` 与 `tests/test_biobank_matching_and_archive.py`。
  - `src/backend/strain_db.py` 接入 `ensure_biobank_schema` 与级联清理。
- **连接器、密钥隔离与插件底座**：
  - 新增 `src/backend/services/biobank/{secret_store.py,sync_pipeline.py}`、`connectors/{__init__,base,local_file_sync,clipboard_tabular,tencent_docs,feishu_bitable,plugin_manager}.py`、`src/backend/routes/biobank_connectors.py` 与 `tests/test_biobank_connectors_and_plugins.py`。
  - `.gitignore` 与 `electron-shell/main.js` 隔离 `.biobank_secrets.json`；`src/backend/api_server.py` 挂载 `biobank_matching.router` 与 `biobank_connectors.router`。

## 2. Wave 2 & Wave 3 前端工作台与干湿闭环
- **契约、词典与路由**：
  - 新增 `src/web-next/src/bridge/domains/{biobankMatching.ts,biobankConnectors.ts}` 聚合至 `electron-bridge.ts`。
  - 新增 `WorkbenchHubCard.vue`；1:1 扩充 `src/resources/locales/{zh_CN,en_US}/{strain,shell}.json`。
  - `router/index.ts` 新增 `/strain/{storage,catalog,matching,connectors,analytics,taxonomy}`；`CommandPaletteDialog.vue` 增 6 入口。
- **6 卡片工作台与子模块**：
  - `StrainView.vue` 重构为 `WorkbenchHubLayout`（保留 `[data-testid="quick-entry-btn"]`、唯一挂载 `SampleDetailDialog`、接入 `workflowBus.consume('strain')` 与 `pendingBlastDraft`）；解耦 `FreezerDetailPanel.vue` 与 `useFreezerDetail.ts`。
  - 新增 `StorageModule.vue`、`CatalogModule.vue`、`AnalyticsModule.vue`、`TaxonomyModule.vue` 与单测 `strainHubRouting.test.ts`。
  - 清理 10 个零引用孤儿文件（`DragDropOverlay.vue`、`Freezer3DView.vue`、`FreezerSidebar.vue`、`PositionActionsMenu.vue`、`SearchFilterPanel.vue`、`SearchResultsList.vue`、`StrainDetailPanel.vue`、`StrainFilterPanel.vue`、`StrainHistoryPanel.vue`、`mockStrainData.ts`）。
  - 配型谱模块（`views/Strain/modules/matching/`）：`MatchingModule.vue`、`useMatchingWorkspace.ts`、`MatchingMatrixGrid.vue`、`AssayCellDrawer.vue`、`CoverageAndBridgePanel.vue`、`EntityResolveModal.vue` 及 `matchingModule.test.ts`。
  - 连接器模块（`views/Strain/modules/connectors/`）：`ConnectorsModule.vue`、`useConnectorsWorkspace.ts`、`ConnectorConfigModal.vue`、`SyncPreviewDrawer.vue`、`PluginCatalogPanel.vue` 及 `connectorsModule.test.ts`。
- **契约对齐与回写闭环**：
  - `matching_analytics.py` 与 `genomic_bridge.py` 对齐 `total_assays`、`positive_assays`、`total_covered`；修复 4 处 `useConfirmDialog()` 解构命名。
  - `PanGenomicsModule.vue` 与 `PhyloWorkbench.vue` 接入 `recordSampleAnalysisLink()` 幂等回写；`biobank_connectors.py` 同步提交后调用 `invalidate_cache()` 并广播 WS。

## 3. v2.3.0 版本升级与挂载复核
- `version.json` 升至 `2.3.0`，`node scripts/sync_version.mjs --write` 同步 3 处包清单与 4 处运行时兜底（`app_metadata.py`、`electron-shell/main.js`、`electron-builder.config.js`、`appMeta.ts`），复核 `api_server.py` 路由挂载。

## 4. v2.3.1 在线引导、腾讯文档扫码与静态清零
- **权限诊断与扫码直连**：
  - `safe_urlopen` 探测企业版链接 `https://saas.docs.qq.com/sheet/<企业文档ID>` 跳转至登录页（`userType: guest`），确认匿名 HTTP 不可读。
  - 新增 `connectors/url_parser.py`（`POST /api/biobank/connectors/parse-url`）解析腾讯文档个人/企业及飞书 URL。
  - 新增 `tencent_docs_browser.py`（`plugin_id="tencent_docs_browser"`）复用 `get_launch_options(headless_override=False)` 启动可见浏览器扫码，会话存 `storage/biobank/browser_profiles/tencent_docs/`（未登录抛 `PermissionError`，延迟导入 `playwright`/`openpyxl`）。
- **参数分级、路由与布局**：
  - `base.py` 新增 `ConfigFieldSchema.advanced`、`tencent_docs.py` 标记 7 个高阶字段；`biobank_connectors.py` 新增 `GET /api/biobank/oauth/callback`、`parse-url`、`browser-status`、`browser-login`。
  - `StrainView.vue` 仅在 Hub 首页、`storage`、`catalog` 显示 `+ 快速入库`；`ConnectorsModule.vue` 与 `MatchingModule.vue` 整合单行工具栏与 3 场景引导卡；`ConnectorConfigModal.vue` 与 `ConfigFieldRow.vue` 增链接解析与高阶参数折叠。
- **全仓静态清零**：
  - `tencent_docs_browser.py` 补 `fetch_sheet(..., **kwargs: Any)` 并于 `test_biobank_connectors_and_plugins.py` 补 `raw_text=None` 回归；`pyrightconfig.json` 设 `extraPaths: [".", "./vendor/ete4"]` 消 79 条误报。
  - 清理 10 个核心业务模块 21+ 处与 3 个测试文件 81 处 Pyright 报错及 `tools/generate_help_docs.py` 2 处 Ruff 问题，Pyright 全仓报错由 `103` 降至 `0`（警告 `95 -> 17`）。
- **脱敏加固与菜单导出优化**：
  - 6 处真实企业地址/ID 脱敏为 `DExampleSheetId0001` 与 `<企业文档ID>`，重建 `dist/` 后全仓扫描命中 `0`。
  - `tencent_docs_browser.py` 接入 `inspect_headless_browser` 探测与系统浏览器回退，捕获 `TargetClosedError` 返 `ok=False, closed_by_user=True` 消 HTTP 500；`tencent_docs.py` 增 `_extract_clean_file_id()`；插件卡片统一 `.wb-card` 与 `padding: 16px 20px 24px`，区分 OneID 与开放平台。
  - 新增 `_ensure_submenu_visible()` 定位导出菜单；改用 `io.BytesIO` 释放 Windows 文件锁并在 `openpyxl` 遇到非标准 `styles.xml`（`Fill() takes no arguments`）时回退 `_parse_xlsx_bytes_xml`；增 120s 导出短缓存（`export_cache.xlsx`）。实测 `list_connector_sheets` 首次 `8.97s` 拉出 20 表（503 株），缓存命中 `0.069s`。

## 5. v2.5.0 在线主库清洗同步与批量保藏工作台
- **Schema 与多表清洗同步**：
  - `schema.py` 为 `biobank_connectors` 幂等追加 7 个自动同步字段。
  - `strain_sheet_normalizer.py` 实现 `__all_strain_sheets__` 多表合并（跳 `编码汇总`、`示例：` 行与预留空行），Excel 日期转 `YYYY-MM-DD`，拆解属码/`box_id`/`position`（保持 `freezer_id = NULL`），19-20 列存 `records.metadata` 并算 SHA-256 指纹。
  - `sync_pipeline.py`、`local_file_sync.py`、`tencent_docs_browser.py` 支持 `force_refresh`、`skip_unchanged_rows`、保护本地序列/人工坐标并软标记 `remoteSync.missingFromRemote = true`。
- **调度器与台账展现**：
  - `sync_scheduler.py`（`BiobankSyncScheduler`）绑定 `api_server.py` `lifespan`，支持启动重置 `checking`/`running` 僵尸状态、串行防锁与 WS 广播；`biobank_connectors.py` 增调度与自动同步路由；台账上限扩至 2000，回退显示 `sampleCode`、过滤 `remoteSync`。
  - 实测首次 `check_connector_now(..., force_refresh=True)` 导入 `503` 条（属码告警 0，`freezer_id IS NULL` 503/503），二次查新返 `unchanged` 零重复。
- **批量保藏工作台与远端写回**：
  - `schema.py` 与 `strain_sheet_normalizer.py` 新增 `biobank_genus_rules`（21 条 `BUILTIN_GENUS_RULES`）、`preservation_batches`、`preservation_batch_items`。
  - `preservation_allocator.py` 实现空缺优先顺延算号（每株 3 孔、每盒 10x10 最多 33 株 1-99 孔），未知属归 `ZJ` 并提供 `suggest_genus_code`、`build_label_print_payload` 与按分表 TSV 导出。
  - `remote_sheet_writer.py`（`TencentDocsBrowserWriter`）实现 DOM 写回及二次核验，失败保留本地台账并回退 TSV 与 `retry_remote_sync`；`preservation_service.py`、`biobank_preservation.py`、`sangon_16s_routes.py` 编排查新、落盘、16S 关联与提取。
  - 前端新增 `biobankPreservation.ts`、`preservationQueue`、`BlastResultsTable.vue` / `Sangon16SPipelineModule.vue` 派发、`PreservationWorkbenchModal.vue` 与 `GenusRulesPanel.vue`。
  - 基于 `database/strain.db`（503 条）只读算号：`SMBS0017` 命中第 19 行空缺 `SMBS-AA-49~51`（`gap=True`），`SMBS0021` 顺延 `SMBS-AA-61~63`；`QDBA0157` 落 `QDBA-AE-73~75`；未知属归 `ZJ0004`（`ZJ-AA-10~12`）并推荐 `MGBM`。

## 6. v2.5.0 词典与 `pypinyin` 属码、启动预检、语义对齐与文档重构
- **词典双向解析与 `pypinyin` 属码**：
  - `translation_data_manager.py` 增 `idx_chinese_nocase`、`reverse_lookup()` 与 `resolve_genus_names()` 结合 `TaxonomyProvider` 解析属名；`preservation_allocator.py` 与 `preservation_service.py` 移除 125 行 `_COMMON_CN_INITIALS` 与字头拼凑，改用 `pypinyin` + 词典服务（缺属名返 `needs_manual_genus=True`，缺依赖返 `missing_dependency='pypinyin'`）。
  - `blast_utils.py`、`parser.py`、`heterogeneity_detector.py`、`host_taxonomy.py`、`term_extractor.py`、`classification_rules.json`、`taxonomy_sync_service.py`、`useBatchImport.ts`、`TopologyScanner.ts` 抽离 `extract_latin_genus()` 与谱系解析替代静态表与前缀截断。
- **依赖清单与启动器预检**：
  - `requirements.txt`、`requirements-optional.txt`、`.github/workflows/ci.yml` 补 `pypinyin>=0.51.0`、`Pillow>=10.0.0`、`httpx>=0.27.0`、`python-multipart>=0.0.12` 及 6 项可选包（`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx`、`torch`）。
  - `dependency_manifest.py`、`verify_and_install_deps.py`、`electron-shell/{main,preload,electron-builder.config}.js`、`api_server.py` 接入 `--preflight-json`（`70ms` 完成），实现双态 Python 定位、核心缺失弹窗及 Sidecar 早退中断；`test_repo_hygiene.py` 固化 AST 导入-清单-预检守卫。
- **台账栏目语义对齐与只读实测**：
  - `strain_sheet_normalizer.py`（`NORMALIZER_SCHEMA_VERSION = "v2"`）、`sync_pipeline.py`、`schema.py` 过滤 34 条空壳行，拆入 `country`（省市）、`source`（非生物基质）并清空虚假 `host`，无序列不写 `sequence_type='DNA'`；`preservation_batch_items` 补 `country` 列。
  - 前端台账（`StrainListTable.vue` 等）及 `{zh_CN,en_US}/strain.json` 对齐首列 `sampleCode`、分离 `NCBI 登录号`/`名称`、`类型` 绑 `sampleType`、`菌株(原编号)` 显式编辑并修复生工 16S 导入。
  - 只读实测：`奇异变形杆菌 / Proteus mirabilis -> BXBP`，`尼泊尔玫瑰单胞菌 -> MGBR`；缓存表重清洗得 **469** 条有效菌株（跳 19 示例、1111 预铺、34 空壳），`with_country=403`、`with_source=465`、`with_host=286`、`non_host_leaked=0`、`with_seq_type=0`。

## 7. v2.5.1 空壳预留行清理、移除旧 14 位词典、405 修复与原生弹窗加固
- **空壳记录防入库与安全自动清理**：
  - `strain_sheet_normalizer.py`：对 `name` / `species` 增加占位符清洗并新增 `is_empty_shell_strain_record()`（忽略残留 `sequence_type='DNA'` 假阳性，要求无物种、无有效业务/冰箱位且 `metadata` 无额外实验或自定义键）。
  - `sync_pipeline.py` 与 `sync_scheduler.py`：插入前跳过空壳，失联扫描时跨本地 5 表及只读 `sequences.db` 零引用校验后自动 `DELETE` 空壳（含已标 `missingFromRemote=True` 存量空壳，不影响非空真实记录软标记）；指纹不变轮询时亦可执行清理并刷新缓存。
  - 已对本机 `database/strain.db` 安全执行清理：`34` 条 0 引用空壳预留行及 `1` 条废弃 `sys_config['codeLookup']` 已移除，`records` 精准剩余 `469` 条有效菌株（空物种 `0` 条）。
- **彻底移除旧 14 位词典体系（共删 18 文件，保留词典中心、NCBI `taxa.sqlite` 与 `sample_code`/`code_*` 复用列）**：
  - 后端删除 `src/backend/services/taxonomy_sync_service.py` 与 `scripts/maintenance/` 下 5 个旧脚本，移除 `routes/strains.py` 中 `codeLookup`/`taxonomy/sync` 路由及 `strain_db.py` `load_all_data` 的 `codeLookup` 返回；`test_repo_hygiene.py` 增设旧文件防回流断言。
  - 前端删除 `CodeLookupManager.vue`、`SampleCodeInput.vue`、`sampleCodeHelpers.ts`、`useCodeLookup.ts`、`useCodeGenerator.ts`、`useSerialCounter.ts`、`useTaxonomySync.ts`、`builtinCodes.ts`、`codeSystem.ts`、`sampleCodeHelpers.test.ts` 等 12 个文件；`TaxonomyModule.vue` 直接渲染 `GenusRulesPanel`；`SampleEntryDialog.vue` 与 `useBatchImport.ts` 改为新版直录/新编码规范且隔离 `sampleCode` 与 `accession`；`StrainListAdvancedSearch.vue` 移除幽灵 `SpeciesTreeSelector`。
- **修复生工 16S 405 接口与 `<KeepAlive>` 下 `<dialog>` `showModal` 崩溃**：
  - 405 根因系 `src/web-next/src/bridge/domains/biobankPreservation.ts` 误用连字符 `/api/other-tools/...`（后端 `routes/other_tools.py` 前缀为下划线 `/api/other_tools/...`），导致请求落入 `lan_share.py` SPA `GET` 通配路由；现已修正并显式提示序列提取失败，`tests/test_biobank_preservation_workflow.py` 改走 `other_tools.router` 防回归。
  - 新建 `src/web-next/src/utils/dialogHelper.ts`（`isConnected` 守卫 + jsdom 兼容回退），覆盖全仓全部 10 个原生 `<dialog>` 组件并为 `<KeepAlive>` 下 8 个弹窗接入 `onActivated` 自动弹出；确认控制台 `Insecure Content-Security-Policy` 仅开发态 Vite HMR 所需，打包态已收紧且不弹出警告。

## 8. 冰箱 3D 交互动画系统（Three.js 纯代码建模）
- **3D 建模与弹簧级联动画引擎（`src/web-next/src/components/strain/freezer3d/`）**：
  - `types.ts` & `animationEngine.ts`：建立 `gallery -> door_open -> rack_pulled -> box_open` 四段式物理状态机（`computeFreezer3DTransition`）、指数阻尼 `damp`/`dampAngle`、`prefers-reduced-motion` 无障碍支持及 2 台只读演示冰箱生成器（`createDemoFreezers`）。
  - `textureFactory.ts` & `geometryBuilders.ts`：纯 Canvas 程序化纹理（LCD 屏/架标牌/盒标签/地面）与按真实 `Freezer -> shelves -> cabinets -> drawers -> boxes -> positions` 数据 1:1 动态建模；共享几何材质，按需以 `InstancedMesh` 渲染冻存管并按 `sampleType` 着色，含 <= 1.0 Hz 高亮脉冲与 `DisposableBag` 显存释放。
  - `Freezer3DSceneController.ts`：实现展厅左右滑动切柜、内外门联锁开合、不锈钢冻存架抽拉、冻存盒飞出掀盖、自动视角聚焦与拖拽微调、Raycaster 精准拾取及按需停帧。
- **舞台与工作台双向联动**：
  - `Freezer3DStage.vue` & `freezer3d.css`：默认于 `StorageModule.vue` 启用 3D 视图（保留 2D 网格切换及 `1/2` 快捷键），无真实冰箱时展空态并提供带「演示预览 · 非真实库存」水印的可选体验；无 WebGL 环境降级切换 2D；`<KeepAlive>` 失活自动停帧，悬停与点击连通 `SampleDetailDialog` / `SampleEntryDialog`。
  - `StrainSidebar.vue`、`FreezerDetailPanel.vue`、`useFreezerDetail.ts`：支持从搜索结果点击「定位」动画直达目标冻存管，以及从 3D 框跳转 2D 盒网格。
  - `freezer3d.test.ts`、`resources/help/strain_bank.md`、`KeyboardShortcutsHelp.vue` 同步补充单测与操作说明。
- **3D 建模精细化、单层抽屉选盒与空白处回退升级**：
  - **五段式交互状态机与单层抽屉展示**：`types.ts` 与 `animationEngine.ts` 新增 `drawer_pulled` 阶段及 `pull_drawer` / `push_drawer` / `step_back` 动作，并导出 `resolveSceneClickIntent` 统一判定画布点选与空白处/外围回退上一步（区分拖拽与点击，支持 `box_open -> drawer_pulled -> rack_pulled -> door_open -> gallery` 逐级平滑收回）。
  - **防误触门禁、零干涉展盒与并发换架切盒**：`Freezer3DSceneController.ts` 按当前阶段动态裁剪 Raycaster 拾取集（未抽出架前绝不识别内部抽屉与冻存盒），通过 `computeBoxShowcaseLayout` 与 `computeBoxArcLift` 确保展示盒在抽屉最前端留足净空并沿抛物弧线越过相邻盒；切换冻存架/抽屉/盒时旧件快速归位与新件拉出并行执行，同时绝热内门按层级联延迟开启。
  - **BufferGeometry 合并与渲染性能优化**：新增 `geometryMergeUtils.ts` 合并机身、门体内衬绝热凸台、架体、U 型抽屉托盘、带加强筋盒盖及凹腔盒体，配合关门时 `interiorGroup.visible = false` 剔除、架未抽出时 `InstancedMesh` 静态代理、抽出后按需生成抽屉标签、共享指示灯材质及单盏共享腔灯、取消每帧 `updateMatrixWorld(true)` 并收紧阴影视锥，将场景 DrawCall 从千级压低至百级以内。
  - **新编码迁移、改名持久化与铭牌防遮挡升级**：新建 `freezerNaming.ts` 与 `actions-freezer.ts` `renameCabinet`/`renameBox`，统一切换至 `<冰箱>-L<层>-R<架>` 冻存架、两位字母盒号（`AA..ZZ`/`<属码>-AA`）及 `10x10`（`01~100`）标准孔位并迁移 `database/strain.db` 既有 `A1~A4`；`geometryBuilders.ts` 划定架顶独立铭牌帽头区间（`headerBottomY`）彻底消除对顶层托盘的遮挡，并增加真空泄压阀、螺旋调平脚、双道门封、内门转轴拨锁及旋盖管帽冠等细节；`Freezer3DSceneController.ts` 实现切柜自动平滑聚焦与原地贴图无闪烁更新；`Freezer3DStage.vue` 与 `FreezerDetailPanel.vue` 增设可收起右侧快捷栏与架/盒内联改名。

## 9. 阶段门禁与实测验收汇总表

| 阶段 | Ruff (`src tests`) | Pyright (`ci` / 全仓) | 后端 Pytest | 前端 Lint / Vitest / Build | 备注 |
| --- | --- | --- | --- | --- | --- |
| Wave 1 | All passed | 0 err / - | 72 passed (24.88s) | - | `node --check main.js` 退出 0 |
| Wave 2-3 | All passed | 0 err / - | offline: 397 passed (247.62s) | Lint 0 / 41 files, 194 tests / 21.97s | `sync_version --check` 2.2.1 退出 0 |
| v2.3.0 升级 | All passed | 0 err / - | 核心 56 passed | Lint 0 / Vitest 全过 / 18.39s | `api_server.py` 路由复核通过 |
| v2.3.1 扫码引导 | All passed | 0 err / - | 核心 5 套件 50 passed (25.77s) | Lint 0 / 41 files, 195 tests / 32.77s | `sync_version --check` 2.3.1 退出 0 |
| v2.3.1 静态清零 | All passed | 0 err / 0 err, 17 warn | 受影响 8 套件 75 passed (28.93s) | `vue-tsc` + ESLint + `lint:electron` 退出 0 | 全仓 Pyright 103 -> 0 errors |
| v2.3.1 脱敏加固 | All passed | 0 err / 0 err, 17 warn | 核心 5 套件 51 passed (17.49s) | Lint 0 / 41 files, 195 tests / 17.95s | 企业 ID 全仓扫描命中 0 |
| v2.3.1 导出缓存 | All passed | 0 err / 0 err, 17 warn | 核心 5 套件 52 passed (16.37s) | - | 首次 8.97s (20 表 503 株) -> 缓存 0.069s |
| v2.4.0 在线主库 | All passed | 0 err / 0 err, 17 warn | offline 406 项复验全过 (含 queue 7 passed) | Lint 0 / 41 files, 196 tests / 19.76s | 首次 503 条，二次 `unchanged` |
| v2.4.0 保藏台 | All passed | 0 err / 0 err, 17 warn | offline: 409 passed (236.58s) | Lint 0 / 42 files, 199 tests / 19.08s | `SMBS0017` 命中空缺，未写回远端 |
| v2.5.0 词典预检 | All passed | 0 err / 0 err, 17 warn | offline: 414 passed (252.60s) + 自愈 10 passed (4.49s) | Lint 0 / 42 files, 205 tests / 18.27s | `--preflight-json` 70ms；469 有效菌株 |
| v2.5.1 清理加固 | All passed | 0 err / 0 err, 17 warn | offline: 415 passed (253.18s) | Lint 0 / 41 files, 206 tests / 19.03s | 清理 34 空壳、删 18 旧文件、修 405 与弹窗 |
| v2.6.0 3D与编码 | All passed | 0 err / 0 err, 17 warn | 卫生+安全+分层 34 passed (14.04s) | Lint 0 / 43 files, 224 tests / 18.56s | 3D精细建模、五段物理交互、新架盒编码与改名 |
| v2.6.1 3D精修与联动 | All passed | 0 err / 0 err, 17 warn | 核心+守卫 75 passed (36.50s) | Lint 0 / 43 files, 235 tests / 11.62s / Build 34.68s | 底部零重叠与防呆切角、三级按需释放、实心拾取、BLAST/16S物理冰箱联动 |

## 10. 冰箱 3D 精密建模、底部零重叠重构与高对比铭牌贴图升级
- **机柜底部零重叠分段与贴图保真**：
  - `cabinetMeshBuilder.ts` 导出 `CABINET_LAYOUT_METRICS` 显式约束脚轮、底座、侧壁与顶冠纵向边界（`casterBottomY > 0` 且上下分段严格首尾相接，消除脚轮/支脚穿地与共面闪烁）。
  - `geometryBuilders.ts` 统一 `SharedFreezerAssets.tubeBodyGeo` 为 `THREE.BufferGeometry`，并与 `cabinetMeshBuilder.ts` / `boxDetailBuilder.ts` 将全部文字及标识贴片（LCD 屏、内门角标、架铭牌、抽屉前标、盒前侧标、盒顶俯视简标及行列坐标标尺）材质显式配置 `toneMapped: false`，隔绝 ACESFilmic 色调映射对文字对比度的冲刷。
- **场景渲染、物理开角与交互收口优化（`Freezer3DSceneController.ts`）**：
  - `WebGLRenderer` 像素比上限恢复至 `Math.min(window.devicePixelRatio || 1, 2)`，保留动画收敛停帧与按需唤醒功耗策略；主方向光补充 `shadow.normalBias = 0.015`、`shadow.bias = -0.0005` 消除斜向阴影条纹，并协同微调半球光、冷色补光与 `toneMappingExposure = 1.08` 提升金属与塑料质感。
  - 导出内外门安全极限角常量 `OUTER_DOOR_OPEN_ANGLE = -2.04`（约 -117 度）与 `INNER_DOOR_OPEN_ANGLE = -1.58`（约 -90.5 度），确保开合全过程内外门及侧壁凸台零碰撞。
  - 优化 `drawer_pulled` 阶段相机俯仰角、方位角与视点偏移，使抽出单层托盘及 5 个冻存盒盖顶标正中清晰呈现；非 `gallery` 精操作状态下，指针悬停外围背景冰箱或未选中机壳/门体网格时主动置空整机 `hoverInfo`，避免黑框浮窗遮挡视线。
- **单元测试补充（`__tests__/freezer3d.test.ts`）**：
  - 保留原有 15 项测试并新增 Test 16（验证 `CABINET_LAYOUT_METRICS` 分段衔接关系及内外门角安全余量）与 Test 17（在 headless 环境下构造全套标签材质并校验 `toneMapped === false`）。

## 11. 3D 冻存盒防呆切角修复、空盒位默认置空与三级按需加载释放升级
- **冻存盒前左 45 度防呆切角与空槽位标识（`geometryMergeUtils.ts`、`geometryBuilders.ts`、`boxDetailBuilder.ts`）**：
  - `geometryMergeUtils.ts` 导出 `CRYO_BOX_CHAMFER_SPAN = 0.075` 与 `createUnitEmptyBayMarkerGeometry`，修正 `unitCryoBoxBaseGeo` 与 `unitCryoBoxLidGeo` 前左防呆切角包络，消除底托板与底框凸边在前左直角小角区的穿出刺角。
  - 依据 `isBoxPhysicallyPresent(box, forceActive?)` 区分有样本物理盒与未占用空盒位：未抽出冻存架静态代理 `InstancedMesh` 仅渲染 `occupiedCount > 0` 的实体盒；抽出抽屉后空盒位默认隐藏 `physicalGroup` 并呈现 `emptyBayGroup` 定位标识，仅在点击打开空盒入库时临时显现实体盒并在合盖归位后对称释放复原。
- **三级按需加载与对称释放闭环（`Freezer3DSceneController.ts`）**：
  - 启用 `renderer.shadowMap.autoUpdate = false` 与 `shadowNeedsUpdate` 脏标记按需刷新阴影，`MAX_CACHED_BOX_DETAILS` 收敛至 `1`，悬停检查节流调整为 `40ms`，并新增 `isObjectVisibleInHierarchy` 过滤隐藏节点防止 Raycaster 穿透误触。
  - 初始化采用 `lazyInterior: true`，在 `stepAnimations` 与 `syncActiveBoxDetails` / `computeCameraPreset`（保障 `locate_sample` / `setState` 一步直达）协同调度三级按需构建与对称释放：`ensureFreezerInteriorBuilt` <-> `releaseFreezerInterior`、`ensureRackDetailedDrawersBuilt` <-> `releaseRackDetailedDrawers`、`ensureDrawerBoxLabelsBuilt` <-> `releaseDrawerBoxLabels` 及 `releaseBoxOverviewLabels`。
  - 原地改名（`prevSig === nextSig`）分支按 `interiorBuilt` 与 `drawersBuilt` 增量同步引用与贴图；`dispose()` 与全量重建前对称释放各冰箱内腔资源。
- **舞台交互与单元测试补充（`Freezer3DStage.vue`、`__tests__/freezer3d.test.ts`）**：
  - `Freezer3DStage.vue` 悬浮 Tooltip 为空盒位展示“空盒位（默认空置）· 点击放置并开盒入库”，右侧快捷导航空盒位按钮增加 `.is-empty-box` 虚线弱化区分。
  - `__tests__/freezer3d.test.ts` 保留 Test 1~17 并新增 Test 18（防呆切角几何边界）、Test 19（空盒位默认置空及静态代理与抽屉显隐）与 Test 20（三级按需加载与对称释放资源计数归零）。
- **实心点击区块代理与防误判空白处加固**：
  - `geometryBuilders.ts` 新增共享透明零绘制拾取材质 `invisibleHitMat` 与贴合槽位大小的 `RackRig.hitProxyMesh` / `DrawerRig.hitProxyMesh`，将空盒位 `hitPad` 覆盖略扩至 `1.04x`；未展开架通过整架实心区块识别，防止斜视角穿透至后排架或背壁。
  - `boxDetailBuilder.ts` 为 `tubeBodyMesh`、`tubeLiquidMesh` 绑定 `tube_grid` 元数据，为 `gridLinesMesh`、`colRuler`、`rowRuler`、`highlightRing` 绑定 `box` 元数据，并在 `Freezer3DSceneController.resolveSlotMeta` 支持管身/液柱/底窝反查孔位。
  - `Freezer3DSceneController.ts` 在 `drawer_pulled`/`box_open` 阶段将当前抽屉 `trayMesh` 与 `labelMesh` 纳入拾取防止盒隙穿透，结合 `animationEngine.ts` 点中当前已激活抽屉返回 `none`，并通过 Test 21 验证全空架斜视角拾取及开盒元数据完整性。

## 12. BLAST / 16S 入库与 2D/3D 冰箱全链路联动改造
- **批量保藏工作台物理冰箱映射与入库巡览（`usePreservationWorkbench.ts`、`PreservationWorkbenchModal.vue`）**：
  - 扩展 `freezerOptions`、`boxBindings`、`manualPhysicalBindings` 与 `updateBoxBinding(logicalBoxCode, spec)`，在 `planBiobankPreservation` 与 `commitBiobankPreservation` 请求中携带 `physical_bindings`。
  - 在算号明细表上方新增「物理冰箱位置映射」交互卡片区，支持按逻辑冻存盒切换 `auto` / `rack` / `box` / `logical_only` 模式、级联选择冰箱/层/架/抽屉/盒与勾选「将架重命名为属码」；存在 `physical_conflict === true` 时禁用「确认保藏」并给出冲突提示。
  - 提交成功后对 `source_module === 'blast'` 且含 `record_id` 的条目幂等调用 `recordSampleAnalysisLink()` 回写关联；若返回 `physical_tour_stops`，展示物理入库摘要与主按钮「在 3D 冰箱中查看入库动画」，写入 `strainStore.requestLocateIn3D({ mode: 'batch_tour', ... })` 并跳转 `/strain/storage`。
- **属码架存量认领弹窗与 3D 巡览消费（`LegacyClaimModal.vue`、`StorageModule.vue`）**：
  - 新建原生 `<dialog closedby="any" aria-labelledby="...">` 弹窗 `LegacyClaimModal.vue`（含 `!('closedBy' in HTMLDialogElement.prototype)` 外部指针回退与 `KeepAlive` 安全挂载），支持选择冰箱 -> 层 -> 冻存架（自动提取架名属码前缀）与属码候选统计、勾选「将该冻存架重命名为属码」，先调 `previewClaimLegacyToFreezer` 展示认领株数与盒映射表，确认后调 `commitClaimLegacyToFreezer` 刷新台账与拓扑占用，并派发「在 3D 冰箱中巡览」请求。
  - `StorageModule.vue` 工具栏新增「认领存量菌株」入口，并在 `onMounted`、`onActivated` 与 `watch(() => strain.pendingLocateRequest)` 统一消费 `single` 与 `batch_tour` 定位/巡览请求，3D 舞台未挂载时于本地暂存待挂载后自动回放。
- **生工 16S 结果列表回标防重与台账/详情 3D 定位闭环**：
  - `useSangonPipeline.ts` 与 `Sangon16SPipelineModule.vue` 基于 `strainStore.records` 计算 `preservedRowMap`（按原编号标准化匹配），新增「保藏状态」列展示绿色徽章 `已保藏 · <sampleCode>` 及「3D 定位」按钮；「全选当前鉴定结果」默认跳过已保藏记录防重，保留单行主动勾选复查能力。
  - `StrainListTable.vue`、`StrainListContainer.vue` 与 `SampleDetailDialog.vue` 为已绑定物理库位的记录增加「3D 定位」按钮，通过 `parseTubeSlotLabels` 展开一株三管孔位标签并经 `requestLocateIn3D` 跳转 `/strain/storage` 定位。
- **单测扩充与局部检查**：
  - `preservationWorkbench.test.ts` 新增 Test 8~10（物理映射改选与冲突拦截、BLAST 回写与 3D 巡览派发、生工 16S 已保藏回标与全选防重、`LegacyClaimModal` 原生弹窗与认领流程）；`freezer3d.test.ts` 新增 Test 22~23（`parseTubeSlotLabels` 区间展开与 `refreshFreezerOccupancy` 按逻辑盒名标记 3 孔、`resolveHighlightSlotLabels` 3 孔同步高亮、`Freezer3DStage.startBatchTour` 多盒/多株切换芯片与按钮 `type="button"` 校验）。
  - 局部校验：11 个改动前端文件 ESLint 0 errors，`vue-tsc --noEmit` 0 errors；`vitest run src/views/Strain/__tests__/ src/components/strain/freezer3d/__tests__/freezer3d.test.ts` 共 5 套件 53 tests 全部通过。

## 13. 台账勾选冲突修复、全站快捷多选与冻存盒挪盒全链路升级
- **台账勾选打开详情冲突修复与全站快捷多选**：
  - `StrainListTable.vue` 建立独立于 `activeId` 的 `selectionAnchorId` 连续选锚点，移除复选框点击回调中触发 `rowClick` 的冲突逻辑，并在主行与备份行 `<td class="col-checkbox">` 拦截冒泡；同时识别 `Shift`/`Ctrl`/`Meta` 行点击走范围/多选路径而不弹出 `SampleDetailDialog`，仅无修饰键普通点击行内容区触发详情打开，并在表头新增三态全选复选框。
  - `actions-records.ts` 扩展 `invertSelection`、`selectByIds` 与 `selectSameBoxRecords`，协同 `StrainListToolbar.vue` / `StrainListContainer.vue` 提供「反选 / 未入冰箱 / 已入冰箱 / 选同盒 / 清空」快捷多选。
  - `BlastResultsTable.vue`、`useSangonPipeline.ts` 与 `Sangon16SPipelineModule.vue` 同步补齐 `Shift` 范围连续勾选、`@click.stop` 防冒泡以及「选>=97% / 选未保藏 / 反选 / 清空」快捷按钮（兼容鼠标点击、`change` 赋值与键盘空格事件）。
- **后端单盒/多盒挪盒与互换事务引擎（`freezer_box_transfer.py`）**：
  - 新建 `preview_move_boxes` 与 `commit_move_boxes`，支持单盒迁移、跨冰箱批量迁移、链式移位（两阶段快照收集与腾空写入防覆写）以及单盒双向互换（`swap`）。严格仅迁移 `records` 物理外键与 `metadata.physicalBoxId`，保持逻辑 `position` 与 `metadata.boxCode` 不变，并在单事务内同步回写 `freezers.structure` 与生成 `physical_tour_stops`。
  - 在 `preservation_service.py` 与 `biobank_preservation.py` 新增 `/api/biobank/preservation/boxes/move/preview` 与 `/api/biobank/preservation/boxes/move/commit` 薄路由并保持缓存失效与 WebSocket 广播。
- **挪盒整理工作台与 2D/3D 多入口联动**：
  - 扩展 `biobankPreservation.ts` 桥接契约，新建 `useMoveBoxesModal.ts` 与原生 `<dialog closedby="any">` 组件 `MoveBoxesModal.vue`，支持按冰箱/架/关键词/有样本过滤、多盒 `Shift` 连选、目标区域「顺序分配至空槽位」、单盒 `swap` 切换及挪后一键在 3D 冰箱定位新位置。
  - 在 `StorageModule.vue` 工具栏（「3D 挪盒」/「表单挪盒」）、`Freezer3DStage.vue`（底部「3D 挪盒模式」、开盒态「收入暂存区挪盒」、右侧导航「入暂存区」/「挪走已选」）与 `FreezerDetailPanel.vue`（2D 单盒「挪走此盒」与「批量挪本层」）贯通入口。
- **3D 界面直接挪盒、独立「暂存区」与存量认领契约修复**：
  - 扩展 `freezer3d/types.ts`、`Freezer3DSceneController.ts`（`setRelocateOverlay` 驱动 3D 腾空变空槽/预放盒微抬高亮与 `onRelocateClickBox` 点击拦截），新建 `useFreezer3DRelocate.ts` 与独立浮窗 `Freezer3DRelocateDock.vue`，实现在 3D 界面直接点击实体盒收入暂存区、跨抽屉/架/冰箱点击空槽位放入或点原位放回及单事务提交。
  - 对称修复 `freezer_binding.py`（`extract_logical_box_code`）与 `freezerNaming.ts`（`extractLogicalBoxName`）短盒号丢属码前缀 Bug；清理 `biobankPreservation.ts`、`LegacyClaimModal.vue` 与 `preservationWorkbench.test.ts` 中存量认领旧字段兼容并直连后端真实契约字段与 `can_commit` 空态拦截。
- **验证与单测补齐**：
  - 后端补齐 `test_freezer_box_move_swap_chain_and_routes`（含交叉闭环换位）及短盒号前缀单测，前端补齐 `strainSelectionAndMoveBoxes.test.ts`、`preservationWorkbench.test.ts` 真实契约与 `freezer3d.test.ts` Test 24~25。

## 14. 界面入口按钮去重收敛与 3D 空盒/空孔位悬停占位冻存管升级
- **保藏工作台冗余按钮收敛（`StorageModule.vue`、`Freezer3DStage.vue`、`FreezerDetailPanel.vue`）**：
  - 移除顶部工具栏重复的 `+ 添加冰箱`（保留左侧 `StrainSidebar`、0 冰箱空态面板及 `Ctrl+N` 快捷键）；将「3D 挪盒」与「表单挪盒」收敛为唯一入口按钮「挪盒整理」（`storage-move-boxes-btn`，3D 视图直接切换 3D 挪盒暂存区并高亮「退出挪盒」，2D 视图直接弹出 `MoveBoxesModal`，暂存区顶部保留唯一「表单挪盒」切换按钮）。
  - 移除 `Freezer3DStage.vue` 底部与右侧栏重复的 `收入暂存区挪盒`、`3D 挪盒模式` 及 `multiMoveMode` 多选冗余代码，并移除 `FreezerDetailPanel.vue` 2D 盒头并排冗余的 `批量挪本层`；同时修正 `box_open` 态悬停盒框时的 Tooltip 文案，消除误显外层“空盒位（默认空置）”提示。
- **3D 空孔位隐形拾取柱与悬停占位冻存管（`geometryBuilders.ts`、`boxDetailBuilder.ts`、`Freezer3DSceneController.ts`）**：
  - `SharedFreezerAssets` 新增 `ghostTubeBodyMat` 与 `ghostTubeCapMat` 共享半透明青蓝色占位管材质；`boxDetailBuilder.ts` 在 `emptySlots` 构建覆盖孔格高度的零绘制 `emptySlotHitMesh` 防止斜视角射线被隔栅抢走，并构建全局盒内唯一复用的 `hoverGhostTubeGroup`（管身、管盖与孔底定位环，禁用 `raycast` 零干扰），导出 `updateBoxHoverGhostTube(boxRig, slotLabel)`。
  - `Freezer3DSceneController.ts` 在 `resolveSlotMeta` 映射 `emptySlotHitMesh`，在 `updateHover` / `clearHover` / `setState` 实时更新空孔位占位冻存管显隐并在 `stepAnimations` 叠加柔和微浮（遵循 `prefers-reduced-motion`）。
- **单测补齐**：
  - 更新 `strainHubRouting.test.ts` 与 `freezer3d.test.ts`（Test 24~25），并新增 Test 26 验证空盒全空孔位 `emptySlotHitMesh` 数量/元数据、悬停 `01` 孔占位冻存管精确定位与显隐切换及 `raycast` 零干扰屏蔽。
