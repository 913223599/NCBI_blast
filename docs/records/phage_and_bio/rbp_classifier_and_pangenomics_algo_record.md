# RBP 统一判别器精修、泛基因组比较算法审计修复与跨模块联动留档（v2.7.110）

## 1. 问题排查与算法审计结论

结合真实样本（`BC12_contig_3`、`BC13_contig_5`、`BC11_contig_4`）实测与全模块源码审查，定位并解决 4 类问题：

1. **注释摘要竞态归零**：[pipeline.py](../../../src/analysis/annotation/pipeline.py) 原先先广播 `progress=100` 再调用 `mark_completed()`，与 [manager.py](../../../src/analysis/annotation/manager.py) `list_history()` 轮询兜底发生竞态，导致空摘要覆写 DB 并在前端出现 `0 bp`、`0 个 CDS`、`40 / 0 (4000%)`。
2. **RBP 识别假阳性与漏检**：单靠 PhaRBP 专库无覆盖度/无负类门控的局部 BLASTP 会误标 `endolysin`（内溶素）、`tail length tape measure protein`（标尺蛋白）与 `tail completion / Neck1`（颈部连接蛋白），同时漏检不在 PhaRBP 代表集内的 `baseplate spike`、`pectate lyase`。
3. **泛基因组比较算法失真与伪正交误报**：
   - [fast_matcher.py](../../../src/analysis/pan_genomics/fast_matcher.py)：等长移位序列触发 `zip` 剪枝被错杀为 `0.0`；全局对齐得分除以 `max_len` 受 gap 罚分污染低估含连续插入缺失的同源蛋白相似度；3-mer 剪枝阈值 `ident_thresh * 0.35` 高于理论期望 $p^3$（50% 一致性时仅 `0.125`）。
   - [clusterer.py](../../../src/analysis/pan_genomics/clusterer.py)：候选对 3-mer 过滤阈值 `ident_thresh * 0.3` 同样过严。
   - [engine.py](../../../src/analysis/pan_genomics/engine.py) & [clustering_tree.py](../../../src/analysis/pan_genomics/clustering_tree.py)：`_analyze_tail_operons()` 未消费注释 `is_rbp`，且当任一样本未检出 RBP 时直接返回 `0.0%`，被下游误判为「正交靶点 / 推荐鸡尾酒」；多 RBP 比对采用单向 `max` 易掩盖主尾丝分化。
4. **配型谱 RBP 提取未与注释 `is_rbp` 联动**：[genomic_features.py](../../../src/backend/services/biobank/genomic_features.py) 原先仅从 `ANNO.tsv` 扫英文关键词，无法吸收被 PhaRBP 识别的泛称 `tail protein`。

## 2. 核心工程改造

- **单一事实源 RBP 判别模块**：新增 [src/core/bio_services/rbp_classifier.py](../../../src/core/bio_services/rbp_classifier.py)，实现非 RBP 负类黑名单硬排除（含强 RBP 复合酶放行）、PhaRBP 覆盖度与对齐长度门控（`identity >= 35%`、`qcov/scov >= 40%` 或 `align_len >= 150 aa`、`len >= 100 aa`）以及双源分层置信（`confirmed` / `candidate` / `none`）。
- **注释流水线与摘要自愈**：
  - [functional_assigner.py](../../../src/analysis/annotation/functional_assigner.py) 升级 BLASTP 为 10 列（补充 `qlen slen qcovhsp`）；[homology_engine.py](../../../src/analysis/annotation/engines/homology_engine.py) 与 [pipeline.py](../../../src/analysis/annotation/pipeline.py) 阶段 5 统一执行 `classify_rbp_candidate` 复核。
  - [pipeline.py](../../../src/analysis/annotation/pipeline.py) 改为先原子落库 `mark_completed()` 再广播 `progress=100`；[manager.py](../../../src/analysis/annotation/manager.py) 禁止轮询抢写活跃任务并在 `get_task_result()` 中自动从磁盘 `summary.json` 自愈残缺摘要；[AnnotationResults.vue](../../../src/web-next/src/views/Analysis/modules/annotation/components/AnnotationResults.vue) 增加覆盖度分母保护。
- **泛基因组比较算法升级与跨模块联动**：
  - [fast_matcher.py](../../../src/analysis/pan_genomics/fast_matcher.py) 移除等长移位错杀，改用真实对齐块匹配数计算一致性并修正 3-mer 下界为 `max(0.02, p^3 * 0.5)`（同步至 [clusterer.py](../../../src/analysis/pan_genomics/clusterer.py)）。
  - [engine.py](../../../src/analysis/pan_genomics/engine.py) 透传并消费注释 `is_rbp` / `rbp_info`，受体矩阵改为**对称双向最佳匹配均值**，无受体数据返回 `None` 而非 `0.0%`；[clustering_tree.py](../../../src/analysis/pan_genomics/clustering_tree.py) 单独归类 `unassessed_pairs`；前端 [PanGenomicsModule.vue](../../../src/web-next/src/views/Analysis/modules/pan_genomics/PanGenomicsModule.vue) 与 [WorkspaceBiologicalInterpretation.vue](../../../src/web-next/src/views/Analysis/modules/pan_genomics/components/WorkspaceBiologicalInterpretation.vue) 将 `null` 展示为「待确认（未检出可比对 RBP）」。
  - [genomic_features.py](../../../src/backend/services/biobank/genomic_features.py) 优先吸收 `features.json` 精修 `is_rbp` 蛋白喂给配型谱侵染预测。

## 3. 验证结果

- 真实样本验证：`BC12_contig_3` 成功剔除 3 个假阳性（`endolysin` / `tape measure` / `Neck1`），精准保留 `baseplate spike`（213 aa，confirmed）与 `tail protein`（1509 aa，PhaRBP candidate）；与 `BC11_contig_4`（2 个 `pectate lyase`）经对称双向匹配得出真实受体相似度 `75.0%`；本机历史受损记录 `BC12` 与 `BC09` 已全部自愈恢复。
- 自动化门禁：新增 [tests/test_rbp_classifier_and_pangenomics_algo.py](../../../tests/test_rbp_classifier_and_pangenomics_algo.py) 与竞态/自愈回归测试，前后端静态检查、单元测试与生产构建全部通过。
