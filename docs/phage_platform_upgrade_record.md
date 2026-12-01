# 噬菌体平台升级实施与验证过程留档

> 对应主计划：[phage_platform_upgrade_plan.md](phage_platform_upgrade_plan.md)
> 启动时间：2026-11-30
> 当前完成节点：Phase 0（P0 紧急止血、科研诚信修复与僵尸代码拆除）已全部完成并通过全仓 CI 门禁验证

---

## Phase 0：紧急止血、科研诚信修复与僵尸代码拆除

### 1. 执行分工与并发隔离矩阵（四路并发）

| 工作包 | 负责范围 | 状态 | 新增测试文件 |
| :--- | :--- | :---: | :--- |
| **W0.1** | 清除假数据与防静默 Demo | 已完成 | `src/web-next/src/views/__tests__/phase0IntegrityUi.test.ts` (10 tests) |
| **W0.2** | 高危前端状态与交互硬 Bug 修复 | 已完成 | `src/web-next/src/views/__tests__/phase0UxBugs.test.ts` (6 tests) |
| **W0.3** | 后端 6 项数据正确性与断链修复 | 已完成 | `tests/test_phase0_backend_fixes.py` |
| **W0.4** | 高危僵尸孤岛与零引用死代码拆除 | 已完成 | `tests/test_phase0_dead_code_guard.py` |

---

### 2. 各工作包实改明细

#### W0.1：科研诚信去假数据与防静默 Demo
- **`WorkspaceGenomeArchitecture.vue`**：
  - 新增 `extractValidCoords` 严格校验 `start > 0 && end > start`，彻底移除 `lysisProteins`/`tailProteins` 编造的 `12000 + idx*900` / `28000 + idx*1200` 假坐标与 `clusters` 编造的 `estStart = 2000 + cIdx*750`；
  - 移除 Layer 1 写死高亮框 `<rect x="590" width="180">`、Layer 2 写死的 `divergenceSignalBins` 静态热力数组、以及 Layer 3 写死的 `gp_holin`/`gp_endo`/`gp_spanin`/`acr_01`/`imm_02`/`hyp_03` 假基因；
  - 缺失真实坐标、样本对不足或缺乏局部机制数据时，分别渲染 `[data-testid="arch-no-coords-empty"]`、`[data-testid="arch-no-density-empty"]`、`[data-testid="arch-no-hotspot-empty"]` 空态提示。
- **`WorkspaceCocktailDeRedundancy.vue`**：
  - 移除硬编码的 `算法决策置信度: 高 (94%)`，替换为基于真实样本数与安全合格率的 `evidenceSummary`。
- **Figure Studio 6 大工具与 `StudioPreviewStage.vue`**：
  - `studio.ts` 扩展 `StudioRenderResponse.metadata?: Record<string, unknown>`；
  - `ViridicHeatmapTool.vue`、`GenomeMapTool.vue`、`SyntenyRibbonTool.vue`、`DiversityWindowTool.vue`、`GeneNetworkTool.vue`、`HostMatrixTool.vue` 均新增 `hasValidInput` 计算属性：无真实数据时禁用主渲染按钮且严禁静默发送 `use_demo: true`；`HostMatrixTool` 默认 `matrixCsv` 置空；仅显式点击「加载演示数据」时才以 `use_demo: true` 触发示例渲染；
  - `StudioPreviewStage.vue` 根据 `result?.metadata?.is_demo` 渲染常驻 `[data-testid="studio-demo-watermark"]` 警示条。

#### W0.2：高危前端状态与交互硬 Bug 修复
- **`AssemblyView.vue`**：在 `running` 与 `AssemblyResults` 分支间新增 `isFailedOrAbortedStatus`（覆盖 `failed`/`error`/`cancelled`/`aborted`）专属诊断面板（`[data-testid="assembly-failed-panel"]`），展示失败/中止状态、错误信息、日志尾部与「新建配置重试」按钮。
- **`PhageOverlayMap.vue` + `usePhageOverlayMap.ts` + `phageOverlayMap.css` + `PhageDiscoveryResults.vue`**：
  - 拆除 `.feature-inspector` 与 `.region-pills-bar` 的 `v-else` 互斥，两者独立共存；
  - 为基因检查器增加 `[data-testid="close-feature-inspector-btn"]` 与画布空白点击清除选中；
  - 为区段聚焦条补充 `[data-testid="active-region-structure-btn"]` 并经 `PhageDiscoveryResults.vue` 透传 `open-structure`；
  - 移除 `@wheel.prevent`，改为仅 `Ctrl`/`Meta + 滚轮` 拦截缩放，恢复长页面正常滚动。
- **`App.vue` + `PhyloWorkbench.vue`**：
  - `App.vue` 将 `KeepAlive` 更新为 `:max="6" :exclude="['HelpView']"`（移出 `FigureStudioView`），并删除残留 `TreeViewGlobalHook` / `win.treeView` 死钩子；
  - `PhyloWorkbench.vue` 增加 `onActivated` / `onDeactivated` 保留切换状态，仅真正 `onUnmounted` 时调用 `store.dispose()`。
- **`stores/app.ts` + `NotificationStack.vue`**：
  - `error` 级别通知默认常驻（`duration: 0`），暴露 `dismissNotification`；
  - `NotificationStack.vue` 使用原生 `popover="manual"` 并锚定至右下角（`bottom: 20px; right: 20px;`），避免被 `<dialog>` Top-Layer 遮挡，并增加关闭按钮与错误通知一键复制按钮。
- **`AnalysisView.vue` + `AnnotationSetup.vue` + `AnnotationResults.vue`**：
  - `AnalysisView.vue` 返回工具列表或切换工具时重置一次性跨模块载荷；
  - `AnnotationSetup.vue` 接收非空 `initialFasta` 后通过 `nextTick(() => void inspectCurrentFasta())` 自动预检多 Contig；
  - `AnnotationResults.vue` 仅对非纯细菌样本展示「尾部形态与结构预测」按钮。

