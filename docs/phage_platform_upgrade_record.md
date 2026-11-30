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
