# NGCS v4 Wave 11 全模态拼接算法升级、实测消融与验收报告

本报告记录 NGCS v4 全模态拼接引擎（随 `v2.7.147` 归档提交，同步 `package.json`、`electron-shell/package.json`、`src/web-next/package.json`）在 Wave 11 阶段的第一性原理审查发现、4 个子包（Pack 1–4）机制级升级、`bidirected.py` 传递边 `dv` 守卫经实测消融修正为噪声分布门控的过程，以及 WSL 12 线程全模态实测对标结果。

- 基线对照：Wave 10 实测数据（[ngcs_v4_wave10_full_audit_and_upgrade_report.md](ngcs_v4_wave10_full_audit_and_upgrade_report.md)）
- 约束遵守：禁止调参修复（`AGENTS.md` 第 9 条）；先写回归测试验红灯再改实现验绿灯；未修改 `E:\NGCS` 与 `G:\测序数据` 原始数据；验收完毕后已彻底清理 WSL 临时目录 `/tmp/wave11_audit`、`/tmp/wave11_eval` 及会话临时脚本
- 提交版本：`v2.7.147`（同步 `package.json`、`electron-shell/package.json`、`src/web-next/package.json`）

---

## 1. 机制级升级摘要（Pack 1–4）

### 1.1 Pack 1：C++20 原生短读长引擎
涉及文件：[compact_dbg_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_dbg_v2.hpp)、[read_ec_merger.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_ec_merger.hpp)、[read_path_index.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_path_index.hpp)、[path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)。
- `estimate_spectral_snr_valley` 在 `is_meta` 分支接入泊松尾门控（`has_clear_valley && main_peak >= 120 && valley_ratio < 0.05` 时允许升至 `[2, 4]`，其余保持 `2u`），并新增 `FastqFileReader::next_record` 流式记录读取接口。
- 修复 `read_ec_merger.hpp` 在 `hist[1] == 0` 时 `c=2` 局部极小值边界误判问题。
- 强化 `read_path_index.hpp` 与 `path_expander_phasing.hpp` 路径索引与解相边界一致性，并补齐 C++20 单测 `TEST 70..73`。