#### W0.3：后端 6 项数据正确性与接口断链修复
- **`src/analysis/phage_finder/manager.py` & `exporter.py`**：`func_mods_map` 透传 `att_site`；`regions.tsv` 末尾追加 `att_dr_seq`, `att_dr_len_bp`, `att_mismatches`, `att_near_integrase`, `att_both_intergenic`；GFF3 与核心/侧翼 GBK 写入 `attL` / `attR` 标准 `repeat_region` 特征；`result.json` 保留 `att_site`。
- **`src/analysis/pan_genomics/engine.py`**：鸡尾酒互补对统计优先读取 `orthogonal_pairs` 并兼容回退 `synergy_pairs`。
- **`src/figure_studio/renderers/viridic_renderer.py`**：保留解析后的 `newick_root`，新增 `_plot_newick_on_axis` 在 `tree_triangle` 模式下按叶序精确绘制 Newick 分支，解决左侧进化树空白问题。
- **`src/figure_studio/data_bridge.py` & `src/backend/routes/figure_studio.py`**：修复 `genome_length` 优先读取 `summary.get("total_length")`；`parse_gbk_source` 补充 `tmRNA`/`CRISPR`/`repeat_region`；6 个渲染接口移除无输入静默 Demo 兜底（`use_demo=False` 且缺真实输入时显式返回 HTTP 400），并写入 `metadata={"is_demo": bool}`。
- **`src/analysis/annotation/engines/prodigal_engine.py`**：替换子串匹配缺陷为精确 ID 与后缀匹配，消除 `_1` 误匹配 `_10`。
- **`src/backend/routes/strains.py`**：在 `{sample_id}` 路由前注册 `GET /api/strain/sequences/search` 与 `DELETE /api/strain/sequence/{seq_id}`；修复 `import_strains_from_paths` 批量记录键名为 `id`、`name`、`sampleCode`、`species`、`sequence`、`addedAt`。

#### W0.4：高危僵尸孤岛与零引用死代码拆除
- **修改解绑**：`src/backend/api_server.py` 解绑 `analysis.router`；`src/web-next/src/bridge/domains/analysis.ts` 删除 7 个 0 调用遗留对比方法；`src/blast/local_blast.py` 删除 0 引用 `LocalBatchProcessor`。
- **物理拆除（15 项）**：
  - `src/backend/routes/analysis.py`、`src/backend/analysis_db.py`、`src/analysis/manager.py`、`src/analysis/sequence_utils.py`、`src/analysis/ncbi_tree_tool.py`
  - `src/analysis/comparison/`、`src/analysis/engines/`、`src/analysis/services/`、`src/analysis/parsers/`、`src/analysis/core/`
  - `src/backend/utils/assembly_queue.py`、`src/backend/utils/sanger_processor.py`、`src/assembly/utils/ncbi_downloader.py`、`src/assembly/NODE`
  - `src/web-next/src/views/Analysis/components/AnalysisVariantTable.vue`
- **已守卫保留**：`src/backend/utils/assembly_report*.py`（待确认后续是否退役）与 `src/utils/phage_dataset/ncbi_downloader.py`。

---

### 3. 全仓审阅与 CI 门禁最终验证结果（全部在最终改动后实测通过）

1. **后端 Ruff 静态检查**：
   - 命令：`ruff check src tests`
   - 结果：`All checks passed!`（退出码 `0`）
2. **后端 Pyright 类型检查**：
   - 命令：`.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`
   - 结果：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
3. **后端全量离线回归 + 安全/卫生守卫测试**：
   - 命令：`$env:PYTHONPATH="."; $env:PYTHONUTF8="1"; .\.venv\Scripts\python.exe -m pytest -m offline -q`
   - 结果：`293 passed in 85.98s`（退出码 `0`，涵盖新增 `test_phase0_backend_fixes.py`、`test_phase0_dead_code_guard.py` 及全仓卫生/Emoji/UTF-8/安全守卫测试）
4. **Electron 语法与版本同步校验**：
   - 命令：`node --check electron-shell/main.js && node --check electron-shell/preload.js && node --check electron-shell/dev-runner.js && node --check electron-shell/electron-builder.config.js && node scripts/sync_version.mjs --check`
   - 结果：`[OK] package.json == 2.1.0`、`electron-shell` & `web-next` 版本一致，语法零错误（退出码 `0`）
5. **前端 Electron Lint + ESLint + 全量 Vitest + vue-tsc + Vite 生产编译**：
   - 命令：`Set-Location "src\web-next"; npm run lint:electron && npm run lint && npm run test -- --run && npm run build`
   - 结果：
     - `lint:electron` & `eslint src`：零错误零警告；
     - `vitest --run`：`Test Files 25 passed (25)`，`Tests 100 passed (100)`（含新增 `phase0IntegrityUi.test.ts` 与 `phase0UxBugs.test.ts`）；
     - `vue-tsc -b && vite build`：1150 modules transformed，`built in 19.42s`（退出码 `0`）。

---

## Phase 1：已有生信底座全线接通与数据库管理补齐（已完成）

### 1. 阶段实施概况

Phase 1 先完成公共生信服务底座与类型契约扩展，再拆分为 4 个并发工作包（W1.1 至 W1.4）同步实施，最后针对 `src/core` 分层架构守卫完成 `resolve_db_dir` 与轻量 WSL 运行时原语下沉解耦。依照用户确认要求，保留 `src/backend/utils/assembly_report*.py` 并重新对接 CheckV 完整度与污染度数据。

### 2. 工作包实施清单

#### 2.1 Step 1：共享核心生信底座与分层解耦
- 新增 `src/core/bio_services/` 目录（`__init__.py`、`checkv_service.py`、`defense_scanner.py`、`orf_predictor.py`），统一提供 CheckV 本地库探测/`quality_summary.tsv` 解析/SHA-256 磁盘缓存/WSL 安全调用、DefenseFinder + dbAPIS 抗防御与宿主免疫 HMM 并发扫描、以及 11/4/15 遗传密码表自动选择与 `Pyrodigal` ORF 预测。
- 将 `src/analysis/phage_structure/genetic_code_selector.py` 重构为复用 `src.core.bio_services.orf_predictor`。
- 向后兼容扩展 `src/analysis/annotation/types.py` 中的 `AnnotationRunRequest`、`AnnotationSummary`、`SafetyHitItem`、`SafetyAuditResult`。
- 为彻底解除 `src.core` 反向依赖 `assembly`/`workbench` 包的双向循环依赖（`test_zero_bidirectional_package_cycles_in_src`）：
  - 在 `src/core/bio_db_markers.py` 扩展 `dir_has_content`、`dir_has_files` 与 `resolve_db_dir`，并由 `src/workbench/models/tool_config.py` 复用；
  - 新增 `src/core/wsl_runtime.py`（`wsl_is_available`、`wsl_get_best_distro`、`to_wsl_path`、`reset_wsl_distro_cache`），并由 `src/assembly/env/wsl_manager.py` 与 `src/core/bio_services/{checkv_service,defense_scanner}.py` 统一调用。
- 新增测试：`tests/test_phase1_bio_services_core.py`。

