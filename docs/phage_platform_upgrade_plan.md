# NCBI Bio-Station 噬菌体研究能力补齐、架构消重与交互重做完整实施计划

> 状态：已批准执行（Phase 0、Phase 1、Phase 2 与 Phase 3 已完成）
> 编写时间：2026-11-30
> 适用范围：`src/`、`src/web-next/`、`database/`、`tests/`、`docs/`

---

## 1. 全局目标与工程红线

本项目已在噬菌体领域积累了扎实的单点算法（Unified V4.3 前噬菌体深度学习发现、融合 Virfam/TMP/PhageTailFinder/Phold 3Di 的尾部形态预测、四途径三层证据分级生活史规则引擎、INPHARED + VIRIDIC + TerL/ViPTree 八步分类建树流水线），但存在上下游模块断链、前端静态伪造数据与静默 Demo 误导、大量基础设施/骨架重复实现、核心底座（CheckV / DefenseFinder）未接入生产管线、以及若干高危安全与状态 Bug。

本计划通过 5 个可独立验证与合并的阶段（Phase 0 至 Phase 4），系统性完成“科研诚信止血 -> 已有底座接线 -> 架构消重 -> 信息架构与工作流闭环 -> 纵深科研能力跃迁”。

### 全局工程红线（全程强制执行）
1. **零 Emoji 与强制 UTF-8**：所有源码、测试、日志与文档禁止 Emoji，强制 UTF-8 编码（受 `tests/test_repo_hygiene.py` 守护）。
2. **安全与异常规范**：严禁 `create_subprocess_shell`、`is_shell=True`、裸 `extractall()`、`except: pass` 与空泛异常模板（受 `tests/test_static_safety_guards.py` 守护）；禁止硬编码个人盘符路径。
3. **先测试后执行**：每个工作包修改生产代码前，必须先编写对应的离线测试（后端标注 `@pytest.mark.offline`，前端编写 Vitest 用例），验证覆盖后再落地实现。
4. **多核与显存红线**：多核并行统一经 `src/core/resource_guard.py` 保留至少 2 核；GPU 引擎切换前强制回收显存；大批量数据处理使用分片落盘与 Checkpoint。
5. **过程步骤留档**：每阶段实施结果、测试基线与验收数字统一追加记录至 [phage_platform_upgrade_record.md](phage_platform_upgrade_record.md)。

### 阶段依赖蓝图

```mermaid
flowchart LR
  P0["Phase 0: 止血、去伪数据、修硬Bug与拆僵尸代码"] --> P1["Phase 1: 已有生信底座全线接线与数据库补齐"]
  P0 --> P2["Phase 2: 架构消重、队列与输入底座统一"]
  P1 --> P3["Phase 3: 信息架构重塑、工作流闭环与样本库升级"]
  P2 --> P3
  P1 --> P4["Phase 4: 现代噬菌体研究纵深能力跃迁"]
  P3 --> P4
```

| 阶段 | 优先级 | 核心交付目标 | 预计周期 | 验收标志 |
| :--- | :---: | :--- | :---: | :--- |
| **Phase 0** | P0 | 清除科研假数据、修复高危前后端 Bug、拆除高危僵尸孤岛 | 1 周 | 无假数据/静默 Demo、路径穿越隐患清零、CI 全绿 |
| **Phase 1** | P0+ | 接通 CheckV / DefenseFinder / 生活史 / 密码表 / INPHARED 管理 | 1.5 周 | 注释、前噬菌体与结构模块均输出 CheckV + 抗防御 + 生活史 |
| **Phase 2** | P1 | 消除 6 大代码与组件真重叠、统一队列/DB/输入底座与 SVG 内核 | 2 周 | 消减 3000+ 行重复代码、清退 11 个转发薄壳 |
| **Phase 3** | P1+ | 嵌套路由重塑导航、全局流转总线与任务中心、样本库升级、五大工作台联动 | 2.5 周 | 全链路双向一键流转、样本库支持宿主谱/EOP 与分析结果回写 |
| **Phase 4** | P2 | **W4.1 噬菌体特异组装前/后处理**（去宿主、下采样、包装策略、环化校验、TerL 旋转）；W4.2–W4.4 暂缓；T2.3/T2.4/T3.1 剥离至独立真值数据维护轨道 | 1 周 | 噬菌体组装前后处理全链路可用且离线回归全绿 |

---

## 2. Phase 0：紧急止血、科研诚信修复与僵尸代码拆除（P0）

