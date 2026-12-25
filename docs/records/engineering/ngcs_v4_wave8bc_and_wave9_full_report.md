# NGCS v4 Wave 8B+8C+9 全模态算法升级、实测验收与根因修复报告

本报告记录 Wave 8B（短读长精度与连续性攻坚）、Wave 8C（短读长算力提速）、Wave 9（ONT、Hybrid 自适应双路、`PolypolishLite` C++20 原生流式管道与噬菌体后处理）的实施内容、实测捕获的 4 处根因 Bug 修复，以及 12 线程跨模态全量验收数据。

- 基线对照：Wave 8A（`e08ba7c`，`v2.7.134`，二进制快照 `/tmp/wave89_eval/base/ngcs_cxx_engine_w8a`）与 Wave 7 Hybrid/ONT/Polypolish 实测值
- 评测约束：严禁调参修复（AGENTS.md 第 9 条）；允许空间换时间；未修改 `E:\NGCS` 与 `G:\测序数据` 原始数据；验收后临时目录与脚本已全部清理
- 提交状态：尚未修改 `version.json`，尚未执行 `git commit` / `git push`

---

## 1. 核心改动总览

### 1.1 Wave 8B（短读长精度、解相与连续性）
- [path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)：
  - `ExSpander` Step 1 Case 1 增加物理重叠校验、屏蔽 `is_merged_periodic`、OpenMP 并行化与变长 `subN`（`len 4..12`）；
  - `HaplotypeBubblePhaser` 支持跨 1–2 个中间节点与保留 `deg >= 3` 外部侧枝，前置低深微气泡清理 `pop_superbubbles(post_pe=false)`；
  - `resolve_tandem_self_loops` 扩展上下游单拷贝链回溯截尾无偏条件密度、`m=0` 伴生捷径建模与展开后删边；
  - `resolve_composite_repeat_subgraphs` 增加边界冻结局部展开；
  - `decide_next` 移除无条件捷径豁免（`node_branch_cnt[tk] >= 2` 一律禁独吞投票）；`verify_reverse_symmetry` 单拷贝链对称外扩；Stage B 保护跨重复连续路径；
  - `verify_and_close_circular_contigs` 升级 `DUP_MARK` 全基因组重复 25-mer 掩蔽、2-bit 探针透传与 `<= 15 bp` 末端毛刺裁剪；
  - `DeadEndLocalAssembler` 支持 2 轮桥接、`path_len >= 2` 跨节点锚点、离端回退 `0..40 bp` 寻找可靠 25-mer 锚点与距离优先采样。
- [read_path_index.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_path_index.hpp)：`MAX_POSTINGS` 扩至 `24u`，新增 `FLAG_MERGED`/`FLAG_MERGED_PERIODIC` 零双计槽位替代、`extend_from_anchor` 扩至 28 节点与反向 `memcmp`。
- [read_ec_merger.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_ec_merger.hpp)：新增周期重复防缩并守卫（`periodic_ambig` / `is_periodic_or_indel`）与 `pair_to_merged` 映射。

### 1.2 Wave 8C（短读长算力提速）
- [compact_kmer_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_kmer_v2.hpp)：新增 `uint192_kmer`（覆盖 `65 <= k <= 96`，消除 `k=77` 在 `uint256_kmer` 上的多余字开销）。
- [read_ec_merger.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_ec_merger.hpp)：`LightweightReadCorrector` 升级 TTAS Bloom、50+14 bit 单 `uint64_t` 槽、鸽巢步长-25 跳过与 64 分片并行直方图/初始化，输出 `distinct_k25` / `unique_k25`。
- [compact_dbg_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_dbg_v2.hpp)：`FlatRobinHoodMap` 支持预哈希查询；`FastqFileReader::try_load` 预估 `reserve` + 双缓冲；`release_bloom()`；读段级批量 8 步 Bloom 预取与 `LC_SIZE=1024`（命中率门槛 15%）；`rescue_deadend_1x_mercy_kmers` 小 Bloom 预筛；`inject_prior_graph` 并行化与 `shift_left_pair`；`supplement_uncovered_prior` 局部连续未覆盖片段提取。
- [read_path_index.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_path_index.hpp)：64 分片并行 `rebuild_node_to_slots` 与并行直写 `mappings`。