#### 2.2 W1.1：CheckV 全线接线与 `assembly_report` 重构保留
- 保留并重接 `src/backend/utils/assembly_report.py` 的 `_parse_checkv()`（优先读取 `checkv_res/quality_summary.tsv`，兼容旧布局 `phageannotationstep/checkv_res/` 与 `checkv_summary.json` 回退）；联动更新 `src/assembly/manager.py`（PHAGE 模式输出 CheckV 摘要）、`src/backend/services/assembly_metrics_service.py` 与 `src/backend/routes/assembly.py`（提供 `GET /report/{task_id}` 及 `GET/POST /report/{task_id}/export` 含路径穿越保护）。
- 打通 `src/analysis/phage_finder/{types,manager,exporter}.py`、`src/analysis/phage_structure/{types,completeness_gate,morphotype_classifier,manager}.py`（落地 T1.1 CheckV 完整度门控）及 `src/phylo/engines/reference/ref_curator.py` 的统一 CheckV 调用与指标输出。
- 新增测试：`tests/test_phase1_checkv_integrations.py`。

#### 2.3 W1.2：安全审计门控、DefenseFinder 扫描与生活史/CheckV 融合
- 更新 `src/analysis/annotation/deep_audit.py`：为 CARD/VFDB 本地 BLASTp 命中加入覆盖度门控（`qcov >= 60%`、`scov >= 50%`）、输出 `borderline_hits` 边界告警分级，同时保持 7 列结果向后兼容。
- 移除 `src/analysis/annotation/functional_assigner.py` 中冗余未消费的安全扫描逻辑 `_annotate_safety_flags`。
- 在 `src/analysis/annotation/{fuser,pipeline,manager}.py` 集成 DefenseFinder / dbAPIS 抗防御与宿主免疫扫描结果融合、噬菌体生活史分类（`classify_phage_lifestyle`）以及 CheckV 质量评估阶段与 `checkv_json` 持久化入库。
- 新增测试：`tests/test_phase1_annotation_safety_lifestyle.py`。

#### 2.4 W1.3：遗传密码表/tRNA 贯通、前噬菌体 BINS 优化与前端注释展示
- 贯通 `src/analysis/annotation/engines/{pharokka_engine,builtin_engine,prodigal_engine}.py` 与 `src/analysis/annotation/builtin_annotator.py` 对 `genetic_code`（11 / 4 / 15）及 tRNA/ncRNA 注释产物的透传与解析。
- 修复 `src/phage_discovery/{inference/protein_gate,experts/expert_c_orf}.py`：引入 `METAGENOMIC_BINS_11` 与动态终止密码子集，避免重编码/常规噬菌体序列被混用密码表误截断。
- 升级 `src/web-next/src/views/Analysis/modules/annotation/{types.ts,components/AnnotationResults.vue}` 展示 CheckV 完整度/污染度、生活史结论、使用的遗传密码表与抗防御/安全边界审计结果。
- 新增测试：`tests/test_phase1_orf_and_engines.py`、`src/web-next/src/views/__tests__/phase1AnnotationUi.test.ts`。

#### 2.5 W1.4：生物数据库 Provider 补齐与脚本安全重构
- 扩展 `src/backend/utils/bio_db/{providers,subprocess_runner}.py`：完善 `InpharedDatabase`、`CheckVDatabase`、`IctvVmrDatabase`、`PtfPfamDatabase` 与 `CddPfamDatabase`（支持自动 `makeprofiledb` 建库）等管理能力。
- 更新 `database/registry.json` 与重构 `database/fetch_phagescope.py`：全面清除 Emoji 表情与 `create_subprocess_shell` 等高危子进程写法，统一 UTF-8 与安全参数数组调用（`database/` 二进制与外部库资源依 `.gitignore` 规则不纳入 Git 版本跟踪）。
- 新增测试：`tests/test_phase1_database_providers.py`。

#### 2.6 Phase 1 全链路查漏补全
- **后端与干净 CI 环境兼容**：
  - 在 `src/core/bio_db_markers.py` 新增受 Git 跟踪的 `DEFAULT_DATABASE_REGISTRY`（覆盖全部 15 个默认生物数据库），由 `ToolConfig.get_remote_registry()` 作为默认兜底；并在 `src/backend/utils/bio_db_manager.py` 导出 `InpharedDatabase`、`CheckVDatabase`、`IctvVmrDatabase`、`PtfPfamDatabase`。
  - 修复 `tests/test_phase1_database_providers.py` 中直接读取 `.gitignore` 忽略目录文件（`database/registry.json`、`database/fetch_phagescope.py`）的 3 个用例在干净 CI 环境中优雅 `pytest.skip`，并新增恒定运行的 `DEFAULT_DATABASE_REGISTRY` 与导出契约测试。
  - 重构 `src/phage_discovery/teachers/checkv_teacher.py` 复用 `src/core/resource_guard.py`、`src/core/wsl_runtime.py`（`to_wsl_path`、`wsl_get_best_distro`）与 `locate_checkv_db()` 自动探测，并在 `tests/test_phase1_checkv_integrations.py` 补充单元测试。
- **前端配置开关、参数透传与结果展示闭环**：
  - [AnnotationSetup.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Analysis/modules/annotation/components/AnnotationSetup.vue)：密码表新增 Code 15（TAG->Gln 重编码噬菌体），高级参数补齐 `auto_select_genetic_code`、`enable_dnaapler`、`enable_checkv`、`enable_defense_scan` 开关及表单初始值。
  - 噬菌体结构模块（`phage_structure/{types.ts,useStructureSetup.ts,usePhageStructure.ts,StructureSetup.vue,StructureResults.vue}`）：密码表新增 Table 15，透传 `auto_select_genetic_code` / `phold_trigger_mode` / `enable_ai_classifier` / `enable_checkv`，并在 `StructureResults.vue` 展示 CheckV 完整度与污染度徽章。
  - 前噬菌体发现模块（`phage_discovery/{types.ts,usePhageDiscoverySetup.ts,usePhageDiscovery.ts,PhageDiscoverySetup.vue,PhageDiscoveryResults.vue}`）：补齐 `enable_checkv` 勾选与 `submitTask` 透传，并在区段结果表展示 `checkv` 质量徽章与 `attL/attR` 整合位点徽章。
  - 基因组组装模块（`Assembly/{types.ts,AssemblyResults.vue}`）：在 `AssemblyResultData` 接入 `checkv` 摘要，在 `AssemblyResults.vue` 展示 CheckV 质量评估条并新增「导出 HTML 报告」入口（对接 `GET /api/assembly/report/{task_id}/export?format=html`）。
  - 在 `src/web-next/src/views/__tests__/phase1AnnotationUi.test.ts` 补充覆盖上述 4 项组件的前端单元测试。

