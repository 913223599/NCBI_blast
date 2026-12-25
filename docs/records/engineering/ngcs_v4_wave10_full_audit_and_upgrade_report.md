# NGCS v4 Wave 10 全模态拼接算法深度审查、根因修复与实测报告

本报告记录 NGCS v4 全模态拼接引擎（随 `v2.7.146` 归档提交）在 Wave 10 阶段的第一性原理审查发现、严格 TDD 回归测试、机制级修复内容及 WSL 12 线程跨模态实测对标结果。

- 基线对照：Wave 8B+8C+9 报告实测数据（[ngcs_v4_wave8bc_and_wave9_full_report.md](ngcs_v4_wave8bc_and_wave9_full_report.md)）
- 约束遵守：禁止调参修复（`AGENTS.md` 第 9 条）；先写测试验红灯再改实现验绿灯；未修改 `E:\NGCS` 与 `G:\测序数据` 原始数据；验收后临时评测目录与脚本已全部清理
- 提交版本：`v2.7.146`（同步 `package.json`、`electron-shell/package.json`、`src/web-next/package.json`）

---

## 1. 核心根因缺陷与修复机制

### 1.1 C++20 原生短读长引擎

1. **无损双视图读段路径存储（`read_path_index.hpp`）**
   - 缺陷：合并后的伪长读原位覆盖了原始 `(R1, R2)` 映射槽位，使 `DeadEndLocalAssembler` 与单端/双端锚点在局部回退时丢失原始独立配对几何信息。
   - 修复：`ReadPathStore` 的 `mappings` / `path_pool` 始终保留全部原始 `(R1, R2)` 映射，新增辅助视图 `merged_mappings` / `merged_path_pool`（含 `has_merged_pair`、`is_merged_periodic_pair`、`has_clean_merged_pair`），并同步覆盖 `incremental_rebuild` 与 `revert_suspicious_merged_slots`。

2. **相邻节点 `d_sum` 重叠量纲错配（`path_expander_phasing.hpp`）**
   - 缺陷：`pe_links` 中相邻两节点 `n1 -> n2` 的 `d_sum = d1 + d2` 尚未扣除边重叠 `ol = k - 1`（物理跨度为 `d_sum - ol`），而 `Step 1` 入桶上限与 `pe_bw` 分箱跨度误用 `max_frag_cap = p99 + 3.5*sigma` 与 `p99 + 4.0*sigma`，导致短插入片段文库在 `k >= 119` 时合法相邻配对被截断或挤入末尾饱和桶。
   - 修复：按几何恒等式 `d_sum <= F + ol` 将 `pe_bw` 分子修正为 `p99 + 4.0*sigma + ol`，新增 `max_dsum_cap = max_frag_cap + ol`，统一修正 Step 1 三处 `d_sum` 过滤上限（`mp_len == 2`、Case 1 `merged_q.size() == 2` 与 Case 2）。

3. **IIA 成对相对独占判别、共享目标距离 LLR 与长主干保护（`path_expander_phasing.hpp`）**
   - 缺陷：多叉口全局屏蔽 `node_branch_cnt >= 2` 导致第三条无关侧枝盲化主次分支对决；共享目标在非对称汇合（直连 vs 绕道）下缺少距离条件似然比；`Stage B` 让短跨重复支路排在长主干之前会腰斩已展开的连续主干；`W(P)` 对重复前缘节点误扣 `ol`；`verify_reverse_symmetry` 窗口上限小于前向 `64`。
   - 修复：`decide_next` 改为满足 IIA 的成对相对独占（`reach[i] \ reach[j]`）叠加共享目标距离条件 LLR（并在 `ni + si == 0` 分支拆分共享目标未扭曲似然与对手独占率）；`Stage B` 多节点路径严格按 `path_bp` 降序优先；`W(P)` 仅在紧邻下游参与积分时扣除 `ol`；`verify_reverse_symmetry` 窗口对齐 `64u`。

4. **死端局部组装短插入半锚定配对（`path_expander_phasing.hpp`）**
   - 缺陷：当 `ins < 2*L_read + gap` 时，跨缺口读对必有一端落在未成图缺口上而无法在 `ReadPathStore` 映射，造成死端桥接漏检。
   - 修复：`DeadEndLocalAssembler` 对死端入口前 `250 bp` 建唯一 `25-mer` 索引，将未映射 mate 反向互补后执行几何偏移一致配对（`>= 2` 个无冲突一致种子），恢复短插入文库缺口证据。

