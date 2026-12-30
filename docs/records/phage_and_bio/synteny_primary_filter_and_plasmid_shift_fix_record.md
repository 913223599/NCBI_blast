# 共线性分析 1-对-1 主匹配过滤与多 Contig 环状起点对齐修复留档

## 1. 背景与根因

在对细菌基因组拼接产物（NGCS vs SPAdes 4.3.0）执行共线性比较分析时，尽管 `dnadiff` 1-to-1 比对一致度高达 100.00%、OrthoANI 达 99.99%，共线性模块仍会报告数百个“倒位 / 易位”区块并将平均序列一致度拉低至 96%–98%。使用权威参考基因组 `E. coli K-12 MG1655 (GCF_000005845.2)` 自比（`Ref vs Ref`）可稳定复现该问题（报出 461 区块、204 倒位、230 易位、一致度 98.75%）。

根因定位如下：
1. **未做 1-对-1 主匹配过滤**：`blastn -max_target_seqs 200` 保留了细菌多拷贝重复序列（rRNA 操纵子、IS 转座子、串联重复）之间的全部多对多交叉命中；`chain_hits_to_blocks` 直接将反链交叉命中归类为 `inversion`、偏离 Weighted LIS 的跨拷贝同向命中归类为 `translocation`，并将其 ~75%–95% 的次优相似度混入长度加权平均一致度。
2. **多 Contig 环状质粒切口未旋转对齐**：`reorder_and_orient_genome` 原先仅在 `len(query.contigs) == 1 and ctg.is_circular` 时调用 `_estimate_circular_shift`，且内部错误地使用全局拼接偏移 `ref_offset_map[target_contig] + h.t_start` 取模计算偏移；因此多 Contig 细菌中的环状质粒（尤其是参考端标注 `circular=true` 而查询端 SPAdes 未标注时）会因线性化切口不同出现假易位。

## 2. 修复内容

### 2.1 后端算法与契约 (`src/analysis/synteny/`)
- **[types.py](../../../src/analysis/synteny/types.py)**：
  - `SyntenyRunRequest` 新增 `primary_only: bool = True`（默认开启 1-对-1 主共线性过滤，支持设为 `False` 查看全部重复匹配）；
  - `SyntenySummary` 新增 `primary_only`、`filtered_repeat_blocks_count`、`circular_shifted_contigs_count`（均带向后兼容默认值）。
- **[chaining.py](../../../src/analysis/synteny/chaining.py)**：
  - 新增有序非重叠区间二分查询与合并原语（`_interval_overlap_bp` / `_insert_interval`）与确定性 1-对-1 区块筛选器 `filter_blocks_one_to_one`（按无重叠有效匹配得分 `eff_aligned * (avg_id / 100)^2` 降序占位，要求 Query/Target 双侧非重叠率均 `>= 50%` 且净新增长度 `>= min_block_length`，在 Weighted LIS 分类前完成去噪）；
  - 新增 `chain_hits_with_diagnostics` 同时返回过滤后的主区块 `blocks`、保留主命中 `kept_hits`、过滤计数 `filtered_repeat_count` 以及未过滤的全部有效候选区块 `all_candidate_blocks`；
  - 升级 `reorder_and_orient_genome` 与 `_estimate_contig_circular_shift` / `_estimate_circular_shift_from_local_hits`：解除单 Contig 限制，改用主导目标 Contig（权重占比 `>= 75%`、长度比 `>= 0.85`）的**局部坐标**求解环形分桶偏移，并强制校验同一偏移簇内**同时存在正位移（`qs > ts`）与负位移（`qs < ts`）双向跨切口环绕**，既能精确对齐无 `circular=true` 标签的环状质粒，又彻底杜绝仅存在前缀/后缀长度差的线性 Contig 被误旋。
- **[engine.py](../../../src/analysis/synteny/engine.py)**：
  - 透传 `req.primary_only` 并汇总 `filtered_repeat_blocks_count` 与 `circular_shifted_contigs_count`；
  - `detect_unaligned_islands` 使用 `all_candidate_blocks` 判定特异插入/缺失岛，避免多拷贝重复塌缩区在 1-对-1 模式下被误报为特异插入岛。

### 2.2 前端交互与样式收敛 (`src/web-next/src/views/Analysis/modules/synteny/`)
- **[types.ts](../../../src/web-next/src/views/Analysis/modules/synteny/types.ts)**：与后端字段 1:1 对称同步。
- **[SyntenySetup.vue](../../../src/web-next/src/views/Analysis/modules/synteny/components/SyntenySetup.vue)**：新增默认勾选的「仅保留 1-对-1 主共线性（自动过滤多拷贝重复交叉匹配）」选项，更新环状起点对齐文案覆盖质粒场景，并顺手清理死 CSS 类、将触达区域色值收敛至 `tokens.css` 语义令牌。
- **[SyntenyResults.vue](../../../src/web-next/src/views/Analysis/modules/synteny/components/SyntenyResults.vue)**：在结果页标题副栏透明展示已过滤重复交叉数、环状对齐条数或「含全部重复匹配」标识，顺手清理 `.warn-banner` 死样式并收敛语义令牌。
- **[SyntenyLinearCanvas.vue](../../../src/web-next/src/views/Analysis/modules/synteny/components/SyntenyLinearCanvas.vue)**：移除原先硬编码的 `track.features.slice(0, 700)` 截断（导致 5 Mb 细菌基因仅渲染前 ~0.8 Mb 区间），改为二分视口裁剪 + 高密度像素桶全长概览渲染（全览态 0%–100% 均匀呈现，缩放或点击基因区段后自动切换为逐个可点击基因箭头，缩放上限放宽至 80x），并顺手将触达 UI 样式收敛至 `tokens.css` 语义令牌。

## 3. 验证结果

### 3.1 真实大基因组修复前后对比（`blast+ blastn`）

| 对比组 | 修复前（区块：正/倒/易） | 修复前一致度 | 修复后（区块：正/倒/易） | 修复后一致度 | 滤除重复 | 环状对齐 |
|---|---|---:|---|---:|---:|---:|
| `E. coli K-12 Ref vs Ref` | 461 (27 / 204 / 230) | 98.75% | **1 (1 / 0 / 0)** | **100.00%** | 460 | 0 |
| `E. coli K-12 Ref vs NGCS` | 282 (128 / 67 / 87) | 99.06% | **116 (107 / 2 / 7)** | **100.00%** | 166 | 0 |
| `E. coli K-12 Ref vs SPAdes` | 312 (128 / 94 / 90) | 99.03% | **115 (106 / 2 / 7)** | **99.99%** | 197 | 0 |
| `1_asm NGCS vs SPAdes` | 488 (74 / 173 / 241) | 97.55% | **51 (46 / 3 / 2)** | **100.00%** | 436 | **1** (`NODE_21`, 40,070 bp) |
| `HP75_5 SPAdes vs NGCS` | 278 (64 / 92 / 122) | 96.89% | **35 (32 / 3 / 0)** | **99.99%** | 243 | 0 |

### 3.2 定向质量门禁
- 后端：`ruff check` 零警告；`pyright -p pyrightconfig.json src/analysis/synteny` 与 `pyright -p pyrightconfig.ci.json` 均 `0 errors`；`pytest tests/test_synteny_engine.py tests/test_synteny_routes_and_studio.py tests/test_core_layer_and_task_db.py` `18 passed`。
- 前端：`vitest run syntenyModule.test.ts bioUiLibrary.test.ts` `17 passed`；`npm run lint` 零错误；`npm run build` (`vue-tsc -b && vite build`) 成功。
