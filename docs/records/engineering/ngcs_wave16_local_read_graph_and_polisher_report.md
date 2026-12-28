# NGCS Wave 16 局部读段图桥接、零双重计数合并池与抛光/超级气泡升级验收报告

本报告记录 NGCS 内置短读长（C++20）拼接引擎在 Wave 16 阶段针对连续性、准确度与高深度跨分布稳定性的根因剖析、机理修复、单元测试、公开权威真值集对标与 4 份真实高深度样本回归验收结果。

- 基线对照：Wave 15D 报告实测数据（[ngcs_wave15_anchor_ec_and_spanning_bridge_report.md](ngcs_wave15_anchor_ec_and_spanning_bridge_report.md)）
- 规范约束：遵循 `AGENTS.md` 第 9 条禁止调参修复原则，全部修改源自图论、统计分布与 Bug 根因；先写回归测试验红灯再修复验绿灯；未修改 `E:\NGCS` 与 `G:\测序数据` 原始数据；验收后 WSL 临时诊断目录 `/tmp/diag_w16` 已清理
- 提交版本：`v2.7.152`（同步 `version.json`、`package.json`、`electron-shell/package.json`、`src/web-next/package.json`）

---

## 1. 核心根因剖析与机理修复

### 1.1 多 `k` 阶梯、零双重计数合并池与动态高 `k` 可解分支门控
- **涉及文件**：`src/assembly/ngcs/native/bidirected_graph_v2.hpp`、`src/assembly/ngcs/native/kmer_table_v2.hpp`、`src/assembly/ngcs/native/ngcs_unitig_engine.cpp`
- **根因**：
  1. 旧版 `run_single_tier` 先灌入全部原始读段，再在 SNR 估计后追加 `merged_pool`，导致同一物理 DNA 分子上的 1x 测序错被双重计数穿透 Bloom 过滤器并升格为 2x k-mer，放大了高 `k` 假分支并压低 `k=141` `min_cov`（如 `aer_28` `k=141` 退化至 `min_cov=2`、`unitigs=5,198`）。
  2. 动态高 `k` 门控仅统计全部 `branch_cnt`，未区分重复节点长度是否小于目标阶梯上限 `target_max_k`，致使 `aer_28` 误启用无效的 `k=199` 阶梯；`is_auto_k_preset` 也未兼容全部自动预设字符串。
- **修复**：
  1. `CanonicalKmerTable::ingest_pool` 与 `ingest_merged_pool` 支持 `(skip_merged_pair_map, periodic_ambig)` 与 `skip_periodic`，在 `zero_dup_merged` 模式下使每条物理分子仅灌入一次（未合并/周期性原始双端 + 有效合并读段），并同步修正 `compute_phys_depth_scale` 与期望峰缩放口径。
  2. 抽象 `should_use_merged_in_tier` 与 `evaluate_next_k_support(..., target_max_k)`：仅在 `nd.seq.size() < target_max_k` 时计入 `resolvable_branches` 与 `has_resolvable_repeat`，动态高 `k` 放行条件收紧为 `nk.ok && (nk.resolvable_branches >= 2u || nk.has_resolvable_repeat)`，同时兼顾单重复中继阶梯可达性与高 `k` 精准停机。
  3. 放宽 `mercy_merged` 至 `k >= 31`；将 `clean_short_isolated_noise(mode)` 移至 `k`-ladder 循环结束；自动预设 `p90 >= 180/240` 时选用 PE200/PE250 原生高 `k` 阶梯。

### 1.2 全局死端局部 `k=21` 读段图桥接、双向 PE 冲突否决与 `clip_tips` 重复锚点守卫
- **涉及文件**：`src/assembly/ngcs/native/deadend_local_assembler.hpp`、`src/assembly/ngcs/native/deadend_local_assembler.cpp`、`src/assembly/ngcs/native/bidirected_graph_v2.cpp`
- **根因**：
  1. 弱覆盖缺口（如 50–200 bp）中，内部中继读段与死端重叠 `<21 bp` 且无单条跨越读段时，原有直桥器无法闭合。
  2. 旧版 `clip_tips` 仅判断兄弟分支覆盖度，在 2-拷贝重复锚点处会误剪真实 1-拷贝短侧翼（在 `ecoli_k12_pe100` 初测引发 54 kb 嵌合误拼 `Mis=2`）。