### 3. 全仓审阅与 CI 门禁最终验证结果

1. **后端 Ruff 静态检查**：
   - 命令：`ruff check src tests`
   - 结果：`All checks passed!`（退出码 `0`）
2. **后端 Pyright 类型检查**：
   - 命令：`.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`
   - 结果：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
3. **后端全量离线回归 + 核心分层与安全守卫测试**：
   - 命令：`$env:PYTHONPATH="."; $env:PYTHONUTF8="1"; .\.venv\Scripts\python.exe -m pytest -m offline -q`
   - 结果：`328 passed in 142.90s (0:02:22)`（退出码 `0`，涵盖 Phase 1 与查漏补全全部新增离线测试、`test_zero_bidirectional_package_cycles_in_src`、`test_static_safety_guards.py` 与 `test_repo_hygiene.py`）
4. **Electron 语法与版本同步校验（代码定稿后实测）**：
   - 命令：`node --check electron-shell/main.js && node --check electron-shell/preload.js && node --check electron-shell/dev-runner.js && node --check electron-shell/electron-builder.config.js && node scripts/sync_version.mjs --check`
   - 结果：`[OK]`，版本 `2.1.0` 一致，退出码 `0`
5. **前端 Electron Lint + ESLint + 全量 Vitest + vue-tsc + Vite 生产编译（代码定稿后实测）**：
   - 命令：`Set-Location "src\web-next"; npm run lint:electron && npm run lint && npm run test -- --run && npm run build`
   - 结果：
     - `lint:electron` & `eslint src`：零错误退出码 `0`；
     - `vitest --run`：`Test Files 26 passed (26)`，`Tests 105 passed (105)`（含 `phase1AnnotationUi.test.ts` 5/5 passed）；
     - `vue-tsc -b && vite build`：1150 modules transformed，`built in 53.24s`（退出码 `0`）。

---

## Phase 2：架构消重、基础设施收口与前后端底座统一（已完成）

### 1. 阶段实施概况

Phase 2 按照 Wave 2A（核心底座并发搭建）-> Wave 2B（4 路文件互斥子智能体重构接入）-> Wave 2C（11 个兼容薄壳清退、`api_server.py` 接线与全量 CI 验证）分波次执行完毕，完成了后端 7 大重复生信底座收口、11 个兼容转发薄壳清退、统一任务队列与 5 套任务数据库继承 `BaseTaskDB`、泛基因组持久化队列与 Heaps' Law 100 次置换、`PhyloJobExecutor` 并发排队保护，以及前端工作台壳/统一输入组件/SVG 渲染内核三大底座抽离。

### 2. 分波次实施清单

#### 2.1 Wave 2A：前后端共享核心底座搭建
- **后端核心运行时 `src/core/bio_runtime/`（零上层包反向依赖）**：
  - 新建 `__init__.py`、`wsl_paths.py`（`to_wsl_path`、`build_wsl_scratch_dir`）、`blast_runner.py`（`prepare_short_db_target`、`run_blast_cli`）、`phold_adapter.py`（`check_phold_db_ready`、`build_phold_proteins_predict_cmd`、`build_phold_proteins_compare_cmd`、`parse_phold_predictions_tsv` / `parse_phold_predictions_text`、`release_gpu_memory`）、`phrog_catalog.py`（`CorePhrogCatalog`、`get_core_phrog_catalog`）、`upgma.py`（`upgma_cluster_from_distance`、`upgma_cluster_from_similarity`）、`ictv_thresholds.py`（ICTV / OrthoANI / OrthoAAI 阈值常量与分类函数）、`category_classifier.py`（下沉 `AnnotationFuser` 纯字符串功能分类规则引擎）。
  - 新增测试：`tests/test_phase2_bio_runtime.py`。
- **前端统一 SVG 渲染内核 `genomeTrackKernel.ts` & 分类规则消重**：
  - 新建 `src/web-next/src/utils/genomeTrackKernel.ts`，收口极坐标、比例尺、`1-2-5` 刻度步长、线性与环形双向箭头/高亮弧带路径、序列滑窗与波形多边形生成、`Ctrl/Meta + 滚轮` 缩放门控、SVG/PNG 导出及 `resolveFeatureCategory` 分类着色表。
  - 将 `src/web-next/src/views/Analysis/modules/viewer/utils/render.ts`（382 行）删除 158+ 行过期复制正则并瘦身为 95 行兼容层；删除零引用孤儿 `src/web-next/src/views/Analysis/modules/viewer/core/TrackLayoutEngine.ts`（-126 行）。
  - 统一改造 `GenomeViewerModule.vue`（修复普通滚轮 `preventDefault` 问题）、`useGenomeViewer.ts`、`calculations.ts`、`parser.ts`、`usePhageOverlayMap.ts`、`StructuralOperonTrack.vue`、`pangenomeVariants.ts` 与 `WorkspaceGenomeArchitecture.vue`（优先消费后端 `category` 字段）；新增 `src/web-next/src/utils/__tests__/genomeTrackKernel.test.ts`。

#### 2.2 Wave 2B：四路并发领域接入、持久化与前端工作台重构
- **W2.1-Adopt（`BlastLabelCache` 重命名与业务对接 `bio_runtime`）**：
  - 将 `src/workbench/models/annotation_manager.py` 迁移重命名为 `src/blast/label_cache.py`（`BlastLabelCache` / `get_blast_label_cache`，修正 `root_dir = Path(__file__).resolve().parents[2]` 并删除空壳方法 `full_sync_from_disk` / `batch_update_from_blast`），物理删除原文件并更新 `src/blast/engine.py`、`src/backend/api_server.py`、`src/backend/routes/core.py`、`tests/test_other_tools_api.py`。
  - 对接 `fuser.py`、`functional_assigner.py`、`deep_audit.py`、`protein_search/blast_runner.py`、`phage_dataset/indexer.py`、`contig_depth.py`、`phage_structure/phrog_catalog.py`、`phrog_teacher.py`、`terl_extractor.py`、`phold_engine.py`、`sequence_annotator.py`、`phold_teacher.py`、`viridic_ani.py`、`qc_auditor.py`、`nj.py` 与 `viridic_renderer.py` 至 `src/core/bio_runtime/` 与 `src/core/compat.py`；为 `phage_finder/exporter.py` 与 `phage_structure/exporter.py` 导出的 GBK `CDS` 补充 `/category` qualifier。
  - 新增测试：`tests/test_phase2_blast_label_cache_and_adoptions.py`。
