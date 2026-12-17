# RBP 尾丝蛋白同源比对与宿主防御/抗防御融合预测研发留档

## 1. 目标与架构
承接配型谱代表筛选与表型预测底座，引入基因组蛋白序列与宿主免疫防御对抗维度，实现「表型协同 + RBP 尾丝蛋白 C 端受体域同源 + 宿主防御/噬菌体抗防御对抗」多证据融合预测，并支持零点板新测序噬菌体的宿主谱冷启动预判。

## 2. 核心实现

### 后端引擎与缓存表
- **增量缓存表**（`src/backend/services/biobank/schema.py`）：
  - `biobank_sample_genomic_features`：按任务指纹缓存样本提取的 RBP 尾丝蛋白序列、宿主防御系统、噬菌体抗防御因子与生活史。
  - `biobank_rbp_homology_cache`：按引擎与样本签名对缓存噬菌体两两 RBP 综合分、最高一致率及 C 端/仅 N 端标记。
- **防御对抗评分器**（`src/backend/services/biobank/defense_compatibility.py`）：
  - 归一化 DefenseFinder / dbAPIS / Acranker / PhageScope 命中至标准家族（`CRISPR-Cas`、`RM`、`CBASS`、`Thoeris`、`Gabija`、`Pycsar`、`Retron`、`TA`、`Abi`、`BREX`、`DISARM`、`Wadjet` 等）。
  - 遵循「吸附优先、防御门控」原则，输出有界修正（单套未抵消防御 `-0.07` 封顶 `-0.28`，单套抵消回补 `+0.05` 封顶 `+0.10`，温和噬菌体 `-0.08`；宿主未扫防御按中性 `0` 处理）。
- **双源 RBP 提取与手动关联**（`src/backend/services/biobank/genomic_features.py`、`genomic_bridge.py`）：
  - 优先从 `phage_structure`（`structure_report.json`）提取 `TAIL_FIBER_RBP` / `DIT` / `FIBRITIN_COLLAR` / `TAIL_NEEDLE` / `BASEPLATE_MYO` 蛋白，缺结构任务时回退至 `ANNO.tsv`/`ANNO.faa` 规则匹配（过滤 `<60aa` 与装配伴侣/RNA 连接酶等非受体蛋白）。
  - 新增 `list_linkable_tasks` 与 `bind_manual_link`，支持任务名与标准编号不一致时的手动关联，并支持对未建档独立任务按需抽取特征。
- **嵌合尾丝 C 端加权同源引擎**（`src/backend/services/biobank/rbp_homology.py`）：
  - 优先复用 `src/core/bio_runtime/blast_runner.py` 多核 `blastp`/`makeblastdb`（遵循 `get_safe_cpu_budget(reserve_cores=2)`），无 BLAST+ 或离线 CI 环境自动降级至纯 Python 4-mer + `edlib` 对齐引擎。
  - 显式区分 N 端锚定域（前 45%）与 C 端受体结合域（后 55%），仅 N 端保守时乘以 `0.45` 折扣并标记 `n_term_only`。
- **多证据融合、冷启动预测与表型相似双验证**（`infection_predictor.py`、`matching_similarity.py`、`routes/biobank_matching.py`）：
  - `predict_matrix_gap_candidates` 支持 `use_genomic_fusion` 融合表型与 RBP 邻居并叠加防御对抗评分（无基因组缓存时零开销自动退化为纯表型）。
  - 新增 `predict_host_range_for_genomic_phage` 与 `POST /api/biobank/matching/predict-new-phage`，支持未点板样本或任意已完成注释/结构任务直接预测宿主谱。
  - `compute_phenotype_similarity` 对双边已有 RBP 缓存的噬菌体相似对自动附带 `rbp_homology_pct`。