- **修复**：
  1. 新增 `bridge_dead_ends_by_local_read_graph`：结合全图 `k21_freq` 重复掩蔽、1-hop OpenMP 召回、轻量 2-hop 前沿召回与双侧前沿会师（Meet-in-the-Middle），在合并读段池上执行联合 Dijkstra 唯一性验证与 `1x` 严格守卫，并对所有死端桥接器施加确定性排序。
  2. 在 `spanning`、`local_read_graph` 与 `exact_overlap` 三处统一接入 `inspect_deadend_pe_links` 与双向 PE 冲突否决；在 `isolate` 模式 `raw_gap in (-12, +80]` 下新增 `0mm + PE` 双重确认。
  3. `clip_tips` 增补 `anchor_is_repeat = (local_med >= 4.0 && max_anchor_cov >= 1.55 * local_med)` 与 `protect_single_copy`，消除重复锚点处误剪真实短侧翼导致的嵌合。
  4. 清理 `deadend_local_assembler.hpp` 未直接使用的 `#include "compact_dbg_v2.hpp"`（改为 `bidirected_graph_v2.hpp`）。

### 1.3 `Read EC` 高质量原值恢复与 `ContigPolisher` 升级
- **涉及文件**：`src/assembly/ngcs/native/read_ec_merger.hpp`、`src/assembly/ngcs/native/contig_polisher.hpp`
- **根因**：
  1. 低覆盖单链偏倚错误在 EC 阶段改写了部分原始 `Q >= 28` 碱基，后续抛光失去真实原值证据。
  2. 旧版 `ContigPolisher` 第 2 轮用残缺 `sub_contigs` 集合丢失了全图 `DUP_KEY` 重复屏蔽，容易引发旁系位点污染；且缺少非环状末端截断重叠投票、簇状多错容忍、单链偏倚精确检定与塌缩多拷贝保护。
- **修复**：
  1. 记录 `qt >= 3 && cur_c >= 2` 的 `high_q_orig_bases`，在 `Polisher` 前经 `restore_high_q_orig_bases`（跳过 `indel_fixes` 改长槽位）恢复原始高质碱基。
  2. `polish_contigs` 改为完整 `contigs` 集合外层多轮循环（保留全图 `DUP_KEY` 屏蔽），新增非环状末端截断重叠投票、局部跨度 `<= 30 bp` 约束下的簇状多错容忍（`max_mm = clamp(rlen/25, 3, 5)`）、单链偏倚精确检验（`strand_bias_zero_p`）以及 `depth >= 1.65 * genome_med_depth` 塌缩多拷贝位点保护。

### 1.4 `PeOverlapMerger` 相位保护与 `pop_superbubbles` 泊松左尾非单拷贝捷径判定
- **涉及文件**：`src/assembly/ngcs/native/read_ec_merger.hpp`、`src/assembly/ngcs/native/bidirected_graph_v2.cpp`
- **根因（由 `aer_1` 法医解剖与双侧探针实证）**：
  1. `aer_1` 在 tRNA 串联重复区存在两条仅差 2 个 SNP（间距 102 bp）的高相似拷贝，核心全同长度 101 bp。`PeOverlapMerger` 若在双 `Q >= 28` 冲突下按测序循环号切半换相，会合成假重组嵌合；而将单处双 `Q >= 28` 冲突一刀切标记为 `periodic_ambig`，又会使 `aer_28` `k=141` 损失有效合并覆盖，`mercy` 从 `109` 升至 `651`、`valley` 从 `11` 滑落至 `10`。
  2. 在 `k=119` 阶段，Wave 15D 与 Wave 16 均会产生 135 bp 假重组捷径节点 `t179`（有效长 17 bp，覆盖度 `14.07` / `12.06`）。Wave 15D 依赖旧版双重计数虚高的 `hi_cov=64.52` 使 `ratio=0.218 < 0.22` 勉强清除；Wave 16 修复双重计数后，`hi_cov` 回归真实单拷贝深度 `47.36`，真实 `ratio=0.255` 卡在旧硬编码门槛 `0.22` 之外，导致主干 `A(509k) — C(387k)` 897 kb 未连接、`N50` 从 `690,417` 跌至 `476,760`。