- **W2.2-QueueDB（统一队列基座 & `AssemblyDB` 无损迁移继承 `BaseTaskDB`）**：
  - 在 `src/core/task_db.py::BaseTaskDB` 参数化 `step_column`、`cancelled_status` 与 `_now_value()`；`src/core/assembly_db.py::AssemblyDB` 无损迁移继承 `BaseTaskDB`（保持表结构、动态 `DB_PATH`、`PRAGMA table_info` 迁移与 `None` 安全反序列化），`src/backend/utils/persistent_queue.py` 移除裸 `sqlite3.connect` 改用 `assembly_db.reset_interrupted_tasks()`。
  - 在 `src/core/serial_queue.py` 提取 `UnifiedTaskQueueBase` 统一 `BaseAsyncTaskQueue` 与 `BasePausableSerialQueue`，收口事件循环自愈、DB 重置自愈、原地切片重排/剔除与 GPU 显存回收，并补齐四端队列快照标准兼容键；同步优化 `annotation/queue.py`、`phage_finder/queue.py`、`phage_structure/queue.py`。
  - 新增测试：`tests/test_phase2_queue_and_assembly_db.py`。
- **W2.2-PanPhylo（`pan_genomics` 异步持久化 + Heaps' Law 100 次置换 + `PhyloJobExecutor` 并发排队）**：
  - 新建 `src/analysis/pan_genomics/{db.py,queue.py,manager.py}`（`PanGenomicsDB(BaseTaskDB)`、`PanGenomicsQueue(BaseAsyncTaskQueue)`、`PanGenomicsManager` 含 16 条有界 LRU 与磁盘 `result.json` 回读）；改造 `routes/pan_genomics.py` 移除无界 `_RESULTS_CACHE`，新增 `POST /submit`、`GET /history`、`GET /queue/status`、`GET /{task_id}/status`、`POST /{task_id}/cancel`、`DELETE /{task_id}` 并兼容 `async_mode=False/True`。
  - `engine.py` 脱离 `os.getcwd()` 依赖，将 `_calculate_heaps_law_and_dilution_curve` 升级为固定种子 100 次随机排列置换统计并消除裸异常；`clustering_tree.py` 复用 `bio_runtime.upgma`；`ani_calculator.py` 复用 `ictv_thresholds` 并移除硬编码个人盘符路径；`types.py` 为尾部/裂解蛋白补齐默认 `category`。
  - `src/phylo/pipeline/executor.py` 新增 `max_concurrent_jobs` / `max_queue_size` 有界队列、输入 FASTA 落盘隔离、优雅取消与任务结束自动接续调度；`archive_store.py` 开启 WAL；`routes/phylo.py` 新增 `GET /api/phylo/queue/status` 与 `QUEUE_FULL -> 429`；`src/web-next/src/modules/phylo/stores/usePhyloStore.ts` 补齐终态 WS 事件 `job_id` 校验防串台。
  - 新增测试：`tests/test_phase2_pangenomics_and_phylo_queue.py`。
- **W2.3-ShellInput（前端底座一 `AnalysisWorkbenchShell` + `useTaskQueueWorkbench` & 底座二 `UnifiedBioInput`）**：
  - 新建 `useTaskQueueWorkbench.ts` 与 `AnalysisWorkbenchShell.vue` 统一四大工作台（`AnnotationModule`/`useAnnotation`、`PhageDiscoveryModule`/`usePhageDiscovery`、`PhageStructureModule`/`usePhageStructure`、`AssemblyView`/`useAssembly`），保留全部 HTTP/WS 竞态防倒退、终态锁定与轮询/日志自愈不变量，并为 `useAnnotation` 补齐兜底轮询与日志上限。
  - 提升 `src/web-next/src/components/bio/ContigSelector.vue`、改造精简 `SearchableSampleSelect.vue`、新建 `UnifiedBioInput.vue` 替换 `AnnotationSetup` 与 `PhageDiscoverySetup` 的散落输入区，同时彻底清除两处硬编码 `results/assembly/${tid}/assemblerstep/assembly_run/assembly.fasta` 与裸 `fetch()`（同步更新 `annotationSetupHelpers.test.ts`）；并在 Figure Studio 4 工具（`GenomeMapTool`/`DiversityWindowTool`/`GeneNetworkTool`/`ViridicHeatmapTool`）接入 `SearchableSampleSelect.vue` 替换裸任务 `<select>`。
  - 新增测试：`src/web-next/src/composables/__tests__/useTaskQueueWorkbench.test.ts` 与 `src/web-next/src/components/bio/__tests__/unifiedBioInput.test.ts`。

#### 2.3 Wave 2C：11 个兼容薄壳清退与服务队列接线
- 在 `src/backend/api_server.py` 将 `pan_genomics_queue` 注册至 `queue_registrations`，并在 `src/backend/utils/bio_db/__init__.py` 补齐导出 4 个新增 Provider 类。
- 全仓迁移 71 个 `src/`/`tests/`/`scripts/` 文件及本地 `database/fetch_phagescope.py` 的导入至 `src.core.*`，并物理删除 11 个纯转发兼容薄壳：
  - `src/backend/broadcaster.py`、`src/backend/utils/assembly_db.py`、`src/backend/utils/assembly_gbk_fixer.py`、`src/backend/utils/assembly_storage.py`、`src/backend/utils/bio_db/downloader.py`、`src/backend/utils/bio_db/parallel_downloader.py`、`src/backend/utils/blast_utils.py`、`src/backend/utils/compat.py`、`src/backend/utils/json_encoder.py`、`src/phylo/runtime/resource_guard.py`、`src/utils/resource_guard.py`。
- 将 `tests/test_core_layer_and_task_db.py` 与 `tests/test_resource_guard_and_hygiene_p2.py` 升级为薄壳零回流 AST 守卫与 5 套 `BaseTaskDB` 家族验证。

### 3. 全仓审阅与 CI 门禁最终验证结果

1. **后端 Ruff 静态检查**：
   - 命令：`ruff check src tests`
   - 结果：`All checks passed!`（退出码 `0`）
2. **后端 Pyright 类型检查**：
   - 命令：`.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`
   - 结果：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
3. **后端全量离线回归 + 核心分层与安全守卫测试**：
   - 命令：`$env:PYTHONPATH="."; $env:PYTHONUTF8="1"; .\.venv\Scripts\python.exe -m pytest -m offline -q`
   - 结果：`355 passed in 217.50s (0:03:37)`（退出码 `0`，涵盖 Phase 2 全部新增离线测试、薄壳零回流/零循环依赖守卫、`test_static_safety_guards.py` 与 `test_repo_hygiene.py`）