### W0.1 清除前端假数据与防静默 Demo 兜底
- `WorkspaceGenomeArchitecture.vue`：彻底移除硬编码假基因坐标（`12000 + idx*900`、`28000 + idx*1200`、`estStart`）、写死的热力密度数组 `divergenceSignalBins`、写死的假基因（`gp_holin`/`acr_01` 等）与固定高亮框；无真实物理坐标或局部比对数据时展示诚实空态并引导至 Figure Studio。
- `WorkspaceCocktailDeRedundancy.vue`：移除硬编码的 `94%` 算法置信度，改为展示真实样本与覆盖统计指标。
- Figure Studio 6 大工具组件与 `StudioPreviewStage.vue`：无有效真实数据时禁用主渲染按钮、禁止静默回退 `use_demo: true`；保留显式「加载演示数据」次按钮，并对 `metadata.is_demo === true` 的画布叠加常驻「演示数据 (DEMO)」水印。

### W0.2 修复高危前端状态与交互硬 Bug
- `AssemblyView.vue`：补齐 `failed`/`error`/`cancelled`/`aborted` 专属诊断面板，禁止失败任务渲染 `AssemblyResults` 绿色完成态。
- `PhageOverlayMap.vue` / `usePhageOverlayMap.ts` / `PhageDiscoveryResults.vue`：解耦 `feature-inspector` 与 `region-pills-bar`（消除点选基因后底部导航永久消失的自锁 Bug），新增关闭按钮并透传 `open-structure`；滚轮缩放改为 `Ctrl/Meta + 滚轮` 触发，恢复长页面正常滚动。
- `App.vue` + `PhyloWorkbench.vue`：将 `FigureStudioView` 移出 `<KeepAlive>` 的 `exclude` 名单，清理残留 `win.treeView` 死钩子，避免切页销毁构树状态。
- `NotificationStack.vue` + `stores/app.ts`：迁移至 Popover Top-Layer 避免被原生 `<dialog>` 遮挡，移至右下角避开顶栏，错误通知改为常驻可复制/手动关闭。
- `AnalysisView.vue` + `AnnotationSetup.vue` + `AnnotationResults.vue`：消费完 `initial*` 传参后及时清空防脏数据覆写；接收 `initialFasta` 后自动触发 `inspectCurrentFasta()`；纯细菌注释页不再误显噬菌体尾型预测按钮。

### W0.3 修复后端 6 项数据正确性与接口断链 Bug
- `phage_finder/manager.py` & `exporter.py`：在 `func_mods_map` 透传 `att_site`，在 `regions.tsv`、GFF3（`repeat_region`）、GBK（`repeat_region`）与 JSON 中完整输出 `attL/attR` 精修位点。
- `pan_genomics/engine.py`：修复鸡尾酒报告读取 `synergy_pairs` 与 `clustering_tree.py` 返回 `orthogonal_pairs` 的键名错配。
- `viridic_renderer.py`：修复 `tree_triangle` 模式下传入 `newick` 导致 `cluster_info=None`、左侧进化树完全空白的 Bug，直接按真实 Newick 树绘制叶行对齐分支。
- `figure_studio/data_bridge.py` & `routes/figure_studio.py`：修复 `genome_length` vs `total_length` 键名错配（长度恒为 0）；`parse_gbk_source` 补充 `tmRNA`/`CRISPR`/`repeat_region`；`use_demo=False` 且无真实输入时显式返回 400 错误，并写入 `metadata.is_demo`。
- `prodigal_engine.py`：修复蛋白 ID 子串匹配（`_1` 误配 `_10`）改为精确 ID/后缀匹配。
- `routes/strains.py`：补齐 `GET /api/strain/sequences/search` 与 `DELETE /api/strain/sequence/{seq_id}` 端点，并修复 `/api/strains/import_paths` 字段键名错配。

### W0.4 拆除高危僵尸孤岛与零引用死代码
- 解绑并移除全前端 0 调用且含路径穿越删除隐患的旧比较基因组链路：`routes/analysis.py`、`analysis_db.py`、`analysis/manager.py`、`sequence_utils.py`、`analysis/comparison/`、`analysis/engines/`、`analysis/services/`、`analysis/parsers/`、`analysis/core/`、`AnalysisVariantTable.vue` 及 `bridge/domains/analysis.ts` 中 7 个废弃方法。
- 移除其他确认 0 引用的废弃文件：`ncbi_tree_tool.py`、`assembly_queue.py`、`sanger_processor.py`、`assembly/utils/ncbi_downloader.py`、`src/assembly/NODE` 与 `LocalBatchProcessor`。

---

## 3. Phase 1：已有生信底座全线接通与数据库管理补齐（P0+）