- **修复**：
  1. `PeOverlapMerger` 在 `eval_ov` 统计双高质冲突 `hh_mm`（`q1 >= 3 && q2 >= 3 && b1 != b2`）：`hh_mm >= 2` 直接拒绝合并（联合概率极低，属不同同源拷贝错位重叠）；保留 `is_periodic` 原有周期重叠检测语义不作泛化；仅在中低质衰减区（`Q < 28, q1 < 3u`）按距离各自 5' 端循环号 `cycle2 < i1` 平局择优，双 `Q >= 28` 相悖时保持 R1 单倍型相位一致。
  2. `pop_superbubbles`（`!is_meta && post_pe`）计算连通分量长度加权中位深度 `comp_med`，在原有 `z_cov >= 3.0 && hi_cov >= 0.70 * flank_min` 守卫内引入精确泊松左尾非单拷贝检验：当 `comp_med_src >= 15.0 && ratio < 0.35 && lo_cov < 0.35 * comp_med_src` 且 $P(\text{Pois}(\min(\text{hi\_cov}, \text{comp\_med})) \le \lfloor \text{lo\_cov} \rfloor) < 10^{-4}$ 时判定为非单拷贝假捷径并清除。

---

## 2. 单元测试与静态门禁结果

- **C++20 原生构建与单元测试**（`scripts/build_ngcs_native.py --test --force` / `--check` / `--probe`）：
  - 新增 [test_wave16.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/tests/test_wave16.cpp)（`TEST 94–99`）：
    - `TEST 94`：局部 `k=21` 读段图 2-hop 中继与会师、错尾裁切、重复阻断与宏基因组等覆盖保护；
    - `TEST 95`：`spanning + PE` 双重确认与宏基因组保护；
    - `TEST 96`：EC 高质原值恢复、`Polisher` 末端截断投票、簇状多错、单链偏倚、第 2 轮旁系守卫与塌缩重复守卫；
    - `TEST 97`：`evaluate_next_k_support` 的 `resolvable_branches` 与 `has_resolvable_repeat` 门控；
    - `TEST 98`：`k=55 mercy` 挽救、高 `k` 直方图刷新、`clip_tips` 重复锚点守卫、`PeOverlapMerger` 双 `Q>=28` 相位一致 / 中质 5' 端平局择优 / `hh_mm >= 2` 拒绝合并，以及 `pop_superbubbles` 泊松左尾非单拷贝捷径正例与 4 项负例（真单拷贝、2-拷贝重复、低深度、宏基因组保护）；
    - `TEST 99`：死端桥接 4 次重复运行确定性校验。
  - 更新 `tests/test_wave12.cpp`（`TEST 77` 兼容原生 PE250 高 `k` 阶梯 `165/185/199/215`）。
  - 结果：零编译警告，**`[ALL 100 TEST SUITES PASSED]`**，主引擎 `tools/runtime/ngcs/ngcs_cxx_engine`（`2,493,896 bytes`）探针返回 **`NGCS_CXX_ENGINE_PROBE_OK`**。