5. **多拷贝内部平行气泡弦分类与短重叠接缝双向对称复核（`path_expander_phasing.hpp`）**
   - 实测捕获：`sr_s5_large_realref` 首轮评测在 `NC_007795.1: 2570735..2573556`（7 拷贝 `384 bp` 准全同串联重复簇）出现 `1` 处 `1920 bp` 缩并重排（`# misassemblies = 1`）。
   - 根因：`recompute_copy_and_multi` 强制要求 `(id >= 2 || od >= 2)`，使夹在两个分叉枢纽之间且实测 `>= 1.75x` 的内部双拷贝弦节点（`id == 1 && od == 1`）漏标为伪单拷贝种子/焊点；同时短种子背靠背焊接与 `Stage A` 短重叠接缝在 `decide_next` 返回未决时不拒绝合并，且未在跨接缝窗口复核双向对称性。
   - 修复：在非 `meta` 模式为 `id == 1 && od == 1 && seq.size() < long_sc_len && int_copy >= 2 && cov >= 1.75 * comp_base_cov` 且前驱 `out_deg >= 2`、后继 `in_deg >= 2` 的节点增补 `internal_multi_chord` 多拷贝标记；将 `rev_nodes` 前置并在短种子（`< max_back_win`）背靠背合并与 `Stage A` 短重叠（`ov_span < max_back_win`）处统一截取两侧各最多 `2.0 * max_back_win`（64 节点）窗口复用 `verify_reverse_symmetry` 正反向复核，未通过则拆开保留或拒绝合并。

6. **跨层挽救与环状 contig 抛光（`compact_dbg_v2.hpp`、`ngcs_unitig_engine.cpp`、`contig_polisher.hpp`）**
   - `supplement_uncovered_prior` 新增 `allow_partial_slice`（`meta` 模式禁用局部切片防混拼毛刺，`isolate` 模式局部切片下界升至 `>= 220 bp` 确保进入抛光）。
   - `ContigPolisher` 支持环状 contig `min(L/2, 300)` 尾缓冲与模 `L` 投票折叠，并在某条 contig 应用短 Indel 修改后自动对该 contig 执行一遍纯 2-bit SNP 复扫，单次调用修复接缝紧邻 Indel+SNP。

### 1.2 C++20 与 Python `PolypolishLite`（`polypolish_engine.hpp`、`polypolish_lite.py`）
- 新增 `--circular-pad-file` 尾垫片模 `L` 折叠与镜像对去重，Python 侧第 1 轮为环状 scaffold 追加 `min(L//2, 2000)` 尾垫片；0 编辑时直接收敛，不再为环接缝强制空跑第 2 轮。
- 8 MB `fread` 零拷贝行解析、`NM==0` 单段 `M/=` O(1) 覆盖快路径、`Q < 15` 碱基过滤、`10 bp` FR 微交错容差、跨 contig 端点外向合法读对补救、`3.0 <= cov < min_depth` 且 `>= 90%` 双链全票低覆盖位点修复、分化旁系同源 `NM` 差值似然衰减（保持全同重复 `1/n` 等权的同时解除高同源度非全同体锁死）、置信度优先消冲突，`max_insert` 上限扩至 `[800, 25000]`。
- 移除 `_prepare_fastq_exec_path` 冗余单核预拷贝并跨轮复用 `resolved_max_ins`；清理历史 Pyright `seg_start` 告警。

### 1.3 Hybrid 混合组装、ONT 图与后处理
- **`pipeline_hybrid.py` / `cli.py`**：
  - 修复 `_locate_anchor_cut_right` 与 `_stitch_cons_into_pair` 右锚裁切反置（旧逻辑裁掉精确短读 `right_seq` 头部并保留含错 ONT 右侧翼；新逻辑裁除 `cons` 右侧翼并保留精确 `right_seq`）。
  - 修复 `_racon_consensus_gap` 初值 `consensus = template` 在 Racon 失败时泄漏未打磨单条裸 ONT 读段的缺陷（改为 `None`）。
  - 修复 `_fill_subgap_with_reads` 在 `< 60 bp` 短间隙受锚点侧翼架空投票问题（先在单读段剥离双侧锚点后投票），修复 `_expand_edge_chain` 未扣除 `k` 重叠与 `_collect_wanted_gap_ids` 预取遗漏。
  - `_score_candidates_variant_llr` 在多读段场景要求至少 `2` 条独立信息读段命中差异位点。
  - `select_hybrid_strategy(..., unitigs_fa=...)` 扫描 `>= 20 kb` 大型复制子深度分布（排除小质粒），检测到多丰度大复制子共组装或最低大复制子预期 ONT 覆盖 `< 25x` 时自动路由 `sr_first`，均质单菌 + 小质粒保持 `ont_first`。
  - `_rescue_unmapped_sr_plasmids` 离线 k-mer 降级路径参考侧统一 `step=1`，消除奇偶相位盲区。
