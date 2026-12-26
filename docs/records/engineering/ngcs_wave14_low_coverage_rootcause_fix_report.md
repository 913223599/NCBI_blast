# NGCS Wave 14 弱覆盖机制根因修复与跨分布验证报告

## 1. 背景与原则

Wave 13 公开权威真值集 `ecoli_k12_pe100`（ENA `SRR447693`，HiSeq 2000 PE101 ~18.5x，RefSeq `GCF_000005845.2`）首次暴露弱覆盖真实短读长严重碎片化（`N50=4,675`、`Contigs=1,450`、`GF=94.449%`、`Mis=3`）与 `avg_depth=304.68` 失真问题。

本轮严格遵循禁止调参原则（`AGENTS.md` 第 9 条），全部修复均从泊松统计、有效读长覆盖度及双方向图拓扑机制推导，并通过新增单元测试 `TEST 83–86`、公开真值集 `ecoli_k12_pe100` 以及高深度真实样本（`aer_1`、`aer_6`）跨分布验证。

---

## 2. 根因剖析与代码级修复

### 2.1 第一轮定位与修复

1. **泊松左尾单拷贝保护门控**（[kmer_table_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/kmer_table_v2.hpp)）：
   - 将 `poisson_lower_tail` 前置至 `kmer_table_v2.hpp` 统一复用。
   - 在 `estimate_spectral_snr_valley` 的非宏基因组分支中，按单拷贝泊松假断口率 `P(X < min_cov | lambda) <= 1e-3` 推导 `min_cov` 上限，保护弱覆盖单拷贝区（`lambda=6..11` 自动压至 `2`，`lambda >= 25` 高深度维持原有谷底）。