### 1.2 Pack 2：`PolypolishLite` 原生与 Python 回退 + 第 2 轮局部增量加速
涉及文件：[polypolish_engine.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/polypolish_engine.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)、[polypolish_lite.py](file:///f:/NCBI%20blast/src/assembly/ngcs/shortread/polypolish_lite.py)。
- 新增 `--edits-out`、`--edit-windows` 与 `--filter-fastq-regions`（canonical `19-mer` 局部窗口过滤模式）；第 2 轮仅抽取第 1 轮已修改窗口相关读对执行复检，消除全量多映射重复开销。
- 修复 `delta == 0` 双链原生参考保护（`best_ref_fwd_diff` / `best_ref_rev_diff` + `WeightVote::best_cnt`）、Deletion 独立覆盖差分数组（`del_cov_fwd_diff` / `del_cov_rev_diff`）计入 SNP 分母、0.05 占比分桶冲突裁决（`alt_w` 降序且 Indel 优先）、环状模 `L` 左对齐（`left_normalize_indel_circular`）及孤立 `<= 2 bp` `N` 修复（`is_isolated_n`）。
- Python 回退路径完整对齐上述数学逻辑，并完成复杂度拆分。新增 C++20 单测 `TEST 74..75` 及 2 项 Python 回退单测。

### 1.3 Pack 3：Hybrid 混合组装
涉及文件：[pipeline_hybrid.py](file:///f:/NCBI%20blast/src/assembly/ngcs/pipeline_hybrid.py)。
- `_dedup_contained_hits` 改为主比对、`AS` 分数与一致性优先；PAF 解析过滤次级比对 `tp:A:S`，降低旁系/亚株串扰。
- `_resolve_gap_with_dbg` 通过 `_materialize_node_path` 精确扣除两端 dBG overlap；`_racon_consensus_gap` 在 `< 60 bp` 极短间隙改走 `_consensus_short_gap` 多读段多数投票共识，杜绝直接输出未经纠错的单条裸 ONT 模板读段。
- 新增 `_locate_anchor_cut_left_checked` / `_locate_anchor_cut_right_checked` / `_try_stitch_cons_into_pair`，任一侧锚点失配时拒拼防止未裁侧翼造成巨型插入；移除多跳 repeat 链整段覆写兜底。
- `_build_repeat_and_unique_sets` 引入 Kirchhoff 双侧流守恒识别大型共享重复节点（如宿主 + 前噬菌体共享区）。
- 新增 `_is_bridge_depth_compatible`，拒绝无 dBG 边且低支持（`< 5`）的跨丰度（`>= 2.2x`）误桥接。
- `_try_load_gfa_graph` 融合 `assembly.fasta` 中独有的低-k 补救 contig（`>= 1 kb` 且 k-mer 覆盖率 `< 50%`）。
- `_parse_unitig_header_lens_depths` 兼容 `cov=` 字段；`select_hybrid_strategy` 在 `>= 20 kb` 节点不足 2 条时回退 `>= 5 kb` 节点评估策略。新增 5 项单测。

### 1.4 Pack 4：ONT 纯长读长与噬菌体后处理
涉及文件：[postprocess.py](file:///f:/NCBI%20blast/src/assembly/phage/postprocess.py)、[circular_trimmer.py](file:///f:/NCBI%20blast/src/assembly/ngcs/spectral/circular_trimmer.py)、[post_processor.py](file:///f:/NCBI%20blast/src/assembly/ngcs/consensus/post_processor.py)、[hierarchical_polisher.py](file:///f:/NCBI%20blast/src/assembly/ngcs/consensus/hierarchical_polisher.py)、[bidirected.py](file:///f:/NCBI%20blast/src/assembly/ngcs/graph/bidirected.py)、[pipeline.py](file:///f:/NCBI%20blast/src/assembly/ngcs/pipeline.py)。
- `phage/postprocess.py`：`verify_circularity_by_reads` 对 DTR 场景要求单条读段跨过整段 DTR 或双端 PE 跨 DTR 配对到左端 `Body` 并消费 `dtr_head_overhang_bp`；`infer_packaging_strategy` 将中点旋转参考回贴坐标映射回原坐标；`reorient_genome_to_terl` 在 `not is_circ` 时原样输出未裁尾序列；多 contig 下 `packaging_by_contig` 不再串用主 contig `packaging_info`。
- `circular_trimmer.py`：`_trim_kmer_monomer` 增加全长周期性校验，发卡切开后无闭环则返回 `False`。
- `post_processor.py`：独立闭环分子不被长度 `> 1.20x` 的宿主前噬菌体吞噬。
- `hierarchical_polisher.py`：环状抛光启用 `--secondary=yes -N 2` 与模 `L` 去重；`>= 6 bp` 缺失计入 SNP 分母；增加 `6x` 双链一致救援；`_extract_interior_circular_monomer` 全锚点失配时回退 `fallback_orig_seq`。
- `bidirected.py`：先检测嵌合与自回文再裁决 `contained_by`（防嵌合宿主连坐正常骨干读段）；`_detect_chimeras` 对 `spanning >= 3` 条独立长读跨越的断点放行；`_pop_bubbles` 按单边平均分比较气泡臂；`_transitive_reduction` 的 `dv` 守卫经实测消融修正为实测噪声分布门控（见第 2 节）。
- `pipeline.py`：`is_meta` 且 `> 2000` 读段时启用 `15-mer` 数字归一化（`target_cov=60`）；用户显式 `min_containment_identity` 不再封顶 `0.95`。新增 6 项单测及 1 项 `dv` 守卫分布回归单测。

---

## 2. 首轮实测异常排查与无调参根因修正

首轮 WSL 12 线程合成 10 组实测（10/10 均 `# misassemblies == 0`）暴露出 3 处异常，逐一完成只读诊断与单项消融：

1. **`ont_s2_high_gc` / `hyb_s2_high_gc` 断裂回退（`c500: 2 -> 4`、`Dup: 1.000 -> 1.056`、`MM/Indel: 0 -> 11.63 / 12.62`）**
   - 断点位于 `chr1:208468..218372`（参考基因组上完全唯一，`mapq=60`）。
   - 对 `bidirected.py` 四处改动做单项消融，`cur` 为 `u=7, circ=1, TR=313, edges=144, branch_nodes=8`，仅关闭 `dv_guard_keep` 后即恢复 `u=2, circ=2, TR=315, edges=142, branch_nodes=0`（其余三项开关均无影响）。
   - 打印触发边确认根因：原逻辑用硬编码常数 `0.015` 搭配 `max(dv_vw, dv_wx)`。在 `s2` 单峰测序噪声（`dv_mode=0.069, dv_sigma_l=0.00504, dv_valley=None`）下，随机低噪声直连边 `dv_vx=0.050` 对比均值绕行边 `dv_vw=0.067, dv_wx=0.063` 误触发保护，多留 2 条传递边直接打断双环图。
2. **`ont_s4_strain_meta` 碎片与重复度抬升（首轮 `c500=177, Dup=4.266, total_bp=6,390,355`）**
   - 单项消融同样证实 `dv_guard_keep` 误留 5 条传递边（`u=186, tot_bp=6,657,585, bubbles=0` -> `no_dv_guard: u=174, tot_bp=6,237,357, bubbles=2`）。
   - 剩余基线碎片属于 Q18 单峰测序错误率（6.9%）掩盖 `strain_a1`/`strain_a2` 低分歧（~1.2%）时的既有弦图分解边界。
3. **`hyb_s4_strain_meta` 中 `strain_a1` `total_NM` 由 `184` 升至 `375`**
   - 经 `minimap2 -c --cs=short` 定位，`ngcs_hybrid_scaffold_5 (79,255 bp)` 跨过 `strain_a1:[537708..600000]` 与 `strain_a2:[0..16963]` 环状 0 点同源区（实测参考序列 `a1_tail` 与 `a2_tail` 仅差 `1.29%`，`a2_head` 与 `a1_head` 仅差 `1.14%`），导致 `a1` 端新增 `NM=188`；但 `a1 + a2` 合计 `NM` 实际由 `2,122` 降至 `1,427`（**-32.8%**），`NGA50` 由 `61,737` 升至 `76,471`（**+23.9%**），属近缘亚株同源单倍型重分配，并非硬 Bug。

**修复方式（严格 TDD，无调参魔数）**：
在 [bidirected.py](file:///f:/NCBI%20blast/src/assembly/ngcs/graph/bidirected.py) 抽取 `_should_keep_transitive_direct_edge(e_vx, e_vw, e_wx)`：
- 将 `max(dv_vw, dv_wx)` 改为几何必要条件 `detour_min = min(dv_vw, dv_wx)`（双侧绕行均高分歧才表明中间节点属异株）；
- 当 Pass 1 已估计分布且存在双峰分歧谷底 `dv_valley` 时，判据为 `dv_vx <= dv_valley < detour_min`；
- 当存在单峰 `dv_mode` 且无谷底时，单株（`not is_metagenome`）直接关闭误保；宏基因组要求 `detour_min > dv_mode + 3.0 * sigma` 且 `detour_min - dv_vx >= 3.0 * sigma`（`sigma = max(dv_sigma_l, 0.003)`）；
- 仅在未运行 Pass 1（`dv_mode is None`）时回退双侧显著差异判据 `detour_min >= max(dv_vx * 2.0, dv_vx + 0.02)`。

---

## 3. WSL 12 线程全模态实测对标

### 3.1 短读长真实 4 样本（对比 Wave 10 基线）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (`scaf`) | 总长 (bp) | N50 (`scaf`) | Max (`scaf`) | Circ | N (`scaf`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` | Wave 10 | 67.48 | 1,704.1 | 45 (42) | 5,282,966 | 690,303 (986,074) | 1,359,797 (1,818,246) | 1 | 10 |
| `aer_1` | **Wave 11** | **62.65** | 1,705.2 | 47 (43) | 5,283,430 | **690,531** (897,437) | 1,359,797 (1,818,246) | 1 | 10 |
| `aer_6` | Wave 10 | 79.91 | 1,976.9 | 33 (27) | 4,407,359 | 303,659 (336,040) | 1,187,347 (1,187,347) | 1 | 30 |
| `aer_6` | **Wave 11** | 86.20 | **1,974.2** | 34 (28) | 4,408,399 | 303,659 (336,040) | 1,187,275 (1,187,275) | 0 | 30 |
| `phage_025C` | Wave 10 | 54.84 | 1,732.5 | 1 (1) | 58,389 | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_025C` | **Wave 11** | **47.92** | 1,732.6 | 1 (1) | 58,389 | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_HP4` | Wave 10 | 84.09 | 2,619.0 | 23 (17) | 2,737,144 | 264,403 (528,411) | 567,573 (1,209,420) | 0 | 0 |
| `phage_HP4` | **Wave 11** | 91.36 | 2,697.3 | **22** (17) | 2,737,026 | **318,700** (528,411) | 567,573 (1,209,420) | 0 | 0 |

注：`phage_HP4` contig N50 提升 **+20.5%**（`264,403 -> 318,700 bp`）；`aer_1` 墙钟提速 **7.2%**（scaffold N50 波动 `-9.0%`）；`phage_025C` 提速 **12.6%** 并保持单环闭合；`aer_6` 主指标持平（`circ` 标注由 `1` 变为 `0`）。

### 3.2 短读长合成 4 样本（QUAST `--min-contig 500`）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (`scaf`) | GF% (`scaf`) | Dup | N50 (`scaf`) | NGA50 (`scaf`) | Mis (`scaf`) | MM/100k (`scaf`) | Indel/100k (`scaf`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `s2_high_gc` | Wave 10 | 3.99 | 437.6 | 6 (4) | 99.629 (99.642) | 1.000 | 326,236 (546,209) | 326,236 (546,209) | 0 (0) | 0.00 (0.00) | 0.00 (0.19) |
| `s2_high_gc` | **Wave 11** | 4.05 | **428.7** | 6 (4) | 99.629 (99.642) | 1.000 | 326,236 (546,209) | 326,236 (546,209) | **0 (0)** | **0.00 (0.00)** | **0.00 (0.19)** |
| `s3_host_phage` | Wave 10 | 8.04 | 635.1 | 45 (38) | 99.531 (99.531) | 1.001 | 1,455,585 (1,456,093) | 1,455,585 (1,456,093) | 0 (0) | 0.24 (0.24) | 0.00 (0.00) |
| `s3_host_phage` | **Wave 11** | 8.20 | **622.7** | 47 (39) | 99.531 (99.531) | 1.001 | 1,442,931 (1,456,093) | 1,442,931 (1,456,093) | **0 (0)** | 0.24 (0.24) | 0.00 (0.00) |
| `s4_strain_meta` | Wave 10 | 3.83 | 236.0 | 623 (467) | 90.707 (90.710) | 1.014 | 3,318 (4,706) | 2,795 (4,021) | 0 (0) | 3.04 (3.00) | 0.00 (1.17) |
| `s4_strain_meta` | **Wave 11** | 4.37 | **230.9** | 624 (**460**) | **91.947 (91.950)** | 1.015 (**1.004**) | **3,381 (4,935)** | **3,033 (4,248)** | **0 (0)** | 3.79 (3.75) | 0.00 (**1.08**) |
| `s5_large_realref` | Wave 10 终测 | 12.70 | 577.4 | 28 (19) | 99.087 (99.087) | 1.000 | 184,626 (697,093) | 184,626 (697,093) | 0 (0) | 0.04 (0.04) | 0.00 (0.07) |
| `s5_large_realref` | **Wave 11** | 15.17 | **568.4** | **27** (19) | 99.087 (99.087) | **1.000** | **199,639** (697,093) | **199,639** (697,093) | **0 (0)** | **0.04 (0.04)** | **0.00 (0.07)** |

- `sr_s4_strain_meta` GF 提升 **+1.24%**（`90.707% -> 91.947%`），NGA50 提升 **+8.5%**（`2,795 -> 3,033`），scaffold Dup 降至 `1.004`；逐分子（`minimap2 -x asm5`, `id >= 99%`）：`companion_b=94.753% (99.993%)`、`strain_a1=99.900%`、`strain_a2=98.072%`。
- `sr_s5_large_realref` contig N50 / NGA50 提升 **+8.1%**（`184,626 -> 199,639`），保持 `0 misassemblies` 与 `0.04 mm/100k`。

### 3.3 Hybrid、ONT 与 `PolypolishLite` 实测（对比 Wave 10 基线）

| 用例 / 管线 | 版本 | 自动策略 | 墙钟 (s) | RSS (MB) | c500 / 总长 / 环 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `s2_high_gc` Hybrid | Wave 10 | `ont_first` | 56.93 | 871.1 | 2 / 1,050,000 / 2 | 100.000 | 1.000 | 1,000,000 / 1,000,000 | 0 | 0.00 / 0.00 / 0.00 |
| `s2_high_gc` Hybrid | **Wave 11** | `ont_first` | 58.22 | 875.8 | **2 / 1,050,000 / 2** | **100.000** | **1.000** | **1,000,000 / 1,000,000** | **0** | **0.00 / 0.00 / 0.00** |
| `s3_host_phage` Hybrid | Wave 10 | `sr_first` | 19.96 | 640.8 | 11 / 1,701,142 / — | 99.729 | 1.000 | 1,500,000 / 1,500,000 | 0 | 3.00 / 0.00 / 0.00 |
| `s3_host_phage` Hybrid | **Wave 11** | `sr_first` | 20.55 | 642.0 | **7** / 1,704,866 / **3** | **99.914** | 1.001 | **1,500,000 / 1,500,000** | **0** | 3.58 / **0.00 / 0.00** |
| `s4_strain_meta` Hybrid | Wave 10 | `sr_first` | 17.83 | 227.7 | 160 / 1,452,520 / 0 | 95.271 | 1.015 | 72,045 / 61,737 | 0 | 67.28 / 4.89 / 149.88 |
| `s4_strain_meta` Hybrid | **Wave 11** | `sr_first` | 17.99 | 248.8 | **154** / 1,480,771 / 0 | 94.551 | 1.043 | **76,471 / 76,471** | **0** | 106.26 / **3.38 / 87.45** |
| `s2_high_gc` ONT | Wave 10 | — | 46.80 | 865.8 | 2 / 1,049,999 / 2 | 100.000 | 1.000 | 999,999 / 999,999 | 0 | 0.00 / 0.10 / 0.00 |
| `s2_high_gc` ONT | **Wave 11** | — | 48.99 | 872.3 | **2 / 1,049,999 / 2** | **100.000** | **1.000** | **999,999 / 999,999** | **0** | **0.00 / 0.10 / 0.00** |
| `s3_host_phage` ONT | **Wave 11** | — | 138.28 | 1,882.6 | 5 / 1,749,324 / **4** | **100.000** | 1.026 | **1,499,993 / 1,499,993** | **0** | 20.06 / 15.09 / 0.00 |
| `s4_strain_meta` ONT | Wave 11 修复前 | — | 63.96 | — | 177 / 6,390,355 / 0 | 99.859 | 4.266 | 36,504 / 48,264 | 0 | 724.78 / 719.38 / 0.00 |
| `s4_strain_meta` ONT | **Wave 11 终测** | — | 60.93 | 646.0 | **163 / 5,901,822** / 0 | **99.859** | **3.940** | **36,550** / 48,107 | **0** | **680.54 / 678.72** / 0.00 |

- **`hyb_s3_host_phage` 逐分子覆盖**（`minimap2 -x asm5`, `id >= 98.5%`）：`host=100.000% (99.9864%)`、`phage_a=100.000% (100.0%)`、`phage_b=100.000% (100.0%)`、`phage_c_prophage=98.527% (99.9529%)`（Wave 10 为 `95.376%`，提升 **+3.15%**）。
- **`hyb_s4_strain_meta`**：`NGA50` 提升 **+23.9%**（`61,737 -> 76,471`）、`Indel/100k` 下降 **-30.9%**（`4.89 -> 3.38`）、`N/100k` 下降 **-41.7%**（`149.88 -> 87.45`）；逐分子合并口径（`--secondary=no`, `id >= 98.5%`）：`companion_b=98.932% (NM=196)`、`strain_a1=96.561% (NM=375)`、`strain_a2=92.672% (NM=1,052)`。
- **`ont_s3_host_phage`**：全部 4 条分子（宿主 + Phage-A + Phage-B + 前噬菌体）`cov=100.0%`、标记 `4` 环、`# misassemblies == 0`。
- **`PolypolishLite` 真实 `aer_1`（3.48M 读对，12 线程）**：
  - **原态**：`engine=polypolish_cxx`、`fallback_used=False`、第 1 轮 0 编辑直接收敛（`rounds_run=1`），耗时 **`53.89s`**，峰值 RSS **`648.4 MB`**。
  - **注入 2 处 1-bp SNP（第 1 轮全量 + 第 2 轮 `--filter-fastq-regions` 局部增量复检）**：`rounds_run=2`、`snps_fixed=2`、`indels_fixed=0`、`restored_p1=True`、`restored_p2=True`，2 轮合计耗时 **`62.10s`**（第 2 轮局部增量预筛 + 复检仅约 **`8.2s`**，相对再跑全量提速约 **6.6x**）。

---

## 4. 单元测试与静态门禁汇总

- **C++20 原生单元测试**（`scripts/build_ngcs_native.py --test --force`）：零警告，**`[ALL 76 TEST SUITES PASSED]`**（新增 `TEST 70..75`，其中 `TEST 75` 验证 `--filter-fastq-regions` `orig_pairs=1200 -> filt_pairs=138`）。
- **Python 离线单元测试**：覆盖 `tests/test_hybrid_assembly.py`、`tests/test_phage_assembly_refinement.py`、`tests/test_ngcs_ont_haplotype_and_polish.py`（含新增 `test_transitive_reduction_dv_guard_uses_noise_distribution`）、`tests/test_repo_hygiene.py`、`tests/test_static_safety_guards.py`、`tests/test_core_layer_and_task_db.py`。
- **静态与版本校验**：本轮修改 Python 文件 `ruff check` 零告警；`pyrightconfig.ci.json` 与本次改动文件 `pyrightconfig.json` 均为 `0 errors / 0 warnings`；`node scripts/sync_version.mjs --check` 保持 `2.7.147` 一致。

---

## 5. 客观物理边界与后续方向

1. **Q18 单峰测序噪声下极近缘双亚株 `ont_s4_strain_meta` 分解边界**：两株 `strain_a1`/`strain_a2` 间序列分歧（~1.2%）显著低于 ONT 单读错误率（~6.9%），Pass 1 `dv` 分布呈单峰无谷底（`dv_valley=None`），导致弦图在双亚株间产生大量短边分叉与重复覆盖（`Dup=3.940`）。后续若需攻克纯 ONT 近缘亚株分离，需引入读段级 SNP 变体图或局部单倍型 phasing 而非仅依赖全长 `dv` 统计。
2. **`hyb_s4_strain_meta` 环状同源接缝单倍型归属**：`strain_a1` 与 `strain_a2` 环状起点两侧高度相似（~1.1%–1.3%），`sr_first` 在无更长跨分歧锚点时会在局部同源段选择合并单倍型（虽使 `a1+a2` 总 NM 降 32.8%，但单株 `a1` NM 偏高）。
3. **`aer_6` 真实样本环化标记稳定性**：Wave 11 中 `aer_6` contig/scaffold N50 完全持平，但 `circ` 标记由 `1` 变为 `0`，后续可定向排查对应质粒或环状片段末端的低深度接缝判定条件。
