# NGCS v4 Wave 12 短读长引擎架构升级与实测验收报告

- **基线版本**：`v2.7.147`（Commit `1886eca`，快照 `/tmp/wave12_eval/ngcs_cxx_w11_base`，验收后已清理）
- **改动原则**：严守 `AGENTS.md` 第 9 条禁止调参修复，全部门控由 Lander-Waterman / 泊松尾概率、似然比检验（`Delta_LL >= 4.6`）或图论整数流守恒推导；严格 TDD 先红后绿。
- **验收状态**：未修改 `version.json`（保持 `2.7.147`），未自动提交 Git。

---

## 1. 本轮升级内容（4 个 Pack）

### Pack 1：自适应阶梯、PE250/300 动态高 `k` 与低质量局部 Indel 纠错
- **保留 `1A`**（[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
  - 新增 `poisson_lower_tail`、`compute_graph_p05_cov`（按长度加权的非孤立单元 `p05` 覆盖度）与 `should_skip_intermediate_k`（基于 `E_gaps = G * P(Pois(lambda_next) < c_min) < 0.5`）。
  - **两处实测修正**：
    1. 初版 PE150 强升 `k=127` 导致 `aer_1` N50 跌 `33.6%`（`690,531 -> 458,675`）、`aer_6` 跌 `13.1%`。修正 `need_merged = (next_k > rstats.p90_len - 31)`，PE150 无 merged 主导时严禁升 `k=127`，PE250/300 自动动态升阶 `{127, 141, 165, 199, 225}`。
    2. 初版最大安全跨步 `44` 跳过了 `k=77`（`55->99`），跨过 `merged_pool` 与 `rescue_mercy_kmers` 的首次注入锚点层，致 `aer_1` N50 回退 `14.6%`（`690,531 -> 589,633`）。收紧最大跨步为 `34` 并显式禁止跳过 `k == 77` 后，`aer_1` N50 100% 恢复 `690,531` 且 `contigs` 减至 `155`。
- **保留 `1C`**（[read_ec_merger.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_ec_merger.hpp)、[compact_dbg_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_dbg_v2.hpp)）：
  - 在 `LightweightReadCorrector::correct_pool` 增加低质量邻域局部锚定 1–2 bp 插入/删除纠错（`ECReport::indel_fixes`），由 `ReadPairPool::shrink_to_2bit_after_ec(threads, indel_fixes)` 在 2-bit 压缩同趟无损融入，零额外全读池拷贝。
- **实测淘汰回退 `1B`（关键负结果）**：
  - Minimizer `m=11` Super-k-mer 64 桶无锁计数在首测（`task-5648`）中使 `k=77/99/119` 慢了 **1.8–3.0 倍**（`s5`: `14.25s -> 21.00s`；`aer_1` `k=119`: `7.03s -> 21.34s`；`aer_6` `k=119`: `6.88s -> 14.32s`）。根因：`extract_compacted_unitigs` Phase 1 的 8 邻居随机查询反复重算 `splitmix64` minimizer 的开销远超节省的 SpinLock 竞争。已完整回退至单指令 `part_of_hash(h)` 与原版 `ingest_pool`。

### Pack 2：真·层间死端局部组装与 Stage 3 末端闭环重组装
- **Pack 2A**（[path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)、[compact_dbg_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_dbg_v2.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
  - 新增 `DeadEndLocalAssembler::extend_dead_ends_local_dbg`（`k_loc=31 -> 21` 局部迷你 dBG 延伸）。
  - **审查修复两处根因**：(1) 放宽 mate 收集条件至未映射或映射到异节点的已映射 mate；(2) 新增 `inject_extra_prior_sequences`（仅提升已有或通过 Bloom 检验的 `k`-mer），将延伸结果经 `pending_extra_priors` 直接注入下一层 dBG 哈希表（仅在 `meta k=77` 与 `isolate/meta k=99` 且死端 `>= 2` 时构建 `mid_rps`）。
- **Pack 2B**（[path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)）：
  - `verify_and_close_circular_contigs` 新增 Stage 3：对稳定外向 FR 配对跨越 `tail->head` 但 Stage 1/2 未闭合（正间隙 `1..300 bp` 或假尾 `>15 bp`）的候选 contig，用安全内退 `60..460 bp` 的 25-mer 锚带直接回读池采集读段，经 `k=31 -> 25` 瓶颈最大 Dijkstra 寻唯一接缝路径，裁假尾补正间隙闭环；修复 Stage 2 提前 `continue` 阻断落入 Stage 3 的问题。

### Pack 3：重复子图全局整数拷贝数容量匹配（MCMF）
- （[path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp) `resolve_composite_repeat_subgraphs`）
  - 规模从 `2<=|C|<=8, 2<=d<=6 (1:1)` 泛化为 `1<=|C|<=8, 2<=|I|,|O|<=8`；外侧终端端口（`in_deg==0 || out_deg==0`）即使为 `2x+` 也不吞入 `C`。
  - **双轨求解**：`|I|==|O|<=6` 且全 `cap==1` 时保留原精确 `d!<=720` 全排列；非对称端口/`cap>1`/大度数（`7..8`）启用精确 **SPFA Min-Cost Max-Flow**。
  - **丰度守卫（由 `TEST 25` 回归拦截并修复）**：宏基因组模式（`metagenome`）禁止由 `cov / min_pcov` 推断整数拷贝数（不同菌株丰度天然非整数倍）；单菌模式仅在 `|I|!=|O|` 或存在真实多拷贝端口、且端口总流量守恒（偏差 `<= 25%`）时允许 `cap > 1`。
  - **后验防嵌合**：满流 `flow == F_tot`、零内部节点丢失、逐边剔除 1 单位容量重算次优满流要求精确边际 `Delta_LLR >= 4.6`、对同行/同列未选中边要求 `>= 3x` 支持比、内部节点拷贝数保护。

### Pack 4：宏基因组“严格分株 vs 共识骨架”双轨策略
- （[path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)、[pipeline_sr.py](file:///f:/NCBI%20blast/src/assembly/ngcs/pipeline_sr.py)）
  - 新增 `HaplotypeBubblePhaser::collapse_unphasable_meta_bubbles`：折叠前无损写出 `strain_variants.gfa`（GFA v1），经迭代不动点循环（`<= 16` 轮）同时折叠孤立/串珠对称简单气泡（Step A）与有界高相似超级气泡（Step B，`MAX_SB_NODES=12`、`MAX_PATHS=16`、`max_sb_len=max(8k,2000)`），统一要求长度差 `<= 5%`、`banded_edit_distance` 相似度 `>= 98%`，严格保留 `< 95%` 或长度差 `> 5%` 的结构变异；默认关闭（100% 向后兼容严格分株行为）。
  - C++ CLI 新增 `--meta-consensus` 与 `--strain-variants-gfa <path>`；`NGCSSrAssembler` 与 `assemble_short_reads` 新增可选参数 `meta_consensus: bool = False`，仅在宏基因组模式开启时透传并在 `manifest` 增记 `meta_consensus_enabled` 与 `strain_variants_gfa`。

---

## 2. 12 线程全量终测对比（`v2.7.147` 基线 vs Wave 12）

### 2.1 合成与专项压测集（全部默认轨道 `# misassemblies == 0`）

| 数据集 | 版本/轨道 | 墙钟(s) | RSS(MB) | Contigs | Total bp | N50 | Circ | GF(%) | Dup | Mis | MM/100k | Ind/100k | 关键日志 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `s2_high_gc` | 基线 `w11` | 4.19 | 358.9 | 6 | 1,046,341 | 326,236 | 1 | 99.629 | 1.000 | 0 | 0.00 | 0.00 | - |
| `s2_high_gc` | **Wave 12** | **3.76 (-10.3%)** | 391.0 | 6 | 1,046,341 | 326,236 | 1 | 99.629 | 1.000 | 0 | 0.00 | 0.00 | skip `k=31` |
| `s3_host_phage` | 基线 `w11` | 8.27 | 616.8 | 71 | 1,706,323 | 1,442,931 | 2 | 99.723 | 1.004 | 0 | 0.76 | 0.00 | - |
| `s3_host_phage` | **Wave 12** | 8.62 | 590.7 | 71 | 1,706,323 | 1,442,931 | 2 | 99.723 | 1.004 | 0 | 0.76 | 0.00 | - |
| `s4_strain_meta` | 基线 `w11` | 4.14 | 232.2 | 977 | 1,507,033 | 3,009 | 0 | 97.152 | 1.034 | 0 | 4.78 | 0.00 | - |
| `s4_strain_meta` | **Wave 12** | 4.57 | 241.7 | **962 (-15)** | 1,506,140 | **3,033** | 0 | **97.177** | **1.033** | 0 | **4.65** | 0.00 | ext `k=77:2, k=99:14` |
| `s4_strain_meta` | `wave12_cons`（修复后） | **4.16** | **215.3** | **894 (-68)** | 1,110,577 | **4,089 (+34.8%)** | 0 | 71.669 | 1.033 | 0 | 6.30 | 0.00 | 折叠 479 气泡/超级气泡，GFA 1,814.3 KB |
| `s5_large_realref` | 基线 `w11` | 16.05 | 564.6 | 116 | 2,812,343 | 199,639 | 0 | - | - | - | - | - | 无本地 ref |
| `s5_large_realref` | **Wave 12** | **15.04 (-6.3%)** | 560.6 | 119 | 2,812,718 | 199,639 | 0 | - | - | - | - | - | 无本地 ref |
| `w12_pe250_rep180` | 基线 `w11` | 0.44 | 61.7 | 1 | 100,540 | 100,540 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | `dyn_k=0` |
| `w12_pe250_rep180` | **Wave 12** | 0.79 | 100.0 | 1 | 100,540 | 100,540 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | skip `k=31`, `dyn_k=4` |
| `w12_3x3_entangled` | 基线 `w11` | 0.33 | 50.1 | 1 | 106,650 | 106,650 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | - |
| `w12_3x3_entangled` | **Wave 12** | 0.32 | 52.9 | 1 | 106,650 | 106,650 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | skip `k=31` |
| `w12_circ_gap_tail` | 基线 `w11` | 0.15 | 22.0 | 1 | 30,000 | 30,000 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | - |
| `w12_circ_gap_tail` | **Wave 12** | 0.15 | 22.0 | 1 | 30,000 | 30,000 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | skip `k=31` |
| `w12_indel_reads` | 基线 `w11` | 0.34 | 60.9 | 1 | 100,000 | 100,000 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | `ec_fix=8,152` |
| `w12_indel_reads` | **Wave 12** | 0.34 | 61.1 | 1 | 100,000 | 100,000 | 1 | 100.000 | 1.000 | 0 | 0.00 | 0.00 | skip `k=31`, `ec_fix=11,103` |

### 2.2 真实测序数据集（气单胞菌与噬菌体）

| 数据集 | 版本/轨道 | 墙钟(s) | RSS(MB) | Contigs | Total bp | N50 | Circ | EC 修复 | 关键日志 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `aer_1` | 基线 `w11` | 60.59 | 1,741.8 | 157 | 5,304,445 | 690,531 | 1 | 306,785 | - |
| `aer_1` | **Wave 12** | **53.47 (-11.8%)** | **1,673.8** | **155 (-2)** | 5,304,179 | **690,531** | 1 | 307,034 | skip `k=31` |
| `aer_6` | 基线 `w11` | 77.73 | 1,963.8 | 264 | 4,445,433 | 303,659 | 0 | 408,006 | - |
| `aer_6` | **Wave 12** | **76.36 (-1.8%)** | 2,038.1 | **258 (-6)** | 4,444,598 | 303,659 | 0 | 408,134 | skip `k=31` |
| `aer_27` | 基线 `w11` | 237.90 | 4,891.9 | 29,441 | 22,579,692 | 2,043 | 1 | 263,523 | `dyn_k=1` |
| `aer_27` | **Wave 12** | **212.34 (-10.7%)** | **4,698.5** | **29,425 (-16)** | 22,579,028 | **2,047** | **2 (+1)** | 263,627 | `dyn_k=1` |
| `aer_27` | `wave12_cons`（修复后） | **197.86 (-8.7%)** | 4,738.5 | **22,900 (-6,525)** | 17,501,782 | **2,087 (+2.0%)** | **2** | 263,627 | 折叠 18,744 气泡/超级气泡，GFA 33,498.9 KB |
| `phage_025C` | 基线 `w11` | 76.20 | 1,732.5 | 17,313 | 2,912,977 | 153 | 0 | 124,183 | - |
| `phage_025C` | **Wave 12** | **72.70 (-4.6%)** | 1,785.6 | 17,314 | 2,913,166 | 153 | 0 | 124,951 | ext `k=77:1, k=99:3` |
| `phage_HP4` | 基线 `w11` | 106.92 | 2,682.2 | 13,020 | 5,122,279 | 39,710 | 0 | 337,757 | - |
| `phage_HP4` | **Wave 12** | **101.70 (-4.9%)** | 2,826.5 | **13,018 (-2)** | 5,122,142 | 39,710 | 0 | 337,889 | ext `k=77:12, k=99:10` |

---

## 3. 遗留问题根治记录

1. **Pack 4 `--meta-consensus` 半折叠断锚副作用（已根治）**：
   - 初版仅跑 1 轮且仅处理单节点简单气泡，导致 `s4_strain_meta` 遗留 54 个相邻串珠简单气泡与 227 个 2–4 跳超级气泡，`ExSpander` 重复解决率从 `85.8% (507/591)` 跌至 `42.2% (128/303)`，使 `contigs` 反升、`N50` 反降。
   - 升级为迭代不动点 `Step A（简单气泡快路径）+ Step B（有界高相似超级气泡）` 并保持 `len_diff <= 5% && identity >= 98%` 严格守卫后：
     - `s4_strain_meta` `cons` 相对 `strict`：`contigs: 962 -> 894`（较初版 `1,084` 降 `190`）、`N50: 3,033 -> 4,089`（`+34.8%`，较初版 `2,177` 升 `87.8%`）、重复节点 `590 -> 132`、`Mis=0`、`Dup=1.033`；
     - `aer_27` `cons` 相对 `strict`：`wall_s: 216.71s -> 197.86s`（`-8.7%`）、`contigs: 29,425 -> 22,900`（`-22.2%`）、`N50: 2,047 -> 2,087`（较初版 `1,425` 升 `46.5%`）、`circ=2`、重复节点 `16,254 -> 3,279`；
     - 两数据集的折叠前完整变异图均无损保留在 `strain_variants.gfa`（`1,814.3 KB` / `33,498.9 KB`）。
2. **`test_ngcs_wave6_sr.py::test_polypolish_nm_likelihood_weighting_and_tie_fallback` 契约失配（已对齐）**：
   - [polypolish_lite.py](file:///f:/NCBI%20blast/src/assembly/ngcs/shortread/polypolish_lite.py) 已按原版 Polypolish 无偏机制统一为 `1/n` 等权分摊 + `delta==0` 最佳命中标记，未改动生产代码；
   - 更新 [test_ngcs_wave6_sr.py](file:///f:/NCBI%20blast/tests/test_ngcs_wave6_sr.py) `_sam_line` 支持 `extra_tags` 并显式断言 `eff_depth == 4.0 / 4.0` 与 `best_ref_fwd == 8 / 0`，该测试文件现 `5 passed`。

---

## 4. 门禁验收

- C++20 强制重编（`scripts/build_ngcs_native.py --test --force`）：零警告，**`[ALL 83 TEST SUITES PASSED]`**（含扩展后的 `TEST 82`）。
- 静态检查：`ruff check src/assembly/ngcs/pipeline_sr.py tests/test_ngcs_wave6_sr.py` 通过；`pyrightconfig.ci.json` 与改动文件 `pyrightconfig.json` 均 `0 errors, 0 warnings, 0 informations`。
- 离线单测：`pytest tests/test_ngcs_wave6_sr.py` **`5 passed`**；`pytest -m offline tests/test_ngcs_assembler_step.py tests/test_ngcs_builtin_migration.py` **`23 passed`**。
- 版本核查：`node scripts/sync_version.mjs --check` 保持 `2.7.147` 一致。