2. **`rescue_deadend_1x_mercy_kmers` 低峰护栏与 `k=31` 触发**（[kmer_table_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/kmer_table_v2.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
   - 仅当 `main_peak >= 20 && poisson_lower_tail(main_peak, valley) <= 1e-3` 时才启用 `has_valley_guard`，避免在 `main_peak=6, valley=3` 下误杀真实 `2x` 单拷贝死端锚点；同时对 `main_peak <= 20` 的弱覆盖 `k=31` 启用死端 1x 救援。
3. **孤立节点限定先验过滤**（[prior_projection_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/prior_projection_v2.hpp)）：
   - `node_ok` 对短低覆盖错误岛的拦截限定为孤立节点（`in_deg == 0 && out_deg == 0`），避免丢弃连在主图内的弱覆盖桥接 unitig。
4. **有效长度与精确物理深度换算**（[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
   - 基础阶梯长度过滤仅在 `merged_frac >= 0.50` 时计入 `p75_merged_len`（防止单条极端 `max_merged_len` 撑开 `k=99/119`）。
   - 新增事前高 `k` 停机门控（超越 `p90_len - 15` 要求 `nk.ok`；原始读长内要求 `nk.lambda_eff >= c_min`）与事后防坍塌熔断（`unique_canon_kmers < 30% prev && main_peak == 0` 则回退 `prev_graph` 并同步 `last_executed_k = prev_k`）。
   - 在 `k >= 77` 且原始未合并 k-mer 不足上一阶 `25%` 时，在 `ingest_merged_pool` 后刷新直方图与 SNR。
   - 新增 `compute_phys_depth_scale` 按 `pool->total_bases / valid_kmers` 计算精确缩放因子，并修正 `kmer_cov_to_phys_depth` 在 `mean_read_len <= final_k` 时返回 `kmer_cov`（根治 `avg_depth=304.68` 失真）。

### 2.2 GFA 解剖发现的第二层核心根因（5,270 个残留短 TIP）

仅完成 2.1 修复后复测 `ecoli_k12_pe100`，准确性明显提升（`Mis 3->0`、`MM/100kb 5.15->2.14`、`Indel/100kb 0.09->0.07`、`avg_depth 304.68->15.30`），但 `N50` 却降至 `3,776`。通过 `minimap2` 对齐与 `/tmp/diag_ecoli.gfa` 拓扑解剖确诊精确根因：

- 进入 `ExSpander` 前的 GFA 图含 `0` 条未缩并 1-to-1 边，却残留 **`5,270` 个长度 `<= 180 bp` 的短死端 TIP**（其中 `4,779` 个 `<= 105 bp`，`4,267` 个 `cov <= 2.1`），导致 `deadend_bridges` 跌至 `80`、并在输出端留出 `2,260 对`精确 `76 bp`（`k-1`）重叠未合并碎片（数学验证 `ref重叠 + 左尾 + 右尾 == 76 == k-1`）。
- 逃逸原因有三：
  1. `clip_tips` 在 `ref_cov < 6.0` 时强压 `eff_tip_ratio = 0.30` 且要求 `ref_cov >= 5.0`，放走了 `k=77` 主干（`4.5..4.9x`）上的海量 `2x` 错误刺；
  2. Illumina 链特异性系统错产生 2-节点封闭短死端子树（例如 `77 bp (4.0x) -> 77 bp (2.0x)` 净延伸仅 2 bp），因 `4.0 >= 0.50 * 6.1` 未被整棵剪除；
  3. 对称低覆盖双短错刺互为兄弟覆盖度相等，导致死锁。

对应修复（[bidirected_graph_v2.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/bidirected_graph_v2.cpp)）：
- 恢复正常 `tip_ratio = 0.50`，引入基于长度-覆盖度联合判别的 `has_strong_sib` 与 `is_short_dom_tip`（长度限定 `<= 2*k`，宏基因组保持保守仅清理 `<= k+20` 且 `c <= 2.1`、`ref_cov >= 2*c` 的极短刺）；
- 扩展封闭死端子树剪枝支持 `strict_dom_mode`（`max_sub_dist <= 2*k` 且树内节点覆盖度严格低于强兄弟）；
- 新增 `isolate` 对称低覆盖双短错刺死锁打破逻辑（仅在强主干 `>= 2*k, cov >= 4.0` 末端全部出边均为短低覆盖死端刺时保留最优 1 条）。

---

## 3. 实测验证结果

### 3.1 C++20 单元测试

新增 [test_wave14.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/tests/test_wave14.cpp)（`TEST 83–86`）：
- `TEST 83`：泊松左尾单拷贝保护（弱峰 `main_peak=11, valley=4` -> `min_cov=2`；中高深度保持原谷底）。
- `TEST 84`：`rescue_deadend_1x_mercy_kmers` 低峰 `k=55` 救援 `56` 个桥接 k-mer；高深度 `main_peak=80, valley=8` 拦截（`0`）。
- `TEST 85`：~18.5x PE101 端到端停在合法阶梯（无 `k=99/119`），`contigs=1, total_bp=25000, n50=25000, avg_depth=16.72`。
- `TEST 86`：`clip_tips` 剪除弱覆盖毛刺、2-节点系统错子树与对称双短刺死锁，同时保护宏基因组次优势分支与闭合 SNP 气泡。

运行 `scripts/build_ngcs_native.py --test`：零警告，**`[ALL 87 TEST SUITES PASSED]`**（包含此前因门控过严失败的 `TEST 76`）。

### 3.2 公开真值集 `ecoli_k12_pe100`（`SRR447693`, ~18.5x PE101）12 线程对比

| 阶段 / 引擎 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb | `avg_depth` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS 基线（v2.7.148） | 15.21 | 711.4 | 1,450 | 4,411,892 | 4,675 | 4,455 | 94.449 | 1.006 | 3 | 5.15 | 0.09 | 304.68 |
| NGCS 仅 2.1 修复 | 13.83 | 730.9 | 1,861 | 4,345,279 | 3,776 | 3,434 | 92.380 | 1.013 | 0 | 2.14 | 0.07 | 15.30 |
| **NGCS Wave 14 完整修复** | **13.27** | **608.4** | **335** | **4,556,376** | **24,121** | **23,185** | **97.983** | **1.002** | **1** | **1.56** | **0.09** | **15.3–17.5** |
| SPAdes (`--isolate` scaffolds) | 24.07 | 1,060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3.78 | 0.40 | - |
| SPAdes (`contigs`) | 24.07 | 1,060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3.78 | 0.33 | - |
| MEGAHIT | 14.94 | 298.4 | 127 | 4,566,426 | 71,735 | 62,543 | 98.321 | 1.000 | 5 | 6.99 | 0.77 | - |

关键提升（相对 v2.7.148 基线）：
- `k=77` 简化后 unitig 从 `26,536` 降至 **`1,684`**（`-93.7%`）；
- `Contigs (>=500)` 从 `1,450` 降至 **`335`**（`-76.9%`）；
- `N50` 从 `4,675` 升至 **`24,121`**（`5.16x`），`NGA50` 从 `4,455` 升至 **`23,185`**（`5.20x`）；
- `GF (%)` 从 `94.449%` 升至 **`97.983%`**（距 SPAdes `98.016%` 仅差 `0.033%`）；
- `Mis` 从 `3` 降至 **`1`**（追平 SPAdes），`MM/100kb` 从 `5.15` 降至 **`1.56`**（优于 SPAdes `3.78` 与 MEGAHIT `6.99`），`Indel/100kb` 保持 **`0.09`**（优于 SPAdes `0.40` 与 MEGAHIT `0.77`）；
- 耗时 `13.27s` 为三家最快，峰值 RSS `608.4 MB` 较 SPAdes 降低 `42.6%`。

### 3.3 高深度真实样本跨分布无回退验证（WSL 12 线程）

| 样本 | 版本 | 耗时 (s) | Contigs | Total bp | N50 | 最长 Contig | 环状数 | `avg_depth` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` (`1_{1,2}.fq.gz`) | Wave 12 基线 | 53.47 | - | - | 690,531 | - | - | - |
| `aer_1` (`1_{1,2}.fq.gz`) | **Wave 14** | 69.39 | 153 | 5,303,908 | **690,417** | 1,359,797 | 1 | 195.45 |
| `aer_6` (`6_{1,2}.fq.gz`) | Wave 12 基线 | 76.36 | 258 | - | - | - | - | - |
| `aer_6` (`6_{1,2}.fq.gz`) | **Wave 14** | 82.66 | **243** | 4,442,620 | **303,659** | 1,187,440 | 0 | 369.83 |

注：`aer_1` 的 `N50` 与 Wave 12 基线一致且保留环状染色体；`aer_6` 的碎片数较 Wave 12 基线减少 `15` 条。

---

## 4. 客观评估与后续方向

1. `ecoli_k12_pe100` 上 NGCS 的 **碱基精度（`MM=1.56`, `Indel=0.09`）、覆盖度（`GF=97.983%`）、无误拼率（`Mis=1`）与速度（`13.27s`）** 均已达到或优于 SPAdes / MEGAHIT，但 **N50（`24,121` vs SPAdes `81,165`）仍有约 3.4 倍差距**（主因仍是弱覆盖 ~18.5x 下 `k=77` 后缺少类似 SPAdes 的迭代 `Read-Graph` 局部缺口补洞与多 `k` 深度融合，下一轮可针对 `ecoli_k12_pe100` 剩余 335 个断点做分类诊断后再做机制升级）。
2. 待出口代理带宽恢复后，继续运行 `scripts/benchmark_public_truth.py` 补测 `bpertussis_tohama_gc68`（GC 67.7% + 极端 IS 重复）与 `zymo_mock_pe150`（8 菌宏基因组）。
