# 反向筛选代表组合、冷启动选盘与跨批空白格预测留档

## 1. 背景与数据特征研判
围绕“用库内少株表型代表反向筛选/分型噬菌体与菌株，减少全库点板并辅助侵染预测”的科研需求，在本地配型库（93 株噬菌体 × 153 株宿主、6,607 条测定；总台账 564 株细菌与 124 株噬菌体）上摸底发现了两类典型特征：
1. **分批稀疏交叠**：老批 25 株弧菌噬菌体测过 126 株宿主，新批 45 株弧菌噬菌体仅测过 65 株宿主（其中 57 株为跨批共享骨干宿主，另有 69 株老宿主在新批上未测），矩阵整体已测密度约 45.6%。
2. **未配型新菌群元数据富集**：库内 31 株尚未进配型谱噬菌体及 411 株尚未配型细菌（含气单胞菌 `QDBA` 等）已在台账保存了物种、来源地、选择性菌落形态 (`selectivePlate1`)、制剂敏感记录 (`commercialProductLysisTest`) 与原始/最佳扩增宿主编码；此外，`annotation.db` 与 `phage_structure.db` 尚存未挂接至 `sample_analysis_links` 的已完成任务。

## 2. 已落地核心模块

### 后端引擎与接口
- **反向组盘与冷启动算法**（`src/backend/services/biobank/sentinel_panel_designer.py`）：
  - `design_sentinel_panel`：支持 `phage` / `host` 双向视角与 `hybrid` / `coverage_bait` / `discriminating_typing` 三策略，结合表型簇加权 Set Cover（通用捕捞诱饵）、NA 感知条件分桶信息增益（高信息指纹探针）、互斥靶标正交确认探针及同簇平替备份（支持双株冗余与人工锁定）。
  - 针对跨批稀疏场景内置 `anchor_only` 跨批骨干约束，并将全阴无响应宿主独立列入 `unresponsive_probes` / `blind_spot_targets`；同步输出实时 LOO（Leave-One-Out）留一盲测指标与不同规模收益曲线。
  - `design_cold_start_panel`：面向无配型测定菌群，优先锚定台账已知噬菌体分离/最佳扩增宿主，再以 Gower 混合多样性距离（物种、选择性菌落特征、制剂敏感与地区来源）贪心挑选最大差异初筛盘。
- **指纹反推与跨批空白格协同预测**（`src/backend/services/biobank/infection_predictor.py`）：
  - `infer_target_from_panel_readings`：根据少孔点滴实测读数实时归并相似表型簇，并输出未测宿主的预测裂解概率、估计分值及置信度。
  - `predict_matrix_gap_candidates`：基于共测骨干相似邻居协同推算同菌群未交叉空白格（含原难治宿主潜在突破）并附加可核查证据链。
- **基因组任务自动嗅探**（`src/backend/services/biobank/genomic_bridge.py`）：
  - 严谨校验 `isSequenced` 字符串语义（不再把 `'否'` 计为已测序），新增 `scan_link_candidates` / `apply_link_candidates` 批量嗅探并挂载已完成注释/结构分析任务至 `sample_analysis_links`。
- **REST 路由**（`src/backend/routes/biobank_matching.py`）：
  - 新增 `/api/biobank/matching/sentinel-panel`、`/sentinel-cold-start`、`/sentinel-infer`、`/predict-gaps`、`/bridge-candidates`、`/bridge-links`。

### 前端工作台与实验板闭环
- `src/web-next/src/bridge/domains/biobankMatching.ts`：补齐强类型接口及 REST 调用。
- `src/web-next/src/views/Strain/modules/matching/components/SentinelPanelDesigner.vue`：采用与「表型相似推测」一致的高密度单卡片布局，顶栏提供三模式切换（挑代表宿主筛噬菌体 / 挑代表噬菌体分型宿主 / 未配型新菌群初筛）及一键导入实验设计；单行摘要与株数快捷切换紧贴代表清单；视角名词随模式动态切换；低频进阶项、全阴性难治宿主与不入库临时草稿试算均收纳于底部折叠条。
- `src/web-next/src/views/Strain/modules/matching/components/GapPredictionPanel.vue`：采用按噬菌体 / 按宿主聚合的高密度分组卡片视图，默认以紧凑胶囊呈现每个未测高概率目标（超 12 株可折叠展开）并按需展开简明依据，支持单组或批量勾选推送至实验设计；已完成基因注释/结构分析任务关联收纳于底部折叠条。
- `src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts` & `ExperimentDesignPanel.vue`：支持将推荐代表盘、冷启动样本、推算阳性宿主或勾选漏测对一键导入实验设计范围，并在创建新实验时无损保留预填范围。
- `src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue`：将「筛选属别 / 物种」与裂解/EOP 判定阈值提升至全部四个子页签共享的顶部条（切换任何页签均随时可调），并在二级导航扩展「代表筛选组合」与「侵染预测与补测」子页签。
- 双语包（`src/resources/locales/{zh_CN,en_US}/strain.json`）：对称新增 `strain.matching.subview_sentinel` 与 `strain.matching.subview_gaps`。

## 3. 验证情况
- **后端**：`pytest tests/test_biobank_sentinel_and_prediction.py tests/test_biobank_matching_analytics.py tests/test_biobank_matching_and_archive.py tests/test_repo_hygiene.py tests/test_core_layer_and_task_db.py tests/test_static_safety_guards.py -q`（55 passed）；`ruff check` 与 `C901 <= 25`、`pyright -p pyrightconfig.ci.json`（0 errors）。
- **前端**：`vitest run`（`src/views/Strain/__tests__/`, `hostSpeciesGroups.test.ts`, `phase3UiAndA11y.test.ts`, `vueSfcCompile.test.ts` 共 16 文件 135 条用例全通过）；`npm run lint` 与 `npm run build`（`vue-tsc -b && vite build`）全部通过。
- **实库烟雾测试**：在当前弧菌 68 株活性噬菌体上，8 株代表宿主盘实现 94.1% 捕获、拆出 31 个精细指纹组，LOO 留一盲测准确率 94.6%（精确率 84.8% / 召回率 86.3%）。
