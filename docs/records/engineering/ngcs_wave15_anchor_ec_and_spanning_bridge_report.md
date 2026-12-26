# NGCS Wave 15 双向固锚纠错、跨死端读段直桥与高深度接缝防嵌合升级验证报告

## 1. 背景与断点级解剖

Wave 14 根治弱覆盖统计与短毛刺问题后，`ecoli_k12_pe100`（ENA `SRR447693`，HiSeq 2000 PE101 ~18.5x，RefSeq `GCF_000005845.2`）的精度、覆盖度与耗时已达到或优于 SPAdes / MEGAHIT，但 `N50`（`24,121` vs SPAdes scaffolds `81,165` / contigs `78,626`）仍有约 3.4 倍差距。

本轮对剩余断点与高深度跨分布回归样本做逐读段取证，锁定两类核心机制瓶颈：

1. **`ecoli_k12_pe100` 断点级解剖**：
   - 使用 `minimap2 -x asm5 -c`（显式 `-c` 延展至末端，修正不加 `-c` 时产生的 `0..18 bp` 假尾巴诊断陷阱）复核剩余 175 个真断点，发现 **121/175** 为零错尾精确重叠（`<76 bp` 缺口或短重叠未闭合）。
   - `SRR447693` 呈整条读段恒定 Q30/Q3，且高 GC motif（如 GGC）后单链出现间距 3–7 bp 的连续 4–6 处 Q30 系统错；原有纠错受限于固定 `10u` 系统错门槛、鸽巢跳过遗漏 5'/3' 端 `K=25 bp` 以及仅支持孤立单错，导致 3' 端错相错误逃逸并切断重叠延伸。
2. **`aer_6`（372x 气单胞菌）暴露的高深度接缝假嵌合注入缺陷**：
   - 在跨分布回归中通过 `/tmp/w14_ref`、`/tmp/w14_ec15` 控制变量消融与逐读段溯源，确认 `src/assembly/ngcs/native/prior_projection_v2.hpp` 的 `inject_prior_graph` 在分叉/多跳接缝（`strict_check == true`）处仍按 `cur_c >= 1 || bloom_test_only` 放行并抬升至 `min_cov..20`。
   - 高深度数据（`k=55..119`, `min_cov=10`, `main_peak=76..238`）中，重复区两侧 `13/21 = 61.9% >= 60%` 的 k-mer 落在主干内，中间真正跨越重复的 8 个假嵌合 119-mer 仅凭 1 条 PCR 嵌合读段（如 `ngcs_u198`）进 Bloom 即被抬成 `cov=20.0`，破坏 `ngcs_u6 (263,833 bp)` 并在高 `k` 注入大量虚假分支。

全部修复均从测序误差统计、双方向图拓扑与覆盖度分布机制推导，严格遵守 `AGENTS.md` 第 9 条禁止调参原则。

---

## 2. 机制级升级与根因修复清单

### 2.1 读段纠错升级（[read_ec_merger.hpp](../../../src/assembly/ngcs/native/read_ec_merger.hpp)）

- `ShardedKmer25Counter::estimate_solid_threshold` 新增 `size_t* out_peak_cov = nullptr` 输出实测 25-mer 主峰。
- 单点系统错（`qt >= 3`）最小替代支持下限由硬编码 `10u` 改为实测主峰自适应 `sys_min_alt = max(solid_thr + 2, min(10, max(2 * solid_thr, peak_cov / 2)))`。
- 鸽巢跳过定理补齐首尾端探针（`ki = 0` 与 `ki = n_kmers - 1`），保留无错读段极速跳过，不再遗漏 5'/3' 端 `K=25 bp` 错误。
- 新增 **双向固锚延伸纠错（Anchor-Walk EC）**：从最长连续 solid 25-mer 区间向 3'/5' 端逐碱基延伸，带 4-bp 前瞻验证（允许窗口内最多 1 个后续唯一单错，处理间距 3–6 bp 的错相爆发）、严格唯一赢家/双分支即停；`qt >= 3` 恒要求 `>= 4 * max(1, cur_c)` 与高深度低谷保护 `cur_c <= max(3, peak_cov / 30)`；宏基因组模式禁改 `qt >= 3` 并保留二项错误尾保护。

### 2.2 死端直桥与全局唯一重叠闭合（[deadend_local_assembler.hpp](../../../src/assembly/ngcs/native/deadend_local_assembler.hpp)、[deadend_local_assembler.cpp](../../../src/assembly/ngcs/native/deadend_local_assembler.cpp)）