### W1.1 公共 CheckV 服务化接入四大模块
- 新建 `src/core/bio_services/checkv_service.py`，合并 `ref_curator.py` 与 `checkv_teacher.py` 的 WSL `checkv end_to_end` 封装，支持按序列 SHA256 缓存、多核留核与优雅降级。
- 依次接入 `annotation/pipeline.py`（写入 `checkv_json`）、`phage_finder/manager.py`（可选复核）、`phage_structure/completeness_gate.py`（落实 T1.1）、`assembly/manager.py`（PHAGE 组装附加 CheckV 摘要）。

### W1.2 接通 DefenseFinder 线上扫描与安全审计加固
- 新建 `src/core/bio_services/defense_scanner.py`，消费本地 `database/defense_finder` HMM 库，输出原核防御系统与噬菌体抗防御因子。
- 加固 `annotation/deep_audit.py`：为 CARD/VFDB 本地 BLASTp 增加覆盖度（`qcovhsp >= 60%`、`scov >= 50%`）门控，区分高置信与边界命中；移除 `functional_assigner.py` 冗余未消费的安全扫描。

### W1.3 生活史接入注释 & 替代遗传密码子全链路贯通
- 在 `annotation/pipeline.py` 阶段 6 后调用 `classify_phage_lifestyle` 并写入结果摘要与安全审计 JSON。
- 将 `genetic_code_selector.py`（Table 11/4/15 自动择优）与多核 Pyrodigal 下沉至 `src/core/bio_services/orf_predictor.py`；透传 `-c` 至 `pharokka_engine.py` 并支持 `--dnaapler`；升级 `builtin_annotator.py` 并补充降级路径可选 `tRNAscan-SE`/`aragorn`。

### W1.4 生物数据库管理补齐
- 在 `providers.py` 与 `registry.json` 新增 `InpharedDatabase`、`CheckVDatabase`、`IctvVmrDatabase`、`PtfPfamDatabase`；修复 `CddPfamDatabase` 自动执行 `makeprofiledb` 构建 `.rps` 索引；清理 `database/fetch_phagescope.py` 的不安全 shell 调用与 Emoji。

---

## 4. Phase 2：架构消重、基础设施收口与前后端底座统一（P1）

### W2.1 后端生信基础能力收口与 11 个兼容薄壳清退
- 建立 `src/core/bio_runtime/` 收口 WSL 路径转换、BLAST+/RPS-BLAST 安全执行器、统一 Phold 3D 适配器、统一 `PhrogCatalog`、统一 UPGMA 聚类、`ictv_thresholds`、以及 `AnnotationFuser` 单一功能分类源（消除前端 `viewer/utils/render.ts` 210 行复制正则）。
- 将 `src/workbench/models/annotation_manager.py` 重命名为 `src/blast/label_cache.py::BlastLabelCache` 并删除空壳方法；全仓迁移 import 至 `src.core.*` 后删除 11 个纯转发兼容薄壳文件。

### W2.2 统一后端队列、任务 DB 与泛基因组异步持久化
- 合并 `serial_queue.py` 中 `BaseAsyncTaskQueue` 与 `BasePausableSerialQueue`，统一 4 套工作台队列快照契约。
- `AssemblyDB` 迁移继承 `BaseTaskDB`（含无损列迁移）；为 `pan_genomics` 新增 SQLite 持久化与异步队列，移除易失 `_RESULTS_CACHE`；`Heaps' Law` 改为 100 次随机置换均值；为 `PhyloJobExecutor` 补并发上限排队保护。

### W2.3 前端三大底座抽离
- 抽象 `AnalysisWorkbenchShell.vue` + `useTaskQueueWorkbench.ts` 统一四态工作台（消减 ~2500 行重复）。
- 抽象 `UnifiedBioInput.vue`（整合 `UniversalUpload` + 复活 `SearchableSampleSelect` + `BatchSampleSelector`），替换 10 处散落上传器与裸 `<select>`，修复硬编码路径拼接。
- 抽象 `GenomeTrackKernel.ts`，合并 `GenomeViewerModule.vue` 与 `PhageOverlayMap.vue` 的两套 SVG 基因组渲染引擎。

---

## 5. Phase 3：信息架构重塑、跨模块闭环与样本库升级（P1+）

### W3.1 正式嵌套路由与按科研阶段重组导航
- 将全站二级子模块迁入 Vue Router（`/sequence/*`、`/genome/*`、`/comparative/*`、`/studio/*`），保留旧路径无损 `redirect`，升级 `CommandPaletteDialog` 全路由与任务直达，合并双层顶栏与窄屏侧栏自动收窄。