4. **Electron 语法与版本同步校验（前端代码定稿后实测）**：
   - 命令：`node --check electron-shell/main.js && node --check electron-shell/preload.js && node --check electron-shell/dev-runner.js && node --check electron-shell/electron-builder.config.js && node scripts/sync_version.mjs --check`
   - 结果：`[OK]`，版本 `2.1.0` 一致，退出码 `0`
5. **前端 Electron Lint + ESLint + 全量 Vitest + vue-tsc + Vite 生产编译（前端代码定稿后实测）**：
   - 命令：`Set-Location "src\web-next"; npm run lint:electron && npm run lint && npm run test -- --run && npm run build`
   - 结果：
     - `lint:electron` & `eslint src`：零错误退出码 `0`；
     - `vitest --run`：`Test Files 29 passed (29)`，`Tests 131 passed (131)`（含 `genomeTrackKernel.test.ts`、`useTaskQueueWorkbench.test.ts` 与 `unifiedBioInput.test.ts`）；
     - `vue-tsc -b && vite build`：1161 modules transformed，`built in 18.10s`（退出码 `0`）。

- 本地基线提交：`9f8cf80`（`feat(phage-platform): 完成 Phase 2 架构消重、生信运行时收口、统一队列持久化与前端三大底座抽离`，共 165 个文件变更）。

---

## Phase 3：信息架构重塑、跨模块闭环与样本库升级（已完成）

### 1. 阶段实施概况

Phase 3 按照 Wave 3A（样本资产库后端升级与全局流转/任务中心底座）-> Wave 3B（正式嵌套路由与科研阶段导航、任务中心抽屉、样本库前端升级与 `HostMatrixTool` 联动）-> Wave 3C（全链路双向流转接线与分析关联回写、五大重型工作台交互精修）-> Wave 3D（全量前后端与 Electron CI 门禁校验与留档）分波次执行完毕，完成了全站信息架构升级、跨模块分析流转闭环、噬菌体样本资产库四维度扩展与五大重型分析工作台交互精修。

### 2. 分波次实施清单

#### 2.1 Wave 3A：样本库后端资产表升级与全局流转/任务中心底座
- **W3.3-Backend（样本库子资产表、序列库兼容修复与新接口）**：
  - 在 `src/backend/strain_db.py` `_init_db()` 中幂等新增 `phage_host_assays`、`sample_analysis_links`（含 `(sample_id, module, task_id)` 唯一约束）与 `sample_batches` 三张表及相关索引，在 `delete_freezer`、`delete_records_batch`、`clear_all` 中同步级联清理孤儿记录；保持 `/api/strain/load` 轻量加载，并新增详情查询、`build_host_matrix`（输出标准数值矩阵与 Figure Studio 可直接解析的 `matrix_csv`）、CRUD 辅助方法及线程隔离连接管理。
  - 修复 `src/backend/sequence_db.py` `save_sequence` 仅读 snake_case 字段导致前端 camelCase 请求写入时 `sample_id` 落空（`NULL`）的缺陷，并补充 `gc_content` / `created_at` 幂等列迁移。
  - 在 `src/backend/routes/strains.py`（严格遵守零 `api_server` 导入约束）新增 `GET /api/strain/record/{record_id}`、`GET/POST/DELETE /api/strain/assays`、`GET /api/strain/assays/matrix`、`GET/POST/DELETE /api/strain/links`、`GET/POST/DELETE /api/strain/batches*`、`POST /api/strain/import_text` 与 `POST /api/strain/import_ncbi`（`Accession` 白名单校验 + `src/core/http_guard.py::safe_urlopen`）。
  - 新增离线测试：`tests/test_phase3_strain_assets.py`（8 项用例）。
- **W3.2-CoreStores（全局流转总线 `workflowBus` 与全局任务中心 `taskCenter`）**：
  - 新建 `src/web-next/src/stores/workflowBus.ts`：定义 `ArtifactRef`、`WorkflowTargetModule` 与 15 项正式路由 `WORKFLOW_ROUTE_MAP`，实现 `registerRouter`、`dispatchTo`（无路由容错）、单次消费防覆盖的 `consume` 与近期流转历史追踪。
  - 新建 `src/web-next/src/stores/taskCenter.ts`：聚合 `assembly`、`annotation`、`phage_discovery`、`phage_structure`、`pan_genomics`、`phylo`（`/queue/status` + `/jobs/active`）与 BLAST 任务，订阅 `wsClient.ts` 事件并调用 `httpClient.ts`，兼容 `{}`/`null`/`undefined` 安全兜底，提供统一取消、清除完成态与全局抽屉控制。
  - 新建通用动作组件 `src/web-next/src/components/common/SendToMenu.vue` 与自动回写辅助 `src/web-next/src/utils/analysisLinkRecorder.ts`。
  - 新增单元测试：`src/web-next/src/stores/__tests__/workflowBus.test.ts` 与 `src/web-next/src/stores/__tests__/taskCenter.test.ts`（共 13 项用例）。

#### 2.2 Wave 3B：正式嵌套路由重塑、任务中心抽屉与样本库前端全面升级
- **W3.1-RoutingNavTaskCenter（按科研阶段重组路由导航与顶栏收敛）**：
  - 重构 `src/web-next/src/router/index.ts` 建立 `/sequence/*`、`/genome/*`、`/comparative/*`、`/studio/*`、`/automation/*` 正式路由与子工具路由，保留 `/blast`、`/assembly`、`/tree`、`/other-tools`、`/analysis` 无损兼容重定向与查询参数。
  - 更新 `App.vue` 保持 `<KeepAlive :max="6" :exclude="['HelpView']">`（保留 `FigureStudioView` 缓存且不挂死钩子），挂载 `workflowBus` 路由、全局 `taskCenter` 与新建 `src/web-next/src/components/common/TaskCenterDrawer.vue`。
  - 更新 `AnalysisView.vue`、`FigureStudioView.vue`、`OtherToolsView.vue` 实现 URL 路由与本地 `activeTool` 双向同步及无 `vue-router` 单测环境自动降级；更新 `AppSidebar.vue`（保持 9 个顶级 `nav-item` 与科研阶段分组标题及窄屏自动折叠）、`AppHeader.vue`（阶段 > 页面语义面包屑与任务中心徽标按钮）、`WorkbenchHubLayout.vue`（子工具激活时收敛为紧凑操作条消除双层顶栏冗余）与 `CommandPaletteDialog.vue`（全站主路由、15 个二级子工具及活跃任务直达搜索）。
  - 对称更新 `src/resources/locales/zh_CN/shell.json` 与 `src/resources/locales/en_US/shell.json`（均保持 188 个对称键）；新增 `src/web-next/src/router/__tests__/phase3RoutingAndNav.test.ts`。