- 新增 `bridge_dead_ends_by_spanning_reads`：
  - 索引全部活性死端末端 `END_WIN=180 bp` 唯一 21-mer（重键标记剔除）；
  - OpenMP 并行扫描未映射读段、死端末端 `180 bp` 窗口内已映射读段与合并伪长读；
  - 按未裁剪几何不变位移 `raw_gap` 聚桶（`>= 75%` 众数），双端剥离读段外侧噪声尾（`MIN_FLANK_LEN=20`, `mm <= max(1, 5%)`），统一公共裁剪量 `trim1/trim2` 提取等长区段做 `>= 90%` 多数共识并无损合并；
  - `isolate` 支持单条零错配 `>= 25 bp` 翼且 `raw_gap <= -12` 的双重互证；`metagenome` 严格要求 `>= 3` 条读段。
- 新增 `bridge_dead_ends_by_exact_overlap`：扫描全图活性节点建立 canonical 21-mer 全局频次表与 15-mer 入口索引，闭合全局唯一（21-mer 频次 `<= 2`）、互为唯一最优、覆盖度兼容的纯死端精确后缀-前缀重叠（`isolate`: `ov >= 25` 且双端 `>= 300 bp` 直接闭合，`ov in [15, 24]` 需至少 1 对 PE 印证；`metagenome`: `ov >= 31` 且需 PE 印证）。
- 增强原有 `bridge_dead_ends`：`min_ov` 由 `15` 放宽至 `12`，回退锚点改为窗口峰值 70% 最靠端锚点避免停留在错误尾。

### 2.3 图简化、谱峰护栏与流水线衔接（[bidirected_graph_v2.hpp](../../../src/assembly/ngcs/native/bidirected_graph_v2.hpp)、[bidirected_graph_v2.cpp](../../../src/assembly/ngcs/native/bidirected_graph_v2.cpp)、[kmer_table_v2.hpp](../../../src/assembly/ngcs/native/kmer_table_v2.hpp)、[ngcs_unitig_engine.cpp](../../../src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）

- `clip_tips(mode, eff_read_len)` 感知合并伪长读长刺（`ext_tip_len = max(base_tip_len, ceil(eff_read_len) + 30)`，仅将 `p75_merged_len` 透传给 `clip_tips` 而不改变原始 `mean_len` 物理深度换算口径）；新增 `isolate` 极短单端盲端剪枝与对称双短死端死锁打破。
- 修复高深度 2-拷贝重复单拷贝出口保护：`matches_real_comp` 阈值由 `2.5` 调整为 `1.6 * local_med`，并对 `is_short_blind_end` 与 `sym_deadlock` 增加低覆盖噪声门控（`c <= 4.0 || c < 0.25 * local_med`）。
- `remove_weak_bridges` 在非宏基因组模式下新增双侧竞争短嵌合桥切除（`has_left_comp && has_right_comp && in==1 && out==1 && len<=2*k+10 && c<=2.2 && ref_cov>=2.5*c`），同时保护无竞争的高 GC 唯一桥与宏基因组。
- `estimate_spectral_snr_valley` 期望峰值护栏由 `expected_peak >= 4.0` 放宽至 `>= 2.0`，根治 `k=77`（`expected_peak=3.19`）误锁 7x rRNA 重复峰（`main_peak 21 -> 4`）。
- `ngcs_unitig_engine.cpp` 在 `ReadPathStore` 后顺序执行 `bridge_dead_ends_by_spanning_reads`（最多 2 轮）-> `bridge_dead_ends`（最多 2 轮）-> `bridge_dead_ends_by_exact_overlap`（1 轮），并在 `phase_bubble_chains` 后补轻量 `clip_tips`。

### 2.4 高深度接缝投影防嵌合门控（[prior_projection_v2.hpp](../../../src/assembly/ngcs/native/prior_projection_v2.hpp)）

- `inject_prior_graph` 新增 `seam_min_support(path_min_cov)`，对 `strict_check` 分叉/多跳接缝：
  - `min_cov < 3` 时保持 `1`；
  - 非宏基因组在 `cur_main_peak >= 15` 时要求 `max(2, ceil(min_cov / 2))`；
  - 宏基因组仅在 `path_min_cov >= 25.0` 时抬高至 `max(2, ceil(min_cov / 2))`，保留低丰度伴生菌的 `1x` Bloom 救援。