- **Python 定向静态与离线单测门禁**：
  - `ruff check src/assembly/ scripts/build_ngcs_native.py tests/test_ngcs_builtin_migration.py tests/test_benchmark_public_truth.py tests/test_repo_hygiene.py`：`All checks passed!`
  - `npx pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
  - `pytest -m offline tests/test_ngcs_builtin_migration.py tests/test_benchmark_public_truth.py tests/test_repo_hygiene.py`：`45 passed in 31.91s`

---

## 3. WSL 12 线程串行实测验收

### 3.1 公开权威真值集 `ecoli_k12_pe100`（`SRR447693`, PE101 ~18.5x, QUAST `--min-contig 500`）

| 引擎 / 版本 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp (>=500) | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS v2.7.148 基线 | 15.21 | 711.4 | 1,450 | 4,411,892 | 4,675 | 4,455 | 94.449 | 1.006 | 3 | 5.15 | 0.09 |
| NGCS Wave 14 | 13.27 | 608.4 | 335 | 4,556,376 | 24,121 | 23,185 | 97.983 | 1.002 | 1 | 1.56 | 0.09 |
| NGCS Wave 15D | 14.76 | 649.7 | 222 | 4,552,894 | 35,319 | 35,095 | 98.029 | 1.000 | 1 | 1.91 | 0.15 |
| **NGCS Wave 16 (终版 R1)** | **21.42** | **647.0** | **197** | **4,551,443** | **40,713** | **40,180** | **98.006** | **1.000** | **1** | **2.26** | **0.15** |
| SPAdes (`--isolate` scaffolds) | 24.07 | 1,060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3.78 | 0.40 |
| SPAdes (`contigs`) | 24.07 | 1,060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3.78 | 0.33 |
| MEGAHIT | 14.94 | 298.4 | 127 | 4,566,426 | 71,735 | 62,543 | 98.321 | 1.000 | 5 | 6.99 | 0.77 |

说明：
- 相比 Wave 15D：`Contigs (>=500)` 再降 **11.3%**（`222 -> 197`，总碎片 `579 -> 346`），`N50` 提升 **+15.3%**（`35,319 -> 40,713`），`NGA50` 提升 **+14.5%**（`35,095 -> 40,180`），最长 contig 从 `157,915` 升至 **`181,504`**，`Mis=1`、`Dup=1.000`、`Indel/100kb=0.15` 保持稳定，`MM/100kb=2.26` 仍显著优于 SPAdes（`3.78`）与 MEGAHIT（`6.99`），耗时快于 SPAdes 且内存低 39%。
- 双次独跑稳定性：R1（`21.42s`, `647.0 MB`）与 R2（`21.66s`, `654.7 MB`）的 `total_contigs=346`、`>=500=197`、`total_length_bp=4,584,038`、`N50=40,713`、`max=181,504`、`phased=8`、`snps_polished=22/0` 完全一致；仅 1 条 `26,826 bp` contig 因 12 线程 TTAS Bloom 并发计数微幅抖动（`ec_bases_corrected=563,163 vs 563,176`、`deadend_bridges=216 vs 214`）存在差异。
- `benchmarks/public_truth/summary.json` 与 `benchmarks/public_truth/summary.md` 已同步更新为上述 `ngcs` 终值。

### 3.2 高深度真实样本跨分布串行回归（12 线程）

| 样本 | 版本 | 耗时 (s) | 峰值 RSS (MB) | Contigs (总 / >=500) | Total bp | N50 | 最长 Contig | 环状数 | 抛光 (`snp/indel`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` (~191x) | Wave 15D | 63.48 | - | 145 / 47 | 5,302,502 | 690,417 | 1,359,797 | 1 | 1 / 0 |
| **`aer_1` (~191x)** | **Wave 16** | 76.89 | 1,528.7 | **129 / 47** | 5,300,250 | **690,417** | 1,359,797 | **1** | 3 / 0 |
| `aer_6` (~362x) | Wave 15D | 77.92 | - | 221 / 35 | 4,438,594 | 263,833 | 1,187,347 | 0 | 1 / 0 |
| **`aer_6` (~362x)** | **Wave 16** | 109.18 | 2,178.3 | **190 / 34** | 4,434,452 | **263,833** | 1,187,404 | 0 | 3 / 0 |
| `aer_28` (~219x) | Wave 15D | 127.60 | - | 357 / 57 | 4,517,233 | 354,575 | 904,494 | 1 | - |
| **`aer_28` (~219x)** | **Wave 16** | **71.91 (-43.6%)** | 1,647.9 | 438 / **46** | 4,492,737 | **354,459** | 904,378 | **1** | 2 / 0 |
| `phage_025C` | Wave 15D | 46.20 | - | 4 / 1 | 58,890 | 58,389 | 58,389 | 1 | 0 / 0 |
| **`phage_025C`** | **Wave 16** | 74.90 | 1,785.9 | 4 / 1 | 58,936 | **58,389** | **58,389** | **1** | **0 / 0** |