- **`hierarchical_polisher.py`**：`_calibrate_homopolymers_with_reads` 对 `is_circular=True` 启用旋转半圈 + 悬垂缓冲 + 单体还原，消除环接缝盲区。
- **`bidirected.py`**：`_should_pop_bubble_arm` 在 `isolate` 模式增加剥离公共锚点后的序列同源性校验；`_spell_unitig_sequence` 修复纯环闭合末边发生 `shift > 0` 时漏裁 `chunks[0]` 头部的微重复。
- **`post_processor.py`**：`purge_contained_subsets` 仅对 `is_circular=True` 展开 `T + T`；`disjoint_hairpins` 增加对称轴双臂连续镜像折叠覆盖率校验防反向互补 rRNA 腰斩染色体；`trim_circular_dtr_adaptive` `HW` 分支启用 `locations` 同步裁除头部悬垂。

---

## 2. 单元测试与静态门禁

- **C++20 原生单元测试**（`.\.venv\Scripts\python.exe scripts/build_ngcs_native.py --test --force`）：
  - 新增 `TEST 65`（无损双视图死端桥接与 2-node PE）、`TEST 66`（Stage B 主干保护与非对称共享目标 LLR）、`TEST 67`（`ContigPolisher` 环接缝 SNP + 1 bp 缺失）、`TEST 68`（`polypolish_engine` 环垫片、跨 contig 端点、4x 全票低覆盖与分化旁系同源）、`TEST 69`（5 拷贝 `1230 bp` 串联重复簇内部双拷贝弦分类与接缝对称保护，TDD 先红灯复现 `Assertion '!collapsed_join' failed`，修复后 `active=7 collapsed_join=0`）。
  - 最终结果：零编译警告，**`[ALL 70 TEST SUITES PASSED]`**。