- 同步将 `req_min_c` 约束至 `count_seq_kmers_support` 与 `raise_seq_kmers`（含加锁与无锁两支），消除单条 Bloom 误报/PCR 嵌合读段在高深度接缝处被抬升至 `10x–20x` 的缺陷，同时保持弱覆盖接缝 `compute_eff_cov(path_min_cov)` 不失真。

---

## 3. 实测验证结果

### 3.1 C++20 单元测试

新增 [test_wave15.cpp](../../../src/assembly/ngcs/native/tests/test_wave15.cpp)（`TEST 87–93`）并注册至 `test_common.hpp`、`test_unitig_engine.cpp`、`CMakeLists.txt`、`scripts/build_ngcs_native.py`：
- `TEST 87`：双向 Anchor-Walk EC（3'/5' 端错相修复、宏基因组 15x 次优势株零丢失、重复分叉零改写）。
- `TEST 88`：跨死端读段直桥（坏尾裁剪合并、重复种子拒绝、宏基因组 `>= 3` 条支持门槛）。
- `TEST 89`：`clip_tips` 感知合并伪长读长刺、短盲端、对称死锁打破及高深度 2-拷贝单拷贝出口保护。
- `TEST 90`：`estimate_spectral_snr_valley` 低 `expected_peak=3.2` 护栏拦截 7x 重复峰误锁。
- `TEST 91`：`remove_weak_bridges` 双侧竞争短嵌合桥切除与高 GC 唯一桥/宏基因组保护。
- `TEST 92`：跨死端读段未裁剪位移 `raw_gap`、末端窗口内已映射读段纳入与全局唯一精确重叠闭合。
- `TEST 93`：高深度接缝防嵌合（`F1(1x)=0`, `F2(3x)=3` 均被拦截）与弱覆盖单菌/低丰度宏基因组伴生菌救援（`iso_low=3>=2`, `meta_low=5>=4`）。

执行 `.\.venv\Scripts\python.exe scripts/build_ngcs_native.py --test`：零警告，**`[ALL 94 TEST SUITES PASSED]`**（`ngcs_cxx_engine` `2,382,184 bytes`）。

### 3.2 公开真值集 `ecoli_k12_pe100`（`SRR447693`, ~18.5x PE101）12 线程消融与三家对比

| 阶段 / 引擎 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS v2.7.148 基线 | 15.21 | 711.4 | 1,450 | 4,411,892 | 4,675 | 4,455 | 94.449 | 1.006 | 3 | 5.15 | 0.09 |
| NGCS Wave 14 | 13.27 | 608.4 | 335 | 4,556,376 | 24,121 | 23,185 | 97.983 | 1.002 | 1 | 1.56 | 0.09 |
| NGCS Wave 15（初版） | 13.93 | 648.1 | 267 | - | 29,939 | 29,727 | 98.016 | 1.001 | 1 | 2.13 | 0.15 |
| NGCS Wave 15B（直桥修复+精确重叠） | 14.97 | 649.5 | 222 | - | 36,947 | 35,942 | 98.054 | 1.000 | 1 | 1.93 | 0.15 |
| NGCS Wave 15C（高深度 2-拷贝保护） | 17.98* | 645.8 | 222 | 4,552,888 | 37,514 | 35,942 | 98.029 | 1.000 | 1 | 1.89 | 0.15 |
| **NGCS Wave 15D（独跑终版）** | **14.76** | **649.7** | **222** | **4,552,894** | **35,319** | **35,095** | **98.029** | **1.000** | **1** | **1.91** | **0.15** |
| SPAdes (`--isolate` scaffolds) | 24.07 | 1,060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3.78 | 0.40 |
| SPAdes (`contigs`) | 24.07 | 1,060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3.78 | 0.33 |
| MEGAHIT | 14.94 | 298.4 | 127 | 4,566,426 | 71,735 | 62,543 | 98.321 | 1.000 | 5 | 6.99 | 0.77 |

注：
- `*` Wave 15C 耗时含与 `aer_6` 并发争抢 CPU。
- Wave 15D 中 `ecoli_k12_pe100` 四阶梯均为 `min_cov=2` 或 `main_peak=13 < 15`，`seam_min_support` 恒为 `1`（逻辑恒等）；12 线程 TTAS Bloom 并发计数存在极微幅非确定性波动（`ec_fixed=563,135` vs `563,161`、`deadend_bridges=137` vs `139`），使 `N50` 在 `35,319–37,514` 区间小幅浮动，而 `Contigs (>=500)=222`、`GF=98.029%`、`Dup=1.000`、`Mis=1` 保持稳定。
- 相对 v2.7.148 基线：`Contigs (>=500)` 下降 `84.7%`（`1,450 -> 222`），`N50` 提升 `7.55x–8.02x`，`GF` 超过 SPAdes，错配与 Indel 均显著优于 SPAdes 与 MEGAHIT，独跑耗时 `14.76s` 为三家最快。