- **W3.3-StrainUiHostMatrix（样本库实体 UI 升级、表单与导入修复、`HostMatrixTool` 联动）**：
  - 更新 `bridge/domains/settingsAndStrain.ts` 与 `stores/strain/{types,actions-sync,actions-records,actions-import,index}.ts` 对接全部新增资产接口与逻辑快速入库。
  - 修复 `PhageForm.vue` 与 `SampleEntryDialog.vue`：消除 `Phage` 重复宿主输入框并双向同步 `host` / `metadata.hostStrain`；统一 `lifestyle`（`Lytic`/`Temperate`/`Uncertain`/`Unknown`，兼容 `Virulent -> Lytic`）、ICTV 形态词表与 `titer` 字段（兼容旧 `potency`）及 `PFU/mL`/`TCID50/mL` 默认单位联动；支持无物理库位快速逻辑入库并完整保存 `SampleCodeInput` 6 个编码细分字段。
  - 修复 `useBatchImport.ts` 类型嗅探优先级与缺失列映射，同步修正 `ImportTemplateManager.ts` 模板列定义；完成 `StrainImportPanel.vue` 的文本导入（`importStrainText`）与 NCBI 导入（`importStrainNcbi`）实现。
  - 升级 `SampleDetailDialog.vue` & `useSampleDetail.ts` 新增「宿主裂解谱 / EOP」、「传代批次与效价」、「关联生信分析」三大子资产 Tab 与顶部反向发起分析区；`StrainView.vue` 新增 `+ 快速入库`（`v-if="showQuickEntry"` 懒挂载）；`HostMatrixTool.vue` 在严守默认空态红线前提下新增「从样本库导入实测宿主谱」（`.btn-import-strain`）一键拉取实测宿主矩阵。
  - 新增单元测试：`src/web-next/src/components/strain/__tests__/phase3StrainUpgrade.test.ts`（7 项用例）。

#### 2.3 Wave 3C：全链路双向流转接线与五大重型工作台交互精修
- **W3.2-HandoffWiring（双向流转发射/消费接线与关联自动回写）**：
  - 在 `AssemblyResults.vue`、`AnnotationResults.vue`（保持纯细菌隐藏噬菌体专属动作规则）、`PhageDiscoveryResults.vue`（支持选中区段或整株 FASTA）统一接入 `<SendToMenu>`。
  - 在 `AnnotationModule.vue` / `AnnotationSetup.vue`、`PhageDiscoveryModule.vue` / `usePhageDiscoverySetup.ts`、`PhageStructureModule.vue` / `useStructureSetup.ts` 及 Figure Studio（`DiversityWindowTool.vue`、`ViridicHeatmapTool.vue`、`GeneNetworkTool.vue`）通过 `watch(..., { immediate: true })` + `onActivated` 双保险接入 `workflowBus.consume(...)`，适配 `<KeepAlive>` 单次消费并严守无负载空态。
  - 在 `AssemblyView.vue`、`AnnotationModule.vue`、`PhageDiscoveryModule.vue`、`PhageStructureModule.vue` 携 `sampleId` 完成分析后通过 `recordSampleAnalysisLink()` 自动幂等回写 `/api/strain/links`。
  - 新增单元测试：`src/web-next/src/views/__tests__/phase3WorkflowHandoff.test.ts`。
- **W3.4-WorkbenchPolish（五大重型工作台交互精修与联动打通）**：
  - **噬菌体结构工作台（`StructureResults.vue` + 3 子图）**：拆分为 4 个清晰 Tab，落地 T3.2 三档证据等级徽章（`Tier 1` / `Tier 2` / `Tier 3`），打通 `TailMorphotypeDiagram`、`StructuralOperonTrack`、`TmpRulerChart` 与蛋白表共享高亮（`selectedLocusTag`），打开 `Protein3DViewerModal` 自动传入 `defaultResidueRange`。
  - **比较基因组工作台（`PanGenomicsModule.vue` + `SampleFilterPopover.vue`）**：结果加载完成后自动折叠顶部样本栏，修正过时文案，接入 `workflowBus` 消费与 `<SendToMenu>`；修复 `SampleFilterPopover` 外部点击与 `Escape` 自动关闭及卸载清理。
  - **系统发育工作台（`PhyloWorkbench.vue` + `PublicationFigurePreview.vue`）**：重组为 4 步引导 Stepper，抽离 `useSharedPhyloStyle()` 统一交互画布与出版导出样式配置，接入 `workflowBus` 消费与 `<SendToMenu>`。
  - **Figure Studio（`StudioPreviewStage.vue`、`GenomeMapTool.vue`、`SyntenyRibbonTool.vue`）**：支持轨道拖拽及无障碍按钮重排、补全多套科研 `palette` 配色、接入 `workflowBus` 消费并在 `StudioPreviewStage` 新增最多 6 次渲染的快照历史对比条（保留 `is_demo` 水印）。
  - **基因组浏览器（`GenomeViewerModule.vue` + `useGenomeViewer.ts` + `genomeViewer.css`）**：修复线性图谱切换偏移与自适应居中问题，新增 `features-sidebar` 折叠/展开按钮，接入 `workflowBus.consume('viewer')`。
  - 新增单元测试：`src/web-next/src/views/__tests__/phase3WorkbenchPolish.test.ts`（5 项用例）。

### 3. 全仓审阅与 CI 门禁最终验证结果

1. **后端 Ruff 静态检查**：
   - 命令：`ruff check src tests`
   - 结果：`All checks passed!`（退出码 `0`）
2. **后端 Pyright 类型检查**：
   - 命令：`.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`
   - 结果：`0 errors, 0 warnings, 0 informations`（退出码 `0`）
3. **后端全量离线回归 + 样本资产库 + 分层与安全守卫测试**：
   - 命令：`$env:PYTHONPATH="."; $env:PYTHONUTF8="1"; .\.venv\Scripts\python.exe -m pytest -m offline -q`
   - 结果：`363 passed in 232.39s (0:03:52)`（退出码 `0`）
4. **Electron 语法与版本同步校验（前端定稿后实测）**：
   - 命令：`node --check electron-shell/main.js && node --check electron-shell/preload.js && node --check electron-shell/dev-runner.js && node --check electron-shell/electron-builder.config.js && node scripts/sync_version.mjs --check`
   - 结果：`[OK]`，版本 `2.1.0` 一致，退出码 `0`