### 1.3 Wave 9（ONT、Hybrid、`PolypolishLite` C++20 与噬菌体后处理）
- [hierarchical_polisher.py](file:///f:/NCBI%20blast/src/assembly/ngcs/consensus/hierarchical_polisher.py)：解耦 `hp_mask` SNP/Indel 封锁、补充 `_left_align_indel`、同聚物全删 0 长度观测、区间解冲突与 `-mapq` 优先抽样。
- [bidirected.py](file:///f:/NCBI%20blast/src/assembly/ngcs/graph/bidirected.py)：补齐 `containment_count` 深度桩、边 `"support"`、剪枝保护与微同源嵌合检测。
- [filter.py](file:///f:/NCBI%20blast/src/assembly/ngcs/graph/filter.py)：修复奇数相位二聚物与全局低复杂度占比保留长读，新增 `clean_read_sequence_with_reason` 保留原函数 `Optional[str]` 契约。
- [poa.py](file:///f:/NCBI%20blast/src/assembly/ngcs/consensus/poa.py)：贝叶斯后验 + 质量权重 + 双链保护，修复 `edlib.align` `I/D` 语义写反问题。
- [polypolish_engine.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/polypolish_engine.hpp) 与 [polypolish_lite.py](file:///f:/NCBI%20blast/src/assembly/ngcs/shortread/polypolish_lite.py)：新增 C++20 原生 `--polypolish-sam` 流式管道（严格 FR、`1/n` 等权、`-p 0.5`、Indel 最左对齐、O(1) 差分覆盖度、闭环 `L//2` 旋转旋回），无 `shell=True` 双 `Popen` 对接并保留 Python 降级路径。
- [pipeline_hybrid.py](file:///f:/NCBI%20blast/src/assembly/ngcs/pipeline_hybrid.py)、[cli.py](file:///f:/NCBI%20blast/src/assembly/ngcs/cli.py)、[assembler.py](file:///f:/NCBI%20blast/src/assembly/steps/assembler.py)：新增 `--hybrid-strategy {auto,sr_first,ont_first}` 自适应双路路由、`assemble_hybrid_ont_first` + `_rescue_unmapped_sr_plasmids` 漏检小质粒补救、侧翼锚定补洞与负间隙微重叠闭合。
- [circular_trimmer.py](file:///f:/NCBI%20blast/src/assembly/ngcs/spectral/circular_trimmer.py) 与 [postprocess.py](file:///f:/NCBI%20blast/src/assembly/phage/postprocess.py)：保护物理 ITR 线性基因组不被误裁标环；移除 `dtr_len >= 50` 短路；通过双链 5' 无软剪峰 + Bonferroni 泊松检验 + `>= 1.6x` 区间覆盖识别真实 `DTR`/`cos`/`pac`/`headful`；双相位 `locate_terl_start` 防跨起点 0 漏检；多候选 `>= 10 kb` 精修。

---

## 2. 实测捕获并根因修复的 5 处缺陷

1. **TEST 62（接缝紧贴共享重复物理不可辨识）**：拆分验证内部共享 `500 bp` 移动元件 + `5 bp` 毛刺裁剪（`closed=2, 12000/6000`）与接缝贴 `500 bp` 共享重复防假环化反例（`closed=0`），拒绝放宽 `all.size() >= 3u` 以避免双拷贝 IS 染色体假闭环。
2. **`s4_strain_meta` 单倍型 Switch Error（初测 `mm: 1.59 -> 10.91`, `c500: 639 -> 788`）**：
   - GFA 与 `minimap2 --cs` 实证 `HaplotypeBubblePhaser` 在 `cov_bridged_cut`（无 PE 纯覆盖度跨接）路径上对跨中间节点及 `deg >= 3` 复杂接缝绕过了 `agree_c >= 3u` 校验（GFA 预阶段 `mm: 1.50 -> 5.55`）。
   - 修复：限制 `is_cov_bridge` 仅在单枢纽无侧枝（`shared_chain.size() == 1 && in_deg == 2 && out_deg == 2`）上生效；`has_ext` 时确保外部侧枝保留在高丰度主单倍型链上。
3. **`ExSpander decide_next` `subN` 与锚点过滤过度**：
   - 仅在紧邻前驱为重复节点（`is_repeat_node(P[P.size() - 2].u)`）时启用 `subN`，改为从近到远选首个非重复锚点且 `level_max >= 2` 的层并删除 1 票 `has_any_hit` 兜底；
   - 恢复 `curr_is_rep` 对称过滤（保留 `node_branch_cnt[tk] >= 2` 禁豁免）。
4. **`E. coli MG1655` `1552034` 处 `178 bp` 整段缺失（初测 `DEL 178`, `NM=178`）**：
   - 根因：正向双拷贝 `155 bp` 串联重复（周期 `178 bp`）诱导 `PeOverlapMerger` 产生极左尾假缩并合并伪长读，进而污染 `ReadPathStore` 子路径。
   - 修复：在 `ReadPathStore`（`build` 与 `incremental_rebuild`）增加 `is_suspicious_merged_collapse` 贝叶斯守卫（串联自环 / 2-节点环检验 `ins.weight(L_m + ΔL) > ins.weight(L_m)`，或极左离群区 `L_m < ins.p01 - ins.sigma` 穿越分叉节点），自动撤销假缩并并回退为原始未合并 `(R1, R2)`；新增 `TEST 64` 锁定回归。
5. **`postprocess.py` 噬菌体 T7 2x DTR 误判为 `headful`**：
   - 根因：`_run_minimap2_paf_detailed` 调用 `minimap2 -x sr` 未传 `-c`，PAF 仅返回 seed 链区间（如 `qstart=10..qend=140`），被 `qstart == 0` / `qend == qlen` 过滤全数丢弃（`fwd[0:5] = [0,0,0,0,0]`）。
   - 修复：WSL 与 Linux 两分支均追加 `"-c"` 启用碱基级末端延伸，并补充 Python 回归单测。

---

## 3. 测试门禁

- **C++20 单元测试**（`python scripts/build_ngcs_native.py --test --force`）：零编译警告，**`[ALL 65 TEST SUITES PASSED]`**（新增 `TEST 58`–`TEST 64`）。
- **Python 静态检查与定向单测**：`ruff check` 通过、`npx.cmd pyright -p pyrightconfig.ci.json` `0 errors, 0 warnings, 0 informations`、Wave 8B+8C+9 相关 `pytest -m offline` 全绿（含新增 `test_run_minimap2_paf_detailed_enables_base_extension_flag`，共 `77 passed`）。

---

## 4. 12 线程跨模态实测对标

### 4.1 短读长真实 4 样本（Wave 8B+8C+9 最终版 vs Wave 8A 基线）

全部真实样本墙钟时间均已压至 `< 100s`（提速 **32%–44%**）：

| 样本 | 版本 | 墙钟 (s) | 提速 | 峰值 RSS (MB) | `k=77` (s) | c500 (`scaf`) | N50 (`scaf`) | Max | Circ | N |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` | Wave 8A 基线 | 96.53 | — | 1,548.7 | 15.55 | 50 (43) | 476,440 (509,272) | 1,818,246 | 1 | 20 |
| `aer_1` | **Wave 8BC9** | **61.79** | **-36.0%** | 1,600.8 | **6.65**\* | **48** (43) | **476,594** (509,106) | 1,359,797 | 1 | 20 |
| `aer_6` | Wave 8A 基线 | 139.25 | — | 1,871.9 | 24.47 | 32 (27) | 303,659 (303,659) | 1,187,275 | 0 | 20 |
| `aer_6` | **Wave 8BC9** | **85.51** | **-38.6%** | 2,149.6 | **10.25**\* | 39 (29) | 263,833 (303,659) | **1,187,347** | **1** | 40 |
| `phage_025C` | Wave 8A 基线 | 81.24 | — | 1,680.4 | 11.54 | 1 (1) | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_025C` | **Wave 8BC9** | **45.79** | **-43.6%** | 1,732.5 | **6.51** | 1 (1) | 58,389 (58,389) | 58,389 | 1 | 0 |
| `phage_HP4` | Wave 8A 基线 | 138.19 | — | 2,576.2 | 15.37 | 27 (16) | 240,507 (528,411) | 567,573 | 0 | 10 |
| `phage_HP4` | **Wave 8BC9** | **93.74** | **-32.2%** | 2,613.4 | **11.94** | **25** (16) | **264,403 (907,108)** | 567,573 | 0 | **0** |

\*注：`k=77` 分阶耗时取首轮同构 12T 剖面记录（最终复测总墙钟由 `60.29s`/`82.06s` 微增 `1.5s`/`3.4s` 来自假缩并回退守卫）。

### 4.2 短读长合成 4 样本与公开参考 3 样本（QUAST `--min-contig 500`）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (`scaf`) | GF% | Dup | N50 (`scaf`) | NGA50 (`scaf`) | Mis (`scaf`) | MM/100k | Indel/100k (`scaf`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `s2_high_gc` | 基线 | 5.68 | 358.4 | 6 (4) | 99.629 | 1.000 | 326,236 (546,209) | 326,236 (546,209) | 0 (0) | 0.00 | 0.00 (0.19) |
| `s2_high_gc` | **新** | **4.84** | 429.1 | 6 (4) | 99.629 | 1.000 | 326,236 (546,209) | 326,236 (546,209) | **0 (0)** | 0.00 | 0.00 (0.19) |
| `s3_host_phage` | 基线 | 13.42 | 625.5 | 45 (38) | 99.531 | 1.001 | 1,455,585 (1,456,093) | 1,455,585 (1,456,093) | 0 (0) | 0.24 | 0.00 (0.00) |
| `s3_host_phage` | **新** | **9.96** | 633.0 | 45 (38) | 99.531 | 1.001 | 1,455,585 (1,456,093) | 1,455,585 (1,456,093) | **0 (0)** | 0.24 | 0.00 (0.00) |
| `s4_strain_meta` | 基线 | 5.64 | 222.5 | 639 (475) | 90.619 | 1.015 | 3,260 (4,944) | 2,765 (4,021) | 0 (0) | 1.59 | 0.00 (1.32) |
| `s4_strain_meta` | 初测 (Bug 1+2) | 4.35 | 236.0 | 788 (574) | 87.664 | 1.025 | 2,342 (3,368) | 2,102 (2,878) | 0 (0) | 10.91 | 0.00 (2.26) |
| `s4_strain_meta` | **复测 r2** | **4.62** | 235.2 | **638** (479) | **90.653** | 1.015 | 3,260 (4,706) | 2,765 (4,021) | **0 (0)** | 2.83 | 0.00 (1.39) |
| `s5_large_realref` | 基线 | 22.98 | 751.5 | 29 (17) | 99.099 | 1.000 | 200,447 (697,156) | 200,447 (697,156) | 0 (0) | 0.07 | 0.04 (0.18) |
| `s5_large_realref` | **复测 r2** | **18.04** | **574.6** | **28** (19) | 99.089 | 1.000 | 199,702 (697,093) | 199,702 (697,093) | **0 (0)** | **0.04** | **0.00 (0.07)** |
| `t7_phage` (pub) | 基线 | 0.18 | 52.6 | 1 (1) | 99.599 | 1.000 | 39,777 (39,777) | 39,777 (39,777) | 0 (0) | 0.00 | 2.51 (2.51) |
| `t7_phage` (pub) | **新** | 0.24 | **25.6** | 1 (1) | 99.599 | 1.000 | 39,777 (39,777) | 39,777 (39,777) | **0 (0)** | 0.00 | 2.51 (2.51) |
| `lambda_phage` (pub) | 基线 | 0.20 | 53.0 | 1 (1) | 100.000 | 1.000 | 48,502 (48,502) | 48,502 (48,502) | 0 (0) | 0.00 | 0.00 (0.00) |
| `lambda_phage` (pub) | **新** | **0.19** | **27.5** | 1 (1) | 100.000 | 1.000 | 48,502 (48,502) | 48,502 (48,502) | **0 (0)** | 0.00 | 0.00 (0.00) |
| `ecoli_mg1655` (pub) | 基线 | 30.93 | 820.4 | 81 (73) | 98.571 | 1.000 | 133,136 (148,593) | 133,136 (148,593) | 0 (0) | 0.04 | 0.00 (0.04) |
| `ecoli_mg1655` (pub) | 初测 (Bug 3) | 21.82 | 730.9 | 83 (73) | 98.578 | 1.000 | 132,682 (148,593) | 132,682 (148,593) | 0 (0) | 0.15 | 0.02 (0.07) |
| `ecoli_mg1655` (pub) | **复测 r2** | **22.86** | 866.9 | 83 (74) | 98.570 | 1.000 | 133,136 (148,593) | 133,136 (148,593) | **0 (0)** | 0.11 | **0.00 (0.04)** |

- `ecoli_mg1655` 目标区间 `1,529,056..1,570,985` 复测确认 `ngcs_u47` (`23,096 bp, NM=0`)、`ngcs_u48` (`18,736 bp, NM=0`)、`ngcs_u84` (`479 bp, NM=0`)、`ngcs_u100` (`259 bp, NM=0`)，`178 bp` 缺失完全消除。
- `s4_strain_meta` 逐分子覆盖率（`minimap2 -x asm5`, `qlen >= 500`, `id >= 99%`, primary）：基线 `a1=97.81%, a2=86.89%, b=78.28%` -> 初测 `a1=90.05%, a2=80.09%, b=78.21%` -> 复测 r2 `a1=97.64%, a2=85.99%, b=78.21%`（最大 contig `28,283 -> 29,638 bp`）。

### 4.3 ONT、Hybrid 自适应双路、`PolypolishLite` C++20 与噬菌体专项

| 用例 / 管线 | 自动策略 | 墙钟 (s) | RSS (MB) | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) | 关键验证 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `s2_high_gc` ONT | — | 51.79 | 859.0 | 2 / 1,049,999 | 100.000 | 1.000 | 999,999 / 999,999 | 0 | 0.00 / 0.10 / 0.00 | 2 环闭环 |
| `s5_large_realref` ONT | — | 110.78 | 2,172.9 | 1 / 2,821,359 | 100.000 | 1.000 | 2,821,359 / 2,821,359 | 0 | 0.00 / 0.07 / 0.00 | 1 环闭环 |
| `s2_high_gc` Hybrid | `ont_first` (40.2x) | 57.20 | 870.1 | 2 / 1,050,000 | 100.000 | 1.000 | 1,000,000 / 1,000,000 | **0** | **0.00 / 0.00 / 0.00** | 双环精确无误 |
| `s3_host_phage` Hybrid | `ont_first` (49.0x) | 156.44 | 1,880.1 | 6 / 1,757,517 | 100.000 | 1.031 | 1,499,984 / 1,499,984 | **0** | 20.26 / 10.70 / 0.00 | 前噬菌体存在额外重叠与误差（见第 5 节） |
| `s4_strain_meta` Hybrid (r2) | `sr_first` (23.9x) | **18.37** | **230.6** | 184 / 1,443,042 | 94.547 | 1.016 | 68,977 / 61,737 | **0** | 75.66 / 23.39 / **166.52** | 较 Wave 7 提速 2.85x、RSS -81.6%、N 碱基 -59.7% |
| `s5_large_realref` Hybrid | `ont_first` (35.3x) | 129.07 | 2,171.7 | **1 / 2,821,358** | **100.000** | **1.000** | **2,821,358 / 2,821,358** | **0** | **0.00 / 0.07 / 0.00** | 单环一致度 99.9972%（Wave 7 为 3 条 / 1.59M） |
| `hybrid_high_ont_plasmid` | `ont_first` (37.8x) | 25.29 | 473.6 | **2 / 607,800** | **100.000** | **1.000** | **603,600 / 603,600** | **0** | **0.00 / 0.00 / 0.00** | 0x-ONT 4.2 kb 小环质粒 100% 补救 |
| `hybrid_low_ont_repeat` | `sr_first` (10.1x) | **3.55** | 312.9 | **1 / 604,500** | **100.000** | **1.000** | **604,500 / 604,500** | **0** | **0.00 / 0.00 / 0.00** | 低覆盖 ONT 自动走 SR-first 单环零误差 |

- **`PolypolishLite` C++20 管道（真实 `aer_1`, 3.48M 对, 2 轮, 12T）**：`engine=polypolish_cxx`、`fallback_used=False`、零死锁零回退 Python，修复 `1` 个 Indel，墙钟由 Wave 7 的 `181.2s` 降至 **`101.06s`（-44.2%）**。
- **噬菌体专项**：
  - `t7_monomer`（真 2x 覆盖 240 bp DTR，修复 `-c` 后）：`strategy=DTR`、`confidence=high`、`fwd_peak_pos=0`、`rev_peak_pos=239`、`inferred_dtr_len=240`、`dtr_cov_ratio=2.42`（0 bp 偏差）。
  - `phi29_itr`（120 bp 物理 ITR 线性）：`in_len=19240`、`out_len=19240`、`is_circular=False`、`trim_bp=0`。

---

## 5. 如实记录的残留边界与后续建议

1. **`PolypolishLite` 墙钟为 `101.06s`（未达 `< 25s` 预期）**：C++20 管道本身无瓶颈，主要耗时来自 2 轮全量 `minimap2 -a -x sr --secondary=yes -N 50` 对 3.48M 对真实读段执行多映射比对（且 `aer_1` 无未闭环断点时仍跑满 2 轮）。后续可考虑第 2 轮仅针对高争议/闭环接缝 ROI 局部重映射。
2. **`s3_host_phage` Hybrid（`ont_first`）较 Wave 7 `sr_first` 存在精度回退**：虽然 `c500` 由 `11 -> 6`、`GF%` 由 `99.902 -> 100.000%`、`mis=0`，但 `dup=1.031`、`mm=20.26`、`indel=10.70`、`phage_c_prophage` 仅 `21.14%`（`id=96.972%`），多出 1 条 `44.3 kb` 与 1 条 `8.3 kb` 线性重叠碎片。根因在于宿主整合前噬菌体场景下 `ont_first` 去冗余与短读多映射抛光尚不如 `sr_first`（Wave 7 `mm=0.06, indel=0.00`）干净，后续需排查 `ont_first` 在含整合前噬菌体及多深度游离噬菌体混合样本中的去重与抛光逻辑。
3. **`s4_strain_meta` 短读长 `mm=2.83`（基线 `1.59`）与 Hybrid `mm=75.66`**：已修复主要 Switch Error（`10.91 -> 2.83`），但仍有少量近缘单倍型残余错配（且 Hybrid 仍未追上 Wave 7 `mm=50.70`）。`s4` Hybrid 虽提速 2.85x 且 `N50`、`N` 碱基大幅改善，后续需进一步审视 `pipeline_hybrid.py` 的低覆盖 `companion_b` 补洞与差异位点 LLR 判定。
4. **`s5_large_realref` 剩余 12 个未解重复**：其中 4 个（`769 / 1448 / 1675 / 2933 bp`）超过 `insert_p99` 属短读长物理不可辨识边界，其余 8 个为 `127..214 bp` `insufficient_unique_support`。
5. **`aer_1` 最大 contig（`1.82M -> 1.36M`）与 `aer_6` contig N50（`303.7k -> 263.8k`, `scaf N50` 持平 `303.7k`）**：在 `aer_6` 新闭合 1 条环状质粒、总耗时下降 38.6% 的同时出现单点未跨断链；无参考基因组无法断定是更保守防嵌合还是漏解，保留现状不做特例调参。