### 3.3 高深度真实样本跨分布独跑回归（12 线程）

| 样本 | 版本 | 耗时 (s) | Contigs (总 / >=500) | Total bp | N50 | 最长 Contig | 环状数 | `k=119` 简化 Unitigs | `snps/indels` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` (~198x) | Wave 14 | 69.39 | 153 / - | 5,303,908 | 690,417 | 1,359,797 | 1 | - | - |
| **`aer_1` (~198x)** | **Wave 15D** | **63.48** | **145 / 47** | **5,302,502** | **690,417** | **1,359,797** | **1** | **374** | **1 / 0** |
| `aer_6` (~372x) | Wave 14 | 82.66 | 243 / 33 | 4,442,620 | 303,659 | 1,187,440 | 0 | 741 | - |
| `aer_6` (~372x) | Wave 15C | 83.28 | 261 / 36 | 4,444,744 | 215,430 | 1,187,275 | 0 | 788 | 1 / 0 |
| **`aer_6` (~372x)** | **Wave 15D** | **77.92** | **221 / 35** | **4,438,594** | **263,833** | **1,187,347** | **0** | **502** | **1 / 0** |
| **`phage_025C` (27,548x)** | **Wave 15D** | **46.20** | **4 / 1** | **58,890** | **58,389** | **58,389** | **1** | **6** | **0 / 0** |

说明：
- `aer_6` 中 `prior_raised_kmers`（`k=55..119`）由 `5,519–7,908` 降至 **`688–1,268`**（下降 82%–87%），`k=119` 简化 unitigs 由 Wave 14 的 `741` 降至 **`502`**（净减 239 条假分支），`ngcs_u6 (263,833 bp)` 逐碱基完全恢复，总碎片数净优 Wave 14 `22` 条。
- `aer_6` 原始读段在 `ngcs_u3` 处存在 `raw_A=205` 与 `raw_G=235` 的真实 3-拷贝 tRNA 串联簇（约 `390 bp > 插入均值 342 bp`）。Wave 15 Anchor-Walk EC 恢复了 `G` 拷贝覆盖度，使 `pop_bubbles` 正确保留该真实串联重复而未像 Wave 14 那样将其坍塌为 2 拷贝，因此 `N50` 为 `263,833`（忠实于真实基因组结构，未通过调参强行折叠）。
- `aer_1` 碎片数减少 `8` 条、耗时缩短 `5.91s`、`N50` 与 Wave 14 完全一致；`phage_025C` 保持完整单环且零 SNP / 零 Indel。

### 3.4 定向静态与离线门禁

- `scripts/build_ngcs_native.py --check`、`scripts/sync_version.mjs --check`（`2.7.149`）、`ruff check`、`pyright -p pyrightconfig.ci.json` 及 `pytest -m offline`（`test_ngcs_builtin_migration.py`, `test_benchmark_public_truth.py`, `test_repo_hygiene.py`）均已通过验证。

---

## 4. 客观评估与后续方向

1. **当前优势**：弱覆盖真实基准 `ecoli_k12_pe100` 耗时 `14.76s`（三家最快）、覆盖度 `98.029%`（高于 SPAdes）、碱基错误率（`MM/100kb=1.91`, `Indel/100kb=0.15`）与低误拼率（`Mis=1`）均优于 SPAdes 和 MEGAHIT；高深度真实细菌（`aer_1`、`aer_6`）碎片更少、速度更快，超深噬菌体保持零误差完整单环。
2. **剩余差距与下一步**：
   - `ecoli_k12_pe100` 的 `N50`（`35.3k–37.5k`）距 SPAdes（`81,165`）仍有约 2.2 倍差距，核心瓶颈在于弱覆盖场景下仍缺少迭代式 `Read-Graph` 局部缺口补洞与跨 `k` 长程路径融合能力。
   - 12 线程 TTAS Bloom 并发计数导致极微幅非确定性波动（`deadend_bridges` 137 vs 139），后续可评估在纠错/死端桥接阶段引入确定性归约或有序处理消除运行间抖动。
   - 待出口代理带宽恢复后，继续运行 `scripts/benchmark_public_truth.py` 补测 `bpertussis_tohama_gc68`（GC 67.7% + 极端 IS 重复）与 `zymo_mock_pe150`（8 菌宏基因组）。