5. **前端 Electron Lint + ESLint + 全量 Vitest + vue-tsc + Vite 生产编译（前端定稿后实测）**：
   - 命令：`Set-Location "src\web-next"; npm run lint:electron && npm run lint && npm run test -- --run && npm run build`
   - 结果：
     - `lint:electron` & `eslint src`：零错误退出码 `0`；
     - `vitest --run`：`Test Files 35 passed (35)`，`Tests 163 passed (163)`；
     - `vue-tsc -b && vite build`：1171 modules transformed，`built in 18.59s`（退出码 `0`）。

---

## 五、Phase 4（收敛范围：仅实施 W4.1 噬菌体特异组装前/后处理）实施与验收记录（2026-12-01）

### 1. 阶段范围修订结论
根据用户确认与 [phage_platform_upgrade_plan.md](file:///f:/NCBI%20blast/docs/phage_platform_upgrade_plan.md) 调整结果，Phase 4 正式收敛为仅交付 **W4.1（噬菌体特异组装前/后处理）**；原规划中的 `W4.2 / W4.3 / W4.4` 暂缓推进，而遗留自噬菌体结构域的 `T2.3 / T2.4 / T3.1` 统一剥离至 [phage_structure_optimization_plan.md](file:///f:/NCBI%20blast/docs/phage_structure_optimization_plan.md) 下的独立数据获取与维护轨道执行。

### 2. W4.1 核心交付清单

#### 2.1 后端核心引擎与流水线编排
- **新增 [src/assembly/phage/\_\_init\_\_.py](file:///f:/NCBI%20blast/src/assembly/phage/__init__.py)、[preprocess.py](file:///f:/NCBI%20blast/src/assembly/phage/preprocess.py)、[postprocess.py](file:///f:/NCBI%20blast/src/assembly/phage/postprocess.py)**：
  - **去宿主过滤（`dehost_reads`）**：优先调用 `minimap2`，不可用时自动降级至内置规范 21-mer 索引过滤；严格维持 PE R1/R2 同步配对输出并遵循 `get_safe_cpu_budget()` 核心留空预算。
  - **超高深度自动下采样（`downsample_reads_if_needed`）**：估算测序深度高于 `300x` 时执行流式 Reservoir 同步配对下采样至目标覆盖度（默认 `150x`），严格控制内存占满风险。
  - **终端重复检测与环化裁剪（`detect_dtr_itr` / `verify_circularity_by_reads`）**：识别 DTR / ITR 末端冗余序列，并通过跨首尾接缝读段支持数校验真实成环后裁去重复端。
  - **PhageTerm 风格末端包装策略推断（`infer_packaging_strategy`）**：统计正反链起止覆盖峰值比（`tau_fwd` / `tau_rev`，附带低深度峰值保护避免稀疏读段误判），结合 DTR 证据推断 `cos` / `pac` / `DTR` / `headful` / `unknown`。
  - **TerL 起点标准化旋转导出（`locate_terl_start` / `reorient_genome_to_terl` / `run_phage_assembly_postprocess`）**：优先调用 `dnaapler`，不可用时通过 `pyrodigal` + `hmmsearch`（`results/phylo/cache/terl_phrogs.hmm`）或 Walker A/B 保守基序定位 `TerL` 起点及链向，对环化骨架按正链 `TerL` 起始位点统一旋转并输出 `assembly_phage_standardized.fasta` 与 `phage_assembly_report.json`。
- **新增步骤节点 [phage_preprocess_step.py](file:///f:/NCBI%20blast/src/assembly/steps/phage_preprocess_step.py) 与 [phage_postprocess_step.py](file:///f:/NCBI%20blast/src/assembly/steps/phage_postprocess_step.py)**，并接入 [src/assembly/manager.py](file:///f:/NCBI%20blast/src/assembly/manager.py)（在 `PHAGE` / `VIRUS` 类型任务下按配置自动触发前置清洗并在组装后生成标准化 FASTA 后交由 `run_checkv_quality` 质检）。
- **结果聚合与下载路由**：
  - [src/backend/services/assembly_metrics_service.py](file:///f:/NCBI%20blast/src/backend/services/assembly_metrics_service.py)：在 `build_assembly_result_payload` 中补充解析 `phage_refinement` 报告、`standardized_fasta_exists` 与 `standardized_fasta_path`；
  - [src/backend/routes/assembly.py](file:///f:/NCBI%20blast/src/backend/routes/assembly.py)：新增 `GET /api/assembly/download/{task_id}/standardized` 标准化 FASTA 导出端点。
- **新增离线单测与全链路集成测试**：[tests/test_phage_assembly_refinement.py](file:///f:/NCBI%20blast/tests/test_phage_assembly_refinement.py)（6 项测试覆盖去宿主、下采样、DTR 环化裁剪、PhageTerm `cos`/`pac`/`headful` 推断、正负链 TerL 旋转及 Manager + 路由端到端集成）。

#### 2.2 前端配置与结果界面集成
- 更新 [types.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/types.ts) 与 [useAssembly.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/composables/useAssembly.ts)，补全 `enable_host_filter`、`host_fasta`、`enable_depth_downsample`、`target_depth`、`estimated_genome_bp`、`enable_phage_postprocess` 及结果报告类型。
- 更新 [AssemblySetup.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/components/AssemblySetup.vue) 增加噬菌体预处理/后处理折叠配置区；更新 [AssemblyResults.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/components/AssemblyResults.vue) 展示包装机制/环化/TerL 旋转摘要横幅并提供标准化 FASTA 下载入口与优先流转物传递。
- 新增前端单元测试：[phageAssemblyRefinement.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/__tests__/phageAssemblyRefinement.test.ts)（2 项组件测试）。

### 3. 本阶段最终实测 CI 门禁汇总

1. **后端 Ruff 静态检查**：`ruff check src tests scripts/maintain_tem_truth_dataset.py` -> `All checks passed!`（退出码 `0`）
2. **后端 Pyright 类型检查**：`.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` -> `0 errors, 0 warnings, 0 informations`（退出码 `0`）
3. **后端全量离线回归**：`pytest -m offline -q` -> **`381 passed in 226.78s (0:03:46)`**（退出码 `0`，零失败、零跳过）
4. **Electron 语法与版本一致性**：`node --check electron-shell/*.js` 与 `node scripts/sync_version.mjs --check` -> **`[OK] 2.1.0`**（退出码 `0`）
5. **前端 ESLint + 全量 Vitest + 生产编译**：
   - `npm run lint:electron && npm run lint` -> 0 errors（退出码 `0`）；
   - `npm run test -- --run` -> **`Test Files 38 passed (38)`、`Tests 177 passed (177)`**（Duration `8.73s`）；
   - `npm run build`（`vue-tsc -b && vite build`）-> **`1176 modules transformed, built in 19.04s`**（退出码 `0`）。