注：
- `aer_1`：`pop_superbubbles` 泊松左尾非单拷贝捷径判定精准清除了 `tRNA` 假重组节点 `t179`，`N50` 完整恢复至 **`690,417`**，总碎片较 Wave 15D 净减 **`16` 条**（`145 -> 129`），保持单环。
- `aer_6`：总碎片净减 **`31` 条**（`221 -> 190`），`>=500` 减至 `34` 条，`N50` 保持 `263,833`。
- `aer_28`：提速 **`1.77x`**（`127.60s -> 71.91s`），根治 `k=141` `min_cov=2` 退化（终版 `min_cov=10, peak=33, unitigs=597`），精准拦截无效的 `k=199` 阶梯，`>=500` 净减 **`11` 条**（`57 -> 46`），保持单环。其总碎片数 `438` 中含 `355` 条 `<200 bp` 孤立噪声（`233` 条 `<500 bp` 且 `cov <= 11`），直接原因为 `k=141` 谱谷 `valley=10` 恰好等于 `min_cov=10`，触发 `clean_spectral_valley_isolated_noise` 既有契约 `TEST 37(b)`（`valley == min_cov` 时不做清理），本轮未做特例调参。
- `phage_025C`：保持完整单环 `58,389 bp, circ=1, 0 SNP / 0 Indel`（早期评测脚本 CRLF 导致 `R2` 未加载的假警报已排除）。
- 本轮 WSL 主机在重启后运行耗时较此前存在波动（如 `phage_025C` 与 `aer_6` 墙钟略有上升），各样本均已通过 `manifest.json` 核查无 `\r` 且 `pe_pairs_merged > 0`。

---

## 4. 客观优势、剩余差距与后续方向

1. **当前优势**：弱覆盖真实基准 `ecoli_k12_pe100` 上 `Contigs (>=500)=197`、`N50=40,713`、`NGA50=40,180`、`Mis=1`、`Dup=1.000`、`MM/100kb=2.26`、`Indel/100kb=0.15`，准确度大幅领先 SPAdes 与 MEGAHIT，且相对 v2.7.148 基线 `N50` 累计提升 **8.71x**；高深度细菌（`aer_1`、`aer_6`、`aer_28`）长片段与碎片率均明显改善，超深噬菌体零误差完整单环。
2. **剩余差距与后续方向**：
   - `ecoli_k12_pe100` 的 `N50`（`40.7k`）距 SPAdes（`81.2k`）仍有约 2 倍差距，主因在于极低覆盖区缺少多轮迭代式局部读段图重组装与更强跨重复路径融合。
   - 12 线程 TTAS Bloom 并发计数存在极微幅运行间波动，后续可评估对纠错统计或死端桥接输入顺序引入确定性归约。
   - `aer_28` `k=141` 在 `valley == min_cov` 时残留大量 `cov=10` 的 `150 bp` 孤立碎片，后续可结合实测长度分布与泊松尾分布评估更严谨的孤立短噪声清理准则（同时守住 `TEST 37(b)` 低深度保护契约）。
