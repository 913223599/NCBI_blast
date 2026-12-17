# 反向筛选代表组合、冷启动选盘与跨批空白格预测留档

## 1. 背景与数据特征研判
围绕“用库内少株表型代表反向筛选/分型噬菌体与菌株，减少全库点板并辅助侵染预测”的科研需求，在本地配型库（93 株噬菌体 × 153 株宿主、6,607 条测定；总台账 564 株细菌与 124 株噬菌体）上摸底发现了两类典型特征：
1. **分批稀疏交叠**：老批 25 株弧菌噬菌体测过 126 株宿主，新批 45 株弧菌噬菌体仅测过 65 株宿主（其中 57 株为跨批共享骨干宿主，另有 69 株老宿主在新批上未测），矩阵整体已测密度约 45.6%。
2. **未配型新菌群元数据富集**：库内 31 株尚未进配型谱噬菌体及 411 株尚未配型细菌（含气单胞菌 `QDBA` 等）已在台账保存了物种、来源地、选择性菌落形态 (`selectivePlate1`)、制剂敏感记录 (`commercialProductLysisTest`) 与原始/最佳扩增宿主编码；此外，`annotation.db` 与 `phage_structure.db` 尚存未挂接至 `sample_analysis_links` 的已完成任务。

## 2. 已落地核心模块

### 后端引擎与接口
- **反向组盘与冷启动算法**（`src/backend/services/biobank/sentinel_panel_designer.py`）：
  - `design_sentinel_panel`：支持 `phage` / `host` 双向视角与 `hybrid` / `coverage_bait` / `discriminating_typing` 三策略，支持 `max_panel_size=None` 按「捕获率 + 留一盲测 F1 − 点板边际成本」自动计算最合适默认株数；结合跨批骨干约束、同簇平替与实时 LOO 曲线。
  - `design_cold_start_panel`：面向无配型测定菌群，已移除商业制剂记录干扰；采用「物种优先每物种优选 1 株代表（避免同种重复已知扩增宿主挤占名额）+ Gower 菌落/生态多样性补齐至边际饱和」，默认自动计算最合适株数。
- **表型相似度、指纹反推与跨批空白格协同预测**（`src/backend/services/biobank/matching_similarity.py`、`src/backend/services/biobank/infection_predictor.py`）：
  - `matching_similarity` 统一接入 `resolve_pair_consensus` 最新批次共识，采用量纲敏感的连续 Dice-Cosine 强度一致率（`2*a·b/(||a||^2+||b||^2)`），避免弱斑与强斑等比缩放虚高为 100%。
  - `predict_matrix_gap_candidates` 基于连续裂解谱 Dice-Cosine（保留完整 0~5 分量并强制 `min_shared_positives >= 2`）稳定建邻，目标阳性按 `min_lysis_score`/`min_eop` 严格判定以保证阈值单调性；采用「贝叶斯先验收缩 + 邻居平均相似度折减」消除满屏 99% 虚假概率，预估分按全部测试邻居加权计算，放开相似度上限至 `100%` 并去除商业制剂证据。
- **基因组任务自动嗅探**（`src/backend/services/biobank/genomic_bridge.py`）：
  - 严谨校验 `isSequenced` 字符串语义（不再把 `'否'` 计为已测序），新增 `scan_link_candidates` / `apply_link_candidates` 批量嗅探并挂载已完成注释/结构分析任务至 `sample_analysis_links`。
- **REST 路由**（`src/backend/routes/biobank_matching.py`）：
  - `/api/biobank/matching/sentinel-panel` 与 `/sentinel-cold-start` 的 `max_panel_size` 支持为空自动选株；提供 `/sentinel-infer`、`/predict-gaps`、`/bridge-candidates`、`/bridge-links`。

### 前端工作台与实验板闭环
- `src/web-next/src/bridge/domains/biobankMatching.ts`：补齐自动株数与强类型接口及 REST 调用。
- `src/web-next/src/views/Strain/modules/matching/components/SentinelPanelDesigner.vue`：高密度单卡片布局，矩阵模式与未配型新菌群初筛均默认由算法自动计算最合适株数（支持手改与一键恢复自动），新菌群初筛移除商业制剂列且选属即算；低频进阶项、全阴性难治宿主与不入库临时草稿试算均收纳于折叠区。
- `src/web-next/src/views/Strain/modules/matching/components/GapPredictionPanel.vue` & `PhenotypeSimilarityPanel.vue`：按噬菌体 / 按宿主聚合的高密度分组视图，支持 `50% ~ 100%` 相似度阈值及输入变更即时重算。
- `src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue`：顶部共享属别与 `最低裂解分 / 最低 EOP` 区分草稿与已生效阈值，经合法值归一化后随 `@change` / `应用范围` 同步刷新全部 4 个子页签。
- `src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts` & `ExperimentDesignPanel.vue`：一键导入实验设计并在新建实验时无损保留预填范围。
- 双语包（`src/resources/locales/{zh_CN,en_US}/strain.json`）：对称维护 `strain.matching.subview_sentinel` 与 `strain.matching.subview_gaps`。

## 3. 验证情况
- **后端**：`pytest tests/test_biobank_matching_similarity.py tests/test_biobank_sentinel_and_prediction.py tests/test_biobank_matching_analytics.py tests/test_biobank_matching_and_archive.py tests/test_repo_hygiene.py tests/test_core_layer_and_task_db.py tests/test_static_safety_guards.py -q`（61 passed）；`ruff check` 与 `C901 <= 25`、`pyright -p pyrightconfig.ci.json`（0 errors）。
- **前端**：`vitest run`（`src/views/Strain/__tests__/`, `hostSpeciesGroups.test.ts`, `phase3UiAndA11y.test.ts`, `vueSfcCompile.test.ts` 共 16 文件 135 条用例全通过）；`npm run lint` 与 `npm run build`（`vue-tsc -b && vite build`）全部通过。
- **实库烟雾测试**：
  - 矩阵自动选株：全库推荐 12 株（检出 95.6% / 反推准 95.1%）、弧菌推荐 10 株（检出 95.6% / 准 96.1%）、沙门氏菌推荐 8 株（检出 100.0% / 准 96.7%）。
  - 未配型新菌群自动初筛：`HJBV` 13 株（9/9 物种）、`SMBS` 4 株（2/2 物种）、`QDBA` 15 株（11/11 物种、5 地区）。
  - 侵染预测阈值单调性（`相似度 >= 80%`, `支持 >= 2`）：`最低裂解分 = 1/2/3/4` 依次产出 `144 / 138 / 114 / 57` 组，预测概率分布 `52% ~ 87%`。