- **Python 回归单测与静态检查**：
  - 新增 7 项回归测试（[tests/test_hybrid_assembly.py](file:///f:/NCBI%20blast/tests/test_hybrid_assembly.py) 与 [tests/test_ngcs_ont_haplotype_and_polish.py](file:///f:/NCBI%20blast/tests/test_ngcs_ont_haplotype_and_polish.py)），先验证红灯后全绿。
  - `ruff check`、`pyrightconfig.ci.json` 与修改文件范围 `pyrightconfig.json`、`pytest -m offline`（覆盖组装、混合、ONT、噬菌体后处理、仓库卫生、安全守卫与核心分层共 9 个测试文件）全部通过（`ruff check` 全部通过，`pyrightconfig.ci.json` 与本次修改文件 `pyrightconfig.json` 均 `0 errors / 0 warnings`，9 套离线 `pytest` 共 `107 passed`）。

---

## 3. WSL 12 线程跨模态实测对标

### 3.1 短读长真实 4 样本（对比 Wave 8BC9 基线）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (`scaf`) | 总长 (bp) | N50 (`scaf`) | Max (`scaf`) | Circ | N (`scaf`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` | Wave 8BC9 | 61.79 | 1,600.8 | 48 (43) | — | 476,594 (509,106) | 1,359,797 | 1 | 20 |
| `aer_1` | **Wave 10** | 67.48 | 1,704.1 | **45 (42)** | 5,282,966 | **690,303 (986,074)** | 1,359,797 (**1,818,246**) | 1 | **10** |
| `aer_6` | Wave 8BC9 | 85.51 | 2,149.6 | 39 (29) | — | 263,833 (303,659) | 1,187,347 | 1 | 40 |
| `aer_6` | **Wave 10** | **79.91** | **1,976.9** | **33 (27)** | 4,407,359 | **303,659 (336,040)** | 1,187,347 (1,187,347) | 1 | **30** |
| `phage_025C` | Wave 8BC9 | 45.79 | 1,732.5 | 1 (1) | 58,389 | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_025C` | **Wave 10** | 54.84 | 1,732.5 | 1 (1) | 58,389 | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_HP4` | Wave 8BC9 | 93.74 | 2,613.4 | 25 (16) | — | 264,403 (907,108) | 567,573 | 0 | 0 |
| `phage_HP4` | **Wave 10** | **84.09** | 2,619.0 | **23** (17) | 2,737,144 | 264,403 (528,411) | 567,573 (1,209,420) | 0 | 0 |

- `aer_1` 无 N contig N50 提升 **+44.8%**（`476,594 -> 690,303 bp`），scaffold N50 提升 **+93.7%**（`509,106 -> 986,074 bp`），`aer_1` N 碱基减半（`20 -> 10`）；`aer_6` contig N50 恢复至 `303,659 bp`、scaffold N50 升至 `336,040 bp`、耗时下降 `6.5%`。

### 3.2 短读长合成 4 样本（QUAST `--min-contig 500`）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (`scaf`) | GF% (`scaf`) | Dup | N50 (`scaf`) | NGA50 (`scaf`) | Mis (`scaf`) | MM/100k (`scaf`) | Indel/100k (`scaf`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `s2_high_gc` | Wave 8BC9 | 4.84 | 429.1 | 6 (4) | 99.629 | 1.000 | 326,236 (546,209) | 326,236 (546,209) | 0 (0) | 0.00 | 0.00 (0.19) |
| `s2_high_gc` | **Wave 10** | **3.99** | 437.6 | 6 (4) | 99.629 (99.642) | 1.000 | 326,236 (546,209) | 326,236 (546,209) | **0 (0)** | **0.00 (0.00)** | **0.00 (0.19)** |
| `s3_host_phage` | Wave 8BC9 | 9.96 | 633.0 | 45 (38) | 99.531 | 1.001 | 1,455,585 (1,456,093) | 1,455,585 (1,456,093) | 0 (0) | 0.24 | 0.00 (0.00) |
| `s3_host_phage` | **Wave 10** | **8.04** | 635.1 | 45 (38) | 99.531 (99.531) | 1.001 | 1,455,585 (1,456,093) | 1,455,585 (1,456,093) | **0 (0)** | 0.24 (0.24) | 0.00 (0.00) |
| `s4_strain_meta` | Wave 8BC9 | 4.62 | 235.2 | 638 (479) | 90.653 | 1.015 | 3,260 (4,706) | 2,765 (4,021) | 0 (0) | 2.83 | 0.00 (1.39) |
| `s4_strain_meta` | **Wave 10** | **3.83** | 236.0 | **623 (467)** | **90.707 (90.710)** | **1.014** | **3,318** (4,706) | **2,795** (4,021) | **0 (0)** | 3.04 (3.00) | 0.00 (**1.17**) |
| `s5_large_realref` | Wave 8BC9 | 18.04 | 574.6 | 28 (19) | 99.089 | 1.000 | 199,702 (697,093) | 199,702 (697,093) | 0 (0) | 0.04 | 0.00 (0.07) |
| `s5_large_realref` | **Wave 10 首测** | 14.82 | 561.6 | 27 (18) | 99.171\* | 1.000 | 199,702 (882,328) | 199,702 (695,693) | **1 (1)** | 0.54 | 0.00 (0.07) |
| `s5_large_realref` | **Wave 10 终测** | **12.70** | 577.4 | 28 (19) | 99.087 (99.087) | **1.000** | 184,626 (697,093) | 184,626 (697,093) | **0 (0)** | **0.04 (0.04)** | **0.00 (0.07)** |

\*注：`s5_large_realref` 首测 `99.171%` 为 `minimap2` 逐分子覆盖率口径，终测修复多拷贝内部弦分类与短重叠接缝对称复核后，`# misassemblies` 严格归零且 `mm/100k = 0.04`、`indel/100k = 0.00 / 0.07`。`s4_strain_meta` 短读长逐分子覆盖率（`minimap2 -x asm5`, `id >= 99%`）：`strain_a1=97.919% (100.0000%)`、`strain_a2=88.361% (99.9935%)`、`companion_b=80.978% (99.9971%)`，较 Wave 8BC9（`97.64% / 85.99% / 78.21%`）全部提升。

### 3.3 Hybrid、ONT 与 `PolypolishLite` 实测（对比 Wave 8BC9 基线）

| 用例 / 管线 | 版本 | 自动策略 | 墙钟 (s) | RSS (MB) | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `s3_host_phage` Hybrid | Wave 8BC9 | `ont_first` (49.0x) | 156.44 | 1,880.1 | 6 / 1,757,517 | 100.000 | 1.031 | 1,499,984 / 1,499,984 | 0 | 20.26 / 10.70 / 0.00 |
| `s3_host_phage` Hybrid | **Wave 10** | **`sr_first`** (49.0x) | **19.96** | **640.8** | 11 / 1,701,142 | 99.729 | **1.000** | **1,500,000 / 1,500,000** | **0** | **3.00 / 0.00 / 0.00** |
| `s4_strain_meta` Hybrid | Wave 8BC9 | `sr_first` (23.9x) | 18.37 | 230.6 | 184 / 1,443,042 | 94.547 | 1.016 | 68,977 / 61,737 | 0 | 75.66 / 23.39 / 166.52 |
| `s4_strain_meta` Hybrid | **Wave 10** | `sr_first` (24.1x) | **17.83** | **227.7** | **160** / 1,452,520 | **95.271** | **1.015** | **72,045** / 61,737 | **0** | **67.28 / 4.89 / 149.88** |
| `s2_high_gc` Hybrid | Wave 8BC9 | `ont_first` (40.2x) | 57.20 | 870.1 | 2 / 1,050,000 | 100.000 | 1.000 | 1,000,000 / 1,000,000 | 0 | 0.00 / 0.00 / 0.00 |
| `s2_high_gc` Hybrid | **Wave 10** | `ont_first` (40.2x) | **56.93** | 871.1 | 2 / 1,050,000 | 100.000 | 1.000 | 1,000,000 / 1,000,000 | **0** | **0.00 / 0.00 / 0.00** |
| `s2_high_gc` ONT | Wave 8BC9 | — | 51.79 | 859.0 | 2 / 1,049,999 | 100.000 | 1.000 | 999,999 / 999,999 | 0 | 0.00 / 0.10 / 0.00 |
| `s2_high_gc` ONT | **Wave 10** | — | **46.80** | 865.8 | 2 / 1,049,999 | 100.000 | 1.000 | 999,999 / 999,999 | **0** | **0.00 / 0.10 / 0.00** |

- `s3_host_phage` Hybrid 逐分子覆盖与一致度（`minimap2 -x asm5`, `id >= 98.5%`）：`host=100.0% (99.9991%)`、`phage_a=100.0% (100.0%)`、`phage_b=100.0% (100.0%)`、`phage_c_prophage=95.376% (99.9615%)`（Wave 8BC9 中 `phage_c_prophage` 仅 `21.14%`）；3 条主分子（宿主 + Phage-A + Phage-B）全部闭合且墙钟提速 **7.8x**、内存降低 **65.9%**。
- `s4_strain_meta` Hybrid 逐分子覆盖与一致度（`id >= 98.5%`）：`strain_a1=96.980% (99.9686%)`、`strain_a2=88.385% (99.8458%)`、`companion_b=98.813% (99.9669%)`（Wave 8BC9 中 `companion_b` 一致度为 `97.26%`），整体 Indel 率由 `23.39 -> 4.89`（**-79.1%**）。
- **`PolypolishLite` 真实 `aer_1`（3.48M 读对，12 线程）**：`engine=polypolish_cxx`、`fallback_used=False`、第 1 轮借助 `--circular-pad-file` 单遍覆盖闭环接缝并 0 编辑直接收敛（`rounds_run=1`），总墙钟由 Wave 8BC9 的 `101.06s` 降至 **`50.25s`**（内部耗时 `49.73s`，提速 **-50.3%**，峰值 RSS `649.8 MB`）。

---

## 4. 客观物理边界与后续演进方向

1. **`s4_strain_meta` 极近缘亚株残余错配（SR `mm=3.04` / Hybrid `mm=67.28`）**：`strain_a1`（`40x`）与 `strain_a2`（`15x`）序列相似度 `98.8%`，短读长 `150 bp` 与 `~1.5%` 替换错误率的 ONT 读段在局部低覆盖段仍存在少量跨亚株单倍型残留误差，且 `companion_b` 仅 `6x` 覆盖度，受泊松缺口制约存在 `2,177 bp` N 填补。
2. **`s3_host_phage` Hybrid 中 `phage_c_prophage` 剩余 `4.62%` 未覆盖区**：该前噬菌体有 `65%` 区间与宿主 `99%` 同源且覆盖仅 `25x`，高同源接缝处部分低深差异片段在 `sr_first` 保守防嵌合策略下保持断链未强缝。
3. **`PolypolishLite` 单轮耗时约 `50s`（3.48M 读对）**：瓶颈已完全转移至 `minimap2 -a -x sr --secondary=yes -N 50` 全量多映射计算，C++20 流式解析无明显阻塞；后续若需继续压缩，可评估仅对争议覆盖区或接缝窗口做二次比对。
4. **`s5_large_realref` 剩余片段断点**：`NC_007795.1` 含多处超过插入片段 `p99` 的长重复及 `7` 拷贝 `384 bp` 准全同串联重复簇（`2.69 kb`），短读长物理上不可唯一辨识，当前保持 `0 misassemblies` 保守断链。