### W3.2 全局流转总线（`workflowBus`）与全局任务中心（`taskCenter`）
- 建立单次消费的 `ArtifactRef` 流转机制与全站统一「下一步流转 (Send To)」动作菜单，彻底打通 `Assembly -> Annotation -> PhageStructure / PanGenomics / Phylo -> FigureStudio <-> StrainView`。
- 建立 `stores/taskCenter.ts` 统一聚合全部后台引擎队列并接管 `AppHeader` 运行指示器。

### W3.3 噬菌体样本资产库实体模型升级
- 在 `strain_db.py` 幂等新增 `phage_host_assays`（裂解谱/EOP/噬斑与晕环）、`sample_analysis_links`（生信分析双向绑定）、`sample_batches`（批次传代与效价衰减）。
- 打通 `HostMatrixTool` 一键拉取库内实测宿主谱；修复 `PhageForm` 与 `SampleEntryDialog` 重复宿主字段、统一生活史/形态词表、`titer` vs `potency` 键名冲突、批量导入丢字段与 `StrainImportPanel` 待补逻辑，新增顶栏「+ 快速入库」与反向发起分析入口。

### W3.4 五大重型工作台交互精修
- `StructureResults.vue` 拆 4 Tab 并打通 4 子图交叉联动（传入 `defaultResidueRange` 至 `Protein3DViewerModal`、落地 T3.2 三档证据等级）；
- `PanGenomicsModule.vue` 自动折叠样本条、修复旧文案与 `SampleFilterPopover` 关闭交互；
- `PhyloWorkbench.vue` 改 4 步引导 Stepper 并合并前端画布与出版导出统一样式配置；
- Figure Studio 增加轨道拖拽排序、补全 `palette`、出图快照对比条；`GenomeViewerModule` 修复线性视图开关并支持折叠侧栏。

---

## 6. Phase 4：噬菌体特异组装前后处理（P2，当前仅推进 W4.1）

> 范围调整说明（2026-12-01）：
> 1. 当前仅实施 **W4.1 噬菌体特异组装前/后处理**；
> 2. **W4.2（宿主预测与治疗功能蛋白域）、W4.3（真实蛋白共享网络与多基因树）、W4.4（鸡尾酒优化器与 3D 同源映射）** 暂缓/搁置；
> 3. 原列入 W4.4 的 `phage_structure` 遗留 **T2.3 / T2.4 / T3.1** 已从 Phase 4 剥离，归入 [phage_structure_optimization_plan.md](phage_structure_optimization_plan.md) 的独立真值数据获取与维护专项轨道。

- **W4.1 噬菌体特异组装前/后处理**：
  - **前置处理**：可选宿主 FASTA 过滤（`minimap2` 优先，离线内置 k-mer 过滤兜底，PE 严格成对剔除）+ `>300x` 超高深度同步流式下采样；
  - **后置精修**：DTR/ITR 末端重复识别、PhageTerm 风格末端覆盖与 5' 起始峰度推断包装策略（`cos`/`pac`/`DTR`/`headful`/`unknown`）、读段跨接环化校验（直接跨越读段与双端跨接对统计 + DTR 裁剪）、`dnaapler`/TerL 起点标准化旋转导出（`assembly_phage_standardized.fasta` 与 `phage_assembly_report.json`），并在 [AssemblySetup.vue](../src/web-next/src/views/Assembly/components/AssemblySetup.vue) 与 [AssemblyResults.vue](../src/web-next/src/views/Assembly/components/AssemblyResults.vue) 完成配置、诊断展示与标准化 FASTA 下游流转。
- **W4.2 宿主预测与治疗功能蛋白域拆解（暂缓）**：CRISPR spacer / tRNA / TNF 融合宿主预测、RBP N/C 端拆分与解聚酶识别、内溶素 EAD/CBD 与 SAR 域分析。
- **W4.3 真实蛋白共享网络与多基因树（暂缓）**：vConTACT2 风格蛋白共享网络、多标记串联 ML 树、完整参考集 VIRIDIC 聚类团、`diversity_renderer` 对齐修复。
- **W4.4 多目标鸡尾酒优化器与 3D 同源映射（暂缓）**：干湿结合多目标鸡尾酒组合优化器与 RCSB/AlphaFold 同源结构映射。

---

## 7. CI 门禁命令清单

```powershell
# 后端门禁
ruff check src tests
pyright -p pyrightconfig.ci.json
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"; python -m pytest -m offline -q

# Electron 与前端门禁
node --check electron-shell/main.js
node --check electron-shell/preload.js
node scripts/sync_version.mjs --check
cd src/web-next
npm run lint:electron
npm run lint
npm run test -- --run
npm run build
```