### 前端工作台闭环与全链路数据关联流转
- `src/web-next/src/bridge/domains/biobankMatching.ts`、`settingsAndStrain.ts`、`stores/workflowBus.ts`：补齐强类型接口、`/api/strain/linkable-tasks` 全模块任务检索接口与 `matching_predict` 跨模块流转目标。
- **全链路样本-生信分析关联入口**（替代原先仅藏于预测底部的手动表单）：
  - `src/web-next/src/components/bio/TaskSampleLinkBadge.vue`：植入「全基因组注释」「噬菌体结构」「前噬菌体扫描」「基因组组装」4 大结果页顶部栏，展示已绑定样本编号徽章、一键跳转样本详情、按任务名智能推荐置顶绑定及解绑；
  - `src/web-next/src/views/Analysis/modules/annotation/components/AnnotationSetup.vue`：新建注释任务时支持直接选绑库内样本，并打通 `Annotation → PhageStructure` 下游 `sampleId` 自动继承；
  - `src/web-next/src/components/strain/SampleDetailDialog.vue`（「关联生信分析」Tab）：升级为可搜索绑定已有注释/结构/前噬菌体/组装任务（按编号/原编号自动置顶推荐），支持噬菌体一键跳转「预测宿主谱」，并修复 `PhageStructureModule` / `PhageDiscoveryModule` 历史结果直达定位；
  - `src/web-next/src/components/strain/BatchLinkTasksModal.vue`：统一批量关联弹窗，可从菌株/噬菌体台账工具栏、配型谱「干湿基因组联动」头部及侵染预测极简状态条拉起；
  - 后端统一收口至 `StrainDBManager.upsert_analysis_link`（保持 TiDB Cloud Outbox 同步），绑定/解绑注释或结构任务后在路由层自动增量刷新该单株的 RBP 尾丝与防御特征缓存。
- `src/web-next/src/views/Strain/modules/matching/components/GapPredictionPanel.vue`、`NewPhageHostPredictor.vue`、`GenomicFeatureBridgeBar.vue`：移除相似度/支持数/尾丝阈值等繁杂手工调参项，默认以最大合理召回口径自动推算并按高（`>=75%`）/中（`55%~74%`）/低（`<55%`）概率分档标色展示，支持按概率档位快筛、接收 `matching_predict` 流转自动预测及极简底部状态条。
- `src/web-next/src/views/Strain/modules/matching/components/SentinelPanelDesigner.vue`：修复全阴性难治宿主因继承纵向 Flex 排成单列的问题，升级为按物种分组的多列紧凑卡片网格。
- `src/web-next/src/views/Strain/modules/matching/components/StrainPhageRangePicker.vue` + `utils/rangePicker.ts`：将实验设计中的双栏菌株/噬菌体范围选株器（属/种多级筛选 + 整属选中、编号区间回车选中、关键词检索、鼠标拖拽框选与反选）抽离为通用组件，由 `ExperimentDesignPanel.vue` 与 `CustomCoverageSimulator.vue` 共同复用；在自定义组合测算中不勾选宿主时默认测算当前范围全部宿主，勾选后自动切换为仅测算所选目标，并通过插槽提供「仅难治菌」快捷入口。
- `src/web-next/src/views/Strain/modules/matching/components/CustomCoverageSimulator.vue` + `POST /api/biobank/matching/custom-coverage`：新增独立「自定义组合测算」子页签（不与覆盖度与鸡尾酒混堆），实时核算组合覆盖率、双重保险覆盖率（≥2 株有效）、单株独家贡献/可平替性、漏网全阴与未测空白位点，并支持一键导入空白位点补测。
- `src/web-next/src/views/Strain/modules/matching/components/PhenotypeSimilarityPanel.vue`：有 RBP 缓存数据时按需展示「尾丝同源」验证列。

## 3. 实库产物验算与质量门禁
- **实库多核 BLASTP 烟雾验算**：本地 `annotation.db` 16 个已完成注释任务中 15 个成功提取尾丝/RBP 蛋白；多核 BLASTP 单株全库比对耗时 2.4~2.9 秒，同源株（`T5-E1` vs `T5-E2`/`T5-E5`/`NC_005859.1`、`JP3` vs `JP4`/`15-AT`）精准识别 `100.0%` C 端匹配，误标异源株精准拦截至 `2.4%` 并标记 `n_term_only`。
- **后端与前端门禁**：`pytest`（70 passed）、`ruff check`、`C901 <= 25`、`pyright`、`vitest`（20 files / 161 passed）、`npm run lint` 与 `npm run build` 全部 0 错误通过。
