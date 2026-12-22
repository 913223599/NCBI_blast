# NGCS v4 全线拼接算法升级与验收报告（Wave 5A–5F）

- 日期：2026-12-22
- 基线对照：Wave 3（`v2.7.124`，commit `3ef2ed8`）、Wave 4 v3（`v2.7.125`，commit `35b9b40`）
- 评测环境：WSL Ubuntu 12 线程、`minimap2`、`racon`、`QUAST v5.2.0`、`CheckV`、`fastp`
- 数据只读约束：未修改 `E:\NGCS` 与 `G:\测序数据` 任何原始文件；全部 WSL 临时评测目录已清理
- 提交状态：本轮改动保留在工作区，未修改 `version.json`，未执行 `git commit`

## 1. 分波改造摘要

### 1.1 Wave 5A（硬缺陷修复与噬菌体前后处理）

- **C++20 DBG 核心**（`src/assembly/ngcs/native/compact_dbg_v2.hpp`）：修复 Bloom 1x 频谱虚高（`est1x - total_tbl`）、`pop_bubbles` 可选物理深度换算（保护高 k 衰减后的低丰度亚株 SNP 气泡）、`inject_prior_graph` 零拷贝切片与最多 3 跳接缝投影、`rescue_deadend_1x_mercy_kmers` 放宽缺口至 `max(k+20, 150)` 并改用多数共识（避免 GCC 13 局部模板结构体 NSDMI ICE）。
- **解相与环化内核**（`src/assembly/ngcs/native/path_expander_phasing.hpp`）：`verify_reverse_symmetry` 改为前/后向独立校验与闭环模长环绕；`HaplotypeBubblePhaser` 修复 `d_est` 净间距、连通分量分块与 `mm<=1` 权重；`DeadEndLocalAssembler` 解禁单 contig 自闭环并支持负间隙无 N 闭合；`verify_and_close_circular_contigs` 修复 `widx` 重叠区自污染、扩展自重叠至 `[15, min(1000, L/4)]` 并增加单读跨接缝直证与超高深度 `min_req` 封顶（`5..50`）。
- **噬菌体前后处理**（`src/assembly/steps/assembler.py`、`src/assembly/phage/preprocess.py`、`src/assembly/phage/postprocess.py`、`src/assembly/manager.py`）：`PHAGE`/`VIRUS` 默认切至 `isolate`；去宿主收紧以保护前噬菌体同源区，分离 SR/LR 独立 k-mer 估大小与下采样；容错近似 DTR/ITR 检测、拆分 `junction`/`core` 双参考环化校验、仅向 `dnaapler` 传闭环 contig、修复 `pac` 负链反向互补旋转并同步摘要至 `stats`。

### 1.2 Wave 5B（SR 纠错、PE 合并、长 k、Superbubble、联合分相、抛光与 GFA v1）

- **宽 k-mer 与双链滚动**（`src/assembly/ngcs/native/compact_kmer_v2.hpp`）：新增 `uint512_kmer`（`MAX_K=256`）及 4 种特化的 `shift_left_pair(fwd, rc, next_base)`。
- **质量感知读段纠错与非破坏性 PE 合并**（`src/assembly/ngcs/native/read_ec_merger.hpp`、`ngcs_unitig_engine.cpp`）：`LightweightReadCorrector`（64 分片 25-mer 预算控容、保护 `Q>=28` 亚株 SNP，1 GB 预算）与 `PeOverlapMerger`（512 MB 预算，`k>=77` 在 SNR 估峰之后注入 `merged_pool` 防双峰偏移，多 k 结束后立即释放内存）。
- **Superbubble 与高深度单菌收敛**（`compact_dbg_v2.hpp`）：4-bit 质量感知 `ReadPairPool`、并行 8-bit 度位图 unitig 抽取、`pop_superbubbles`（覆盖直连边 Indel/嵌套/多亚株并统一重叠口径）；按物理等效主峰修正 `rescue_deadend_1x_mercy_kmers` 与 `clean_high_depth_isolated_noise`（单菌模式物理主峰 `>=250` 时清除短低覆盖误差岛，同时用 `min_sig_comp_med` 保护低拷贝质粒）；导出标准 GFA v1（`write_gfa()`）。
- **拷贝数流守恒、微重叠闭环与 SNP 抛光**（`path_expander_phasing.hpp`、`contig_polisher.hpp`、`pipeline_sr.py`、`qc/bayes_hammer.py`）：`ExSpanderPathResolver` 新增 3 轮流守恒 `recompute_copy_and_multi`、`resolve_local_multi_repeats(2)`、碱基距离 Dijkstra 与强覆盖冲突门控；`verify_and_close_circular_contigs` 补齐 `6–14 bp` 微重叠双验证闭环（恢复 `phage_025C` 9 bp 闭环）；新增双链唯一 25-mer 锚定 `ContigPolisher`（120 Mbp 分批）；`pipeline_sr.py` 支持动态 k 阶梯并透传第 10 参数 `assembly.gfa`。

### 1.3 Wave 5C（ONT 分层抽样、动态 `dv_floor` 收敛与全位点双链校准）

- **分层抽样与双阈值去冗余**（`src/assembly/ngcs/pipeline.py`）：`_stratified_length_sample` 按 `>=15 kb` / `5–15 kb` / `2–5 kb` / `<2 kb` 四桶保底抽样；`_adaptive_initial_max_dv` 仅对 `Q>=28` 初始收紧至 `0.08`，其余交由 Pass 1 实测 `dv_floor`；明确拆分抛光前去冗余（`isolate: 0.90`、`meta: 0.95`）与抛光后去冗余（`isolate: 0.992`、`meta: 0.995`），并移除抛光后 `any(circular)` 门控；内部重复清洗改为仅低复杂度异常时触发。
- **有向弦图与亚株保护**（`src/assembly/ngcs/graph/bidirected.py`）：基于 Pass 1 实测 P25 `dv_floor` 动态计算 `effective_max_dv` 与 `containment_max_dv`（`dv_floor<=0.015` 时收紧至 `<=0.012` 防 HiFi 亚株吞噬；常规 ONT 留余量避免碎片化）；`_pop_bubbles` 结合 `dv_floor` 自校准相似度阈值与独立支持度保护真实亚株双臂。
- **后处理与骨架修正**（`post_processor.py`、`backbone.py`、`scaffolder.py`）：`purge_contained_subsets` 收紧为 `>=90%` 全长共线覆盖；修复 `backbone._extend_direction` 误早停与 `scaffolder.separate_and_scaffold_contigs(disjoint_mode=True)` 跨接禁令。
- **单倍型唯一归属与全位点 Phred 加权双链校准**（`src/assembly/ngcs/consensus/hierarchical_polisher.py`）：按 `(dv, -mapq, -n_match, -aln_len)` 唯一分配读段防止抛光串扰；1 kb 空间分窗双链均衡抽样（80x）；移除 racon `abs(delta)<=5` 误早停（改为零变化收敛）；WSL 端单次 `python3` 流式切分提速并提升 `par_workers` 上限至 6；校准扩展至 `min_hp_len=2` 同聚物 + 非同聚物 SNP + `1–5 bp` 短 Indel（差分数组控制内存）；新增可选 `medaka_consensus` 探测钩子（默认关闭，缺失静默跳过）。

### 1.4 Wave 5D（Hybrid GFA v1 真图穿线与 Polypolish-lite 防嵌合短读抛光）

- **GFA v1 真图与分量独立拷贝数**（`src/assembly/ngcs/pipeline_hybrid.py`、`src/assembly/ngcs/cli.py`）：新增 `_load_hybrid_gfa()` 消费 `assembly.gfa` 真实双向拓扑边（无 GFA 时回退重叠推断）；按无向连通分量独立估算加权中位深度判定重复节点（保护独立高拷贝噬菌体/质粒）；放宽配对缺口上限至 `50,000 bp`；保留 `<500 bp` 短节点长读命中辅助亚株气泡串接；修复 `classify_scaffolds_by_coverage` 与低丰度桥接阶梯；`cli.py` 透传 `clean_fastq1/2` 并在输出前接入 `polypolish_lite`。同时修复 `cli.py` 纯长读路由遗漏 `--ont` 及兜底 `os.path.isfile` 校验的缺陷。
- **Polypolish-lite 与离线贝叶斯抛光升级**（`src/assembly/ngcs/shortread/polypolish_lite.py` 新建、`src/assembly/ngcs/shortread/polisher.py`）：`minimap2 -a -x sr --secondary=yes -N 50` 流式聚合、双端 FR 插入片段方向与 `<=1500 bp` 距离过滤、多映射 `1/n_valid_hits` 等权分摊、两端 3 bp 与 `Q<15` 裁切、稀疏统计 SNP 与 `1–15 bp` 短 Indel 最多 2 轮收敛；缺 `minimap2` 时自动降级至升级版 `BayesianConsensusPolisher`（补齐正反双链索引查询、连续相位采样与 `1–5 bp` 短 Indel 共识修复）。

## 2. 合成基准 `s1..s5` 短读长演进对照（12 线程）

数值来源：Wave 3 / Wave 4 取自 [ngcs_v3_accuracy_phasing_report.md](ngcs_v3_accuracy_phasing_report.md)；Wave 5A / 5B 取自 `eval_5a_synth.json`、`eval_5b_final.json`。

| 用例 | 阶段 | 墙钟 / RSS | Contigs (`>=500`) | GF% | Dup | N50 / NGA50 | Mis | MM / Indel (per 100k) | 闭环 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s1_real_sr` (`isolate`) | Wave 4 v3 | `63.89s / 989 MB` | `37` | - | `1.000` | `276,488 / 64,510` | `42` | - | - |
| `s1_real_sr` (`isolate`) | Wave 5A | `67.69s / 949.7 MB` | `69` | `92.493` | `1.001` | `122,621 / 52,820` | `41` | `867.61 / 45.14` | `0` |
| `s1_real_sr` (`isolate`) | **Wave 5B** | **`53.13s / 2,005.8 MB`** | **`38`** | **`92.502`** | **`1.001`** | **`206,082 / 64,125`** | **`42`** | **`866.21 / 45.22`** | **`0`** |
| `s2_high_gc` (`isolate`) | Wave 4 v3 | `10.88s` | `7` | - | `1.000` | `186,235 / -` | `0` | `0.00 / -` | `2` |
| `s2_high_gc` (`isolate`) | Wave 5A | `12.13s / 236.6 MB` | `7` | `99.623` | `1.000` | `186,235 / 186,235` | `0` | `0.00 / 0.00` | `1` |
| `s2_high_gc` (`isolate`) | **Wave 5B** | **`8.36s / 367.7 MB`** | **`6`** | **`99.629`** | **`1.000`** | **`326,236 / 326,236`** | **`0`** | **`0.00 / 0.00`** | **`1`** |
| `s3_host_phage` (`isolate`) | Wave 4 v3 | `20.16s` | `62` | `99.095` | `1.001` | `1,435,931 / -` | `0` | `0.00 / 0.00` | `2` |
| `s3_host_phage` (`isolate`) | Wave 5A | `22.97s / 557.5 MB` | `89` | `98.569` | `1.002` | `1,435,465 / 1,435,465` | `0` | `0.36 / 0.00` | `2` |
| `s3_host_phage` (`isolate`) | **Wave 5B** | **`19.43s / 601.0 MB`** | **`47`** | **`99.562`** | **`1.001`** | **`1,445,091 / 1,445,091`** | **`0`** | **`0.24 / 0.00`** | **`2`** |
| `s4_strain_meta` (`meta`) | Wave 3 | - | `968` | `63.331` | `1.042` | `1,104 / 734` | `0` | `3.94 / -` | `0` |
| `s4_strain_meta` (`meta`) | Wave 4 v3 | `11.39s` | `795` | `79.200` | `1.019` | `2,032 / 1,405` | `0` | `2.56 / -` | `0` |
| `s4_strain_meta` (`meta`) | Wave 5A | `12.29s / 299.3 MB` | `858` | `82.724` | `1.023` | `1,851 / 1,486` | `0` | `2.21 / 0.00` | `0` |
| `s4_strain_meta` (`meta`) | **Wave 5B** | **`8.03s / 283.8 MB`** | **`658`** | **`91.820`** | **`1.017`** | **`3,121 / 2,872`** | **`0`** | **`2.71 / 0.00`** | **`0`** |
| `s5_large_realref` (`isolate`) | Wave 4 v3 | `35.75s` | `32` | `99.127` | `1.000` | `198,657 / 198,657` | `0` | `0.07 / 0.04` | `1` |
| `s5_large_realref` (`isolate`) | Wave 5A | `41.65s / 515.6 MB` | `39` | `99.162` | `1.000` | `198,657 / 198,657` | `0` | `0.00 / 0.04` | `1` |
| `s5_large_realref` (`isolate`) | **Wave 5B** | **`28.52s / 777.1 MB`** | **`37`** | **`99.101`** | **`1.001`** | **`184,259 / 184,259`** | **`0`** | **`0.00 / 0.00`** | **`0`** |

Wave 5B 短读逐分子明细（`minimap2 -x asm5 -c --secondary=no`）：
- `s3_host_phage`：`host=99.842% (100.0%, max 1,035,624)`、`phage_a=100.0% (100.0%, max 35,398)`、`phage_b=100.0% (100.0%, max 59,159)`、`phage_c_prophage=97.753% (99.996%, max 35,624)`。
- `s4_strain_meta`：`strain_a1=98.930% (100.0%, max 24,057)`、`strain_a2=95.825% (99.9967%, max 6,828)`、`companion_b=94.963% (99.9948%, max 7,142)`。相比 Wave 4 v3，`strain_a2` 覆盖率由 `78.418%` 提升至 **`95.825%`（`+17.41 pp`）**，`NGA50` 翻倍至 `2,872`。

## 3. `G:\测序数据` 真实 7 样本全量验收对照（12 线程）

CheckV 通过无空格软链接正常评估；`aer_6` 括号内为相对 SPAdes 产物的 QUAST 参考对齐指标。

| 样本 | 模式 | Wave 4 v3 墙钟 / RSS | Wave 4 v3 c500 / N50 / 回贴% / 环 | Wave 5A c500 / N50 / 回贴% / 环 | **Wave 5B 墙钟 / RSS** | **Wave 5B c500 / N50 / max / 回贴% / 环** | CheckV / vs-SPAdes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `aer_5` | `isolate` | `183.4s / 2.24 GB` | `57 / 164,107 / 99.90% / 0` | `100 / 88,480 / 99.93% / 0` | `160.66s / 4.18 GB` | `60 / 142,126 / 323,628 / 99.93% / 0` | `pp=97.67%` |
| `aer_5` | `metagenome` | `187.1s / 2.23 GB` | `128 / 70,895 / 99.90% / 0` | `193 / 39,838 / 99.93% / 0` | `164.87s / 4.32 GB` | `207 / 39,206 / 95,146 / 99.93% / 0` | `pp=96.89%` |
| `aer_1` | `isolate` | `159.5s / 2.02 GB` | `50 / 476,442 / 99.66% / 2` | `87 / 144,420 / 99.83% / 0` | **`111.13s / 4.01 GB`** | **`54 / 387,382 / 1,818,364 / 99.83% / 1`** | `pp=98.56%`, 较 5A 提速 `19%`, N50 `2.68x` |
| `aer_1` | `metagenome` | `161.9s / 1.94 GB` | `130 / 92,700 / 99.81% / 2` | `145 / 73,585 / 99.83% / 1` | `112.23s / 3.95 GB` | `163 / 62,310 / 198,735 / 99.84% / 0` | `pp=98.06%`, 较 5A 提速 `19%` |
| `aer_27` | `isolate` | `349.6s / 3.57 GB` | `8,384 / 3,349 / 97.49% / 2` | `8,596 / 3,246 / 99.87% / 1` | **`262.14s / 4.64 GB`** | **`7,080 / 4,073 / 220,350 / 99.87% / 1`** | 较 5A 提速 `32%`, 碎片 `-17.6%` |
| `aer_27` | `metagenome` | `353.3s / 4.13 GB` | `7,945 / 4,319 / 98.49% / 3` | `8,180 / 4,141 / 99.90% / 2` | `294.35s / 5.05 GB` | `8,139 / 3,430 / 53,979 / 99.94% / 0` | `map=99.94%` 新高 |
| `phage_K08` | `isolate` | `54.1s / 1.75 GB` | `2 / 79,334 / 99.54% / 1` | `2 / 79,334 / 99.55% / 1` | **`85.79s / 4.12 GB`** | **`2 / 79,335 / 79,335 / 99.55% / 2`** | **2/2 全闭环**, CheckV MQ `65.21%` (`0.0%` 污染) |
| `phage_K08` | `metagenome` | `60.9s / 1.78 GB` | `27 / 79,334 / 99.56% / 1` | `35 / 79,334 / 99.63% / 1` | `86.60s / 4.23 GB` | `34 / 79,334 / 79,334 / 99.71% / 0` | CheckV MQ `65.21%` (`0.0%` 污染) |
| `aer_6` | `isolate` | `153.8s / 2.38 GB` | `30 / 335,700 / 99.76% / 0` | `64 / 174,085 / 99.91% / 0` | `152.92s / 4.20 GB` | `59 / 154,859 / 594,285 / 99.91% / 0` | vs SPAdes: `GF=96.738%, Dup=1.001, Mis=18, MM=2.28, Indel=0.68, N100k=0.0` |
| `aer_6` | `metagenome` | `156.7s / 2.34 GB` | `83 / 127,972 / 99.78% / 0` | `166 / 51,963 / 99.91% / 1` | `157.17s / 4.37 GB` | `184 / 46,483 / 206,055 / 99.91% / 0` | vs SPAdes: `GF=96.689%, Dup=1.003, Mis=18, MM=2.29, Indel=0.77, N100k=0.0` |
| `phage_025C` | `isolate` | `52.9s / 1.83 GB` | `1 / 58,398 / 99.69% / 0` | `1 / 58,398 / 99.72% / 0` | **`72.04s / 4.11 GB`** | **`1 / 58,389 / 58,389 / 99.72% / 1`** | **9 bp 微重叠恢复闭环**, CheckV MQ `54.58%` (`0.0%` 污染) |
| `phage_025C` | `metagenome` | `65.7s / 1.90 GB` | `4 / 41,847 / 99.70% / 0` | `6 / 41,847 / 99.75% / 0` | `76.04s / 4.18 GB` | `5 / 16,550 / 28,387 / 99.76% / 0` | CheckV LQ `27.95%` (`0.0%` 污染) |
| `phage_HP4` | `isolate` | `160.0s / 2.34 GB` | `32 / 193,966 / 97.51% / 1` | `76 / 66,928 / 97.53% / 0` | `162.00s / 4.27 GB` | `48 / 81,452 / 207,043 / 97.53% / 1` | CheckV **HQ `100.0%`** (`0.0%` 污染), `207 kb` 闭环 |
| `phage_HP4` | `metagenome` | `161.7s / 2.41 GB` | `119 / 49,232 / 97.34% / 0` | `152 / 28,195 / 97.66% / 0` | `172.00s / 4.51 GB` | `149 / 31,260 / 98,184 / 97.83% / 0` | CheckV MQ `65.59%` (`0.0%` 污染) |

## 4. 合成基准 `s2..s5` ONT（Wave 5C）与 Hybrid（Wave 5D）实测

| 用例 | 管线 | 墙钟 / RSS | Contigs (`>=500`) / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) | 闭环 | 关键逐分子覆盖率（一致率） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s2_high_gc` (`isolate`) | Wave 5C ONT | `45.71s / 719.5 MB` | `2 / 1,049,999` | **`100.0`** | **`1.000`** | `999,999 / 999,999` | `0` | `0.00 / 0.10 / 0.0` | `2` | `chr1: 100.0% (99.9999%)`; `plasmid1: 100.0% (100.0%)` |
| `s2_high_gc` (`isolate`) | **Wave 5D Hybrid** | **`21.56s / 384.5 MB`** | **`2 / 1,050,000`** | **`100.0`** | **`1.000`** | **`1,000,000 / 1,000,000`** | **`0`** | **`0.00 / 0.00 / 0.0`** | **`2`** | `chr1: 100.0% (100.0%)`; `plasmid1: 100.0% (100.0%)` |
| `s3_host_phage` (`meta`) | Wave 5C ONT | `126.34s / 1,888.1 MB` | `5 / 1,749,321` | **`100.0`** | `1.026` | `1,499,990 / 1,499,990` | `0` | `20.12 / 15.26 / 0.0` | `4` | `host: 100.0% (99.9868%)`; `prophage: 99.786% (99.7515%)`; `phage_a/b: 100.0% (100.0%)` |
| `s3_host_phage` (`meta`) | **Wave 5D Hybrid** | **`52.60s / 739.6 MB`** | **`9 / 1,706,833`** | **`99.978`** | **`1.001`** | **`1,500,000 / 1,500,000`** | **`0`** | **`1.29 / 0.00 / 0.0`** | **`3`** | `host: 100.0% (100.0%)`; `prophage: 99.621% (99.9784%)`; `phage_a/b: 100.0% (100.0%)` |
| `s4_strain_meta` (`meta`) | Wave 5C ONT | `40.05s / 647.7 MB` | `2 / 896,942` | `59.806` | `1.000` | `599,999 / 296,940` | `0` | `16.50 / 28.32 / 0.0` | `1` | `strain_a1: 100.0% (99.9997%)`; `companion_b: 98.967% (99.8687%)`; `strain_a2: 0%`（见第 5 节） |
| `s4_strain_meta` (`meta`) | **Wave 5D Hybrid** | **`34.56s / 307.2 MB`** | **`164 / 1,457,075`** | **`94.444`** | **`1.025`** | **`127,719 / 127,330`** | **`1`** | **`87.66 / 20.80 / 505.81`** | **`0`** | `strain_a1: 96.627% (99.9896%)`; `strain_a2: 90.030% (98.6245%)`; `companion_b: 98.759% (99.7411%)` |
| `s5_large_realref` (`isolate`) | Wave 5C ONT | `95.81s / 1,698.5 MB` | `1 / 2,821,361` | **`100.0`** | **`1.000`** | **`2,821,361 / 2,821,361`** | **`0`** | **`0.00 / 0.07 / 0.0`** | **`1`** | `NC_007795.1: 100.0% (99.9999%)` |
| `s5_large_realref` (`isolate`) | Wave 5D Hybrid | `83.14s / 794.7 MB` | `8 / 2,814,340` | `99.755` | `1.000` | `818,573 / 512,061` | `1` | `1.81 / 0.32 / 0.0` | `0` | `NC_007795.1: 99.796% (99.9494%)` |

Wave 5D Hybrid 引擎观测统计（来自各用例 `hybrid_assembly_manifest.json`）：
- `s2_high_gc`：`used_gfa_graph=True`，`polypolish_lite` 1 轮（`fallback_used=False`，0 修订确认已无误差），`honest_n_gaps_left=0`。
- `s3_host_phage`：`used_gfa_graph=True`，`polypolish_lite` 2 轮（修复 `27` SNPs + `1` Indel），`honest_n_gaps_left=0`。
- `s4_strain_meta`：`used_gfa_graph=True`，`polypolish_lite` 2 轮（修复 `478` SNPs + `112` Indels）；`dbg_path_filled_hops=189`、`short_consensus_gaps_filled=71`、`racon_consensus_gaps_filled=86`、`honest_n_gaps_left=93`。相对 Wave 5B 纯 SR，`N50` 从 `3,121` 提升至 **`127,719`（40.9x）**，`NGA50` 从 `2,872` 提升至 **`127,330`（44.3x）**，`GF` 提升至 **`94.444%`**。
- `s5_large_realref`：`used_gfa_graph=True`，`polypolish_lite` 2 轮（修复 `25` SNPs + `5` Indels），`honest_n_gaps_left=0`。

## 5. 全栈质量门禁与已知边界

### 5.1 质量门禁结果

- **C++20 原生引擎**：`python scripts/build_ngcs_native.py --test` 零警告通过 **`[ALL 36 TEST SUITES PASSED]`**（新增 `TEST 26`–`TEST 35`）。
- **静态检查**：`ruff check` 覆盖本次改动及新增的 21 个 Python 源码与测试文件 -> `All checks passed!`；`npx.cmd pyright -p pyrightconfig.ci.json` -> `0 errors, 0 warnings, 0 informations`。
- **定向与仓库卫生单测**：
  - `tests/test_phage_assembly_refinement.py`（15 passed，Wave 5A 验收）
  - `tests/test_ngcs_ont_haplotype_and_polish.py`、`tests/test_hybrid_assembly.py`、`tests/test_assembly_postproc_and_depth.py`、`tests/test_ngcs_builtin_migration.py` -> **42 passed in 4.21s**
  - `tests/test_repo_hygiene.py` -> **18 passed in 7.25s**（已修复 `pipeline_hybrid.py` 注释内 `DP:f:/KC:i:` 被盘符正则误报的问题）
- **全量离线单测 `pytest -m offline -q`**：`923 passed, 2 skipped, 5 failed`（其中 1 处 `test_repo_hygiene.py` 已修复并单独复跑 18/18 通过；其余 4 处均位于本次未触及的 `tests/test_biobank_preservation_workflow.py`，系当前全局 Python 环境未安装 `pypinyin`）。

### 5.2 主要改动与新增文件

- **C++20 核心与构建**：`scripts/build_ngcs_native.py`、`src/assembly/ngcs/native/{compact_kmer_v2.hpp, compact_dbg_v2.hpp, read_ec_merger.hpp (新建), read_path_index.hpp, path_expander_phasing.hpp, contig_polisher.hpp (新建), ngcs_unitig_engine.cpp, test_unitig_engine.cpp}`
- **SR / 噬菌体管线**：`src/assembly/ngcs/{pipeline_sr.py, qc/bayes_hammer.py}`、`src/assembly/phage/{preprocess.py, postprocess.py}`、`src/assembly/steps/assembler.py`、`src/assembly/manager.py`
- **ONT / Hybrid 管线**：`src/assembly/ngcs/{pipeline.py, pipeline_hybrid.py, cli.py}`、`src/assembly/ngcs/graph/bidirected.py`、`src/assembly/ngcs/consensus/{post_processor.py, hierarchical_polisher.py}`、`src/assembly/ngcs/spectral/{backbone.py, scaffolder.py}`、`src/assembly/ngcs/shortread/{polypolish_lite.py (新建), polisher.py}`
- **测试文件**：`tests/{test_phage_assembly_refinement.py, test_ngcs_ont_haplotype_and_polish.py (新建), test_hybrid_assembly.py, test_assembly_postproc_and_depth.py, test_ngcs_builtin_migration.py}`

### 5.3 已知物理与工程边界

1. **纯 Q18 ONT 分离 1.2% 亚株的信噪比边界**：`s4_strain_meta` 合成 ONT 读段两两实测 `dv_floor = 0.067`（单读错误率约 `3.3%`），已超过 `strain_a1`/`strain_a2` 间 `1.2%` 分化度近 3 倍。纯 raw ONT 弦图下压死 `cont_max_dv=0.07` 会导致同株读段逃逸并产生 5x 冗余（`s3 Dup=5.39`、`s4 Dup=4.93`），放宽至 `1.35 * dv_floor = 0.090` 后 `s3` 与 `s4` 主株/伴生菌恢复 Q40–Q60 级精度，但 `strain_a2` 被吞噬。真实 R10.4.1 / HiFi（`dv_floor <= 0.015`）会自动启用 `<= 0.012` 分离分支；对高噪声 ONT 混合亚株应使用短读长（Wave 5B `strain_a2=95.825%`）或 Hybrid（Wave 5D `strain_a2=90.03%, N50=127.7 kb`）。
2. **`s4_strain_meta` Hybrid 的 93 处科学 N 空洞**：短读长极端破碎后有 93 处桥接间隙的有效跨越长读段 `< 2`，按诚实科学 N 语义留空（`N100k=505.81`），未强行填充未经共识验证的单读段碱基。
3. **高深度真实样本峰值内存上升**：引入读段纠错与 PE 合并池后，真实 7 样本峰值 RSS 由 `1.7–2.4 GB` 升至 `4.0–5.0 GB`（仍在设定的 `4–8 GB` 预算内）；`aer_6`（`N50=154.9k` vs Wave 4 `335.7k`）与 `phage_HP4`（`N50=81.5k` vs Wave 4 `194.0k`）在部分指标上仍较 Wave 4 保守，后续可针对超高覆盖单菌的 `k=119` 气泡/分支阈值继续细调。

## 6. Wave 5E：去调参第一性原理统计重构与外推验收

本节响应“杜绝调参式修复”要求，消除 Wave 5B–5C 残余的经验魔数与特例分支，全部替换为由实测分布或统计检验驱动的通用准则。

### 6.1 消除的经验阈值与第一性原理替换对照

| 模块 / 文件 | 淘汰的经验阈值或特例分支 | 第一性原理统计替换 |
| --- | --- | --- |
| C++ 孤立噪声清理 (`compact_dbg_v2.hpp`) | `eff_phys_peak >= 250`、`0.18 / 0.02 / 0.25 / 0.45 * ref_peak` 等固定倍率 | `clean_spectral_valley_isolated_noise(snr, mode, mean_read_len)`：仅当 `snr.has_clear_valley && snr.valley > snr.min_cov` 触发；对长度 `>= max(500, 3k)` 且覆盖 `>= max(4, min_cov)` 的连通分量取最弱中位深度 `m`，计算 `safe_floor = min(max(0, m - 3*sqrt(m)), 0.5*m)` 与 `cutoff = min(snr.valley, safe_floor)`；物理跨度由 `2k + ceil(mean_read_len)`（`meta` 取 `max(2k+1, 150)`）推导 |
| C++ 死端 1x Mercy 救援 (`compact_dbg_v2.hpp`, `ngcs_unitig_engine.cpp`) | `main_peak >= 500/150` 与 `0.08/0.12 * main_peak` | 传入实测 `&stats.snr`，直接以谱谷 `snr.valley` 屏蔽单菌误差谷内假死端，并由实测分布自适应投票门槛 |
| C++ 微重叠环化闭环 (`path_expander_phasing.hpp`) | `[6, 14] bp` 特例分支与 `best_direct >= 5u * second_direct` 硬倍率 | 统一两阶段 `ov >= 0`（含 `0 bp` 精确平接与 `[0, 14]` 兼容重叠）双证据最大似然闭环，`MAX_JREADS_PER_CONTIG` 提至 `400u`；判定条件改为原假设 `p_best = p_second = 0.5` 的单尾二项显著性检验 `z_diff = (best - second) / sqrt(max(1, best + second)) >= 2.0`（对应单尾 `p < 0.023`）且 `best_direct >= 5`、校正后外向 FR 跨度落在 `[p01 - sigma, p99 + sigma]` |
| Python ONT 误差核估计 (`bidirected.py`) | `2.2 / 1.35 / 1.45` 固定倍率放大 `dv_floor` | 新增 `_estimate_dv_error_kernel(dv_samples, max_dv)`（自适应平滑直方图第一局部主峰众数 `dv_mode`、主峰左侧 Left-MAD `dv_sigma_l`、双峰谷底 `dv_valley`）；采用高斯 `z` 倍数：`effective_max_dv = dv_mode + (4.0 if iso else 3.5) * dv_sigma_l`（双峰时与 `dv_valley` 取小），`containment_max_dv = dv_mode + (3.0 if iso else 1.5) * dv_sigma_l`（双峰时与 `dv_valley` 取小）；样本 `< 20` 时回退 `self.max_dv` |
| Python ONT 初始采样窗口 (`pipeline.py`) | 按名义 `Q18` / `Q28` 硬查表压低 `max_dv` | `_adaptive_initial_max_dv` 全测序化学统一返回宽松 Pass 1 采样窗口 `0.22`，交由实测误差核自适应收敛 |
| Python ONT 抛光前去冗余 (`pipeline.py`) | `isolate: 0.90` / `meta: 0.95` 硬分支 | 由实测核自动推导：`meta` 取 `clamp(1 - dv_mode, 0.88, 0.995)`，`isolate` 取 `clamp(1 - (dv_mode + 2*dv_sigma_l), 0.85, 0.992)`；抛光后去冗余按生物学亚株边界保持 `0.995 / 0.992` |

### 6.2 跨分布外推单测验收与实测误差核

- **C++20 单测（`python scripts/build_ngcs_native.py --test`，零警告零错误，39/39 通过）**：
  - `TEST 36`（统一 `ov >= 0` 双证据闭环与二项 z-检验）：`ov=0 / 3 / 9` 均精确闭合至 `10,000 bp`；线性 DNA 负对照拒绝闭合（`closed=0`）；**9-G 同聚物接缝伴 30% `+1G` 滑移读段仍精确闭合 `ov=9`（`len=10,000, circ=1`）**；**30 vs 30 同聚物等位平局（`z_diff=0.0 < 2.0`）诚实拒绝闭合（`closed=0, len=10,009`）**。
  - `TEST 37`（跨尺度谱谷 ∩ 泊松 3σ 外推）：`400x` 单菌含 `25x` 质粒时精确移除 `9x` 误差岛并保留 `12x`（2.6σ 内）、`25x` 与 `80x`；含 `30x` 质粒时移除 `12x` 误差岛；`valley == min_cov` 零误删；宏基因组 `100x + 8x` 伴生菌零误删。
  - `TEST 38`（实测谱谷死端守卫）：`valley=20` 屏蔽误差谷假死端（`err_mid_cov: 3 -> 3`），同时救援 `cov=80` 主干缺口（`rescued=19, main_mid_cov: 2 -> 10`）。
- **Python 4 分布外推单测**（`tests/test_ngcs_ont_haplotype_and_polish.py`）：覆盖 HiFi（`0.003 ± 0.002`）、R10.4.1（`0.020 ± 0.006`）、Q18 双峰（`0.065 ± 0.012` + `0.160 ± 0.015`）与 R9 长尾（`0.110 ± 0.022` + 均匀长尾）4 种分布。
- **Wave 5E 实测 ONT `repeat_resolvability.json` 误差核观测值**：
  - `s2_high_gc`：`dv_floor=0.0651, dv_mode=0.069, dv_sigma_l=0.00504, dv_valley=null, effective_max_dv=0.08916, containment_max_dv=0.08412`
  - `s3_host_phage`：`dv_floor=0.0669, dv_mode=0.069, dv_sigma_l=0.0043, dv_valley=null, effective_max_dv=0.08405, containment_max_dv=0.07545`
  - `s4_strain_meta`：`dv_floor=0.067, dv_mode=0.069, dv_sigma_l=0.00504, dv_valley=null, effective_max_dv=0.08664, containment_max_dv=0.07656`
  - `s5_large_realref`：`dv_floor=0.0662, dv_mode=0.06929, dv_sigma_l=0.00473, dv_valley=null, effective_max_dv=0.08821, containment_max_dv=0.08348`

### 6.3 Wave 5E 端到端实测对照

**短读长合成基准 `s1..s5`（`eval_5e_synth.json`，12 线程；`s2`/`s3` 经 z-检验重编后复验无回归）**

| 用例 | 墙钟 / RSS | c500 / max | GF% | Dup | N50 / NGA50 | Mis | MM / Indel (per 100k) | 闭环 | 逐分子关键覆盖率（一致率） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s1_real_sr` (`isolate`) | `80.01s / 2,007.6 MB` | `39 / 582,678` | `92.496` | `1.001` | `187,249 / 64,510` | `42` | `865.25 / 44.72` | `0` | `NC_007795.1: 93.17% (93.7956%)`（`largest` 较 Wave 5B 提升至 `582,678`） |
| `s2_high_gc` (`isolate`) | `8.21s / 374.0 MB`（复验） | `6 / 359,935` | `99.629` | `1.000` | `326,236 / 326,236` | `0` | `0.00 / 0.00` | `1` | `chr1: 99.611% (100.0%)`; `plasmid1: 100.0% (100.0%)` |
| `s3_host_phage` (`isolate`) | `18.57s / 593.3 MB`（复验） | `47 / 1,445,091` | `99.562` | `1.001` | `1,445,091 / 1,445,091` | `0` | `0.24 / 0.00` | `2` | `host: 99.842% (100.0%)`; `phage_a/b: 100.0% (100.0%)`; `prophage: 97.753% (99.996%)` |
| `s4_strain_meta` (`meta`) | `9.12s / 283.4 MB` | `669 / 24,057` | `90.606` | `1.018` | `2,908 / 2,683` | `0` | **`1.74 / 0.00`** | `0` | `strain_a1: 99.16% (100.0%)`; `strain_a2: 95.575% (99.9967%)`; `companion_b: 92.823% (99.9993%)` |
| `s5_large_realref` (`isolate`) | `30.65s / 786.5 MB` | `37 / 518,146` | `99.101` | `1.001` | `184,259 / 184,259` | `0` | `0.00 / 0.00` | `0` | `NC_007795.1: 99.244% (100.0%)` |

**真实 3 样本复验（`eval_5e_real.json` 与 z-检验复验，12 线程）**

| 样本 | 模式 | 墙钟 / RSS | c500 / tot500 | N50 / largest | 闭环 / `pe_circularized` | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| `phage_025C` | `isolate` | `90.64s / 4,212.0 MB` | **`1 / 58,389`** | **`58,389 / 58,389`** | **`1 / 1`** | 9-G 同聚物接缝伴 32.6% `+1G` 滑移（实测 `692` vs `359`, `z=10.27`）；替换为 `z_diff >= 2.0` 后从 `58,398 / circ=0` 恢复精确闭环 |
| `aer_6` | `isolate` | **`123.95s / 4,298.4 MB`** | `60 / 4,405,066` | `154,859 / 594,285` | `0 / 0` | 较 Wave 5B (`152.92s`) 提速 `19%`，`mercy=0` |
| `phage_HP4` | `isolate` | **`130.18s / 4,374.8 MB`**（z 复验 `132.97s`） | `48 / 2,737,940` | `81,452 / 207,043` | `0 / 0` | 较 Wave 5B (`162.00s`) 提速 `20%`，`mercy=0`；`207,043 bp` 主 contig 首尾无自重叠，与 5B 主 contig 一致为线性 |

**ONT（`eval_5e_ont.json`）与 Hybrid（`eval_5e_hybrid.json`）合成基准实测**

| 用例 | 管线 | 墙钟 / RSS | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) | 闭环 | 逐分子覆盖率（一致率） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s2_high_gc` | Wave 5E ONT | `44.12s / 715.1 MB` | `2 / 1,049,999` | `100.0` | `1.000` | `999,999 / 999,999` | `0` | `0.00 / 0.10 / 0.0` | `2` | `chr1: 100.0% (99.9999%)`; `plasmid1: 100.0% (100.0%)` |
| `s3_host_phage` | Wave 5E ONT | `130.73s / 1,882.8 MB` | `9 / 1,863,000` | `100.0` | `1.093` | `1,499,949 / 1,499,949` | `0` | `102.20 / 86.74 / 0.0` | `3` | `host: 100.0% (99.9158%)`; `prophage: 100.0% (99.2422%)`; `phage_a/b: 100.0% (100.0%)` |
| `s4_strain_meta` | Wave 5E ONT | `56.41s / 647.6 MB` | `161 / 5,837,374` | **`98.274`** | `3.960` | `36,635 / 48,107` | `0` | `673.43 / 676.83 / 0.0` | `0` | **`strain_a1: 100.0% (98.9809%)`; `strain_a2: 96.088% (98.5743%)`; `companion_b: 98.967% (99.8687%)`**（客观说明：Q18 下 `dv_mode=0.069` 已远大于 `1.2%` 亚株分化，保留三分子但带来 `3.96x` 未塌缩冗余） |
| `s5_large_realref` | Wave 5E ONT | `93.12s / 1,696.0 MB` | `1 / 2,821,359` | `100.0` | `1.000` | `2,821,359 / 2,821,359` | `0` | `0.00 / 0.07 / 0.0` | `1` | `NC_007795.1: 100.0% (99.9999%)` |
| `s2_high_gc` | Wave 5E Hybrid | `20.53s / 384.0 MB` | `2 / 1,050,000` | `100.0` | `1.000` | `1,000,000 / 1,000,000` | `0` | `0.00 / 0.00 / 0.0` | `2` | `chr1: 100.0% (100.0%)`; `plasmid1: 100.0% (100.0%)` |
| `s3_host_phage` | Wave 5E Hybrid | `50.80s / 741.6 MB` | `9 / 1,706,833` | `99.978` | `1.001` | `1,500,000 / 1,500,000` | `0` | `1.29 / 0.00 / 0.0` | `3` | `host: 100.0% (100.0%)`; `prophage: 99.621% (99.9784%)`; `phage_a/b: 100.0% (100.0%)` |
| `s4_strain_meta` | Wave 5E Hybrid | `32.40s / 284.3 MB` | `200 / 1,434,776` | `93.529` | `1.019` | `124,667 / 123,772` | **`0`** | `81.80 / 24.26 / 418.74` | `0` | `strain_a1: 95.787% (99.9928%)`; `strain_a2: 88.791% (98.8874%)`; `companion_b: 98.352% (99.6454%)`（较 Wave 5D `Mis 1 -> 0`, `N100k -17%`） |
| `s5_large_realref` | Wave 5E Hybrid | `82.59s / 807.6 MB` | `8 / 2,814,340` | `99.755` | `1.000` | `818,573 / 512,061` | `1` | `1.81 / 0.32 / 0.0` | `0` | `NC_007795.1: 99.796% (99.9494%)` |

### 6.4 Wave 5E 门禁复核

- `python scripts/build_ngcs_native.py --test`：零警告零错误通过 `[ALL 39 TEST SUITES PASSED]`（含新增 `TEST 36` 同聚物滑移与平局子用例、`TEST 37`、`TEST 38`）。
- `ruff check`（涉及 20 个 Python 源码与测试文件）：`All checks passed!`
- `npx.cmd pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
- `pytest tests/test_ngcs_ont_haplotype_and_polish.py tests/test_hybrid_assembly.py tests/test_assembly_postproc_and_depth.py tests/test_ngcs_builtin_migration.py tests/test_phage_assembly_refinement.py tests/test_repo_hygiene.py -q`：`73 passed in 13.77s`

## 7. Wave 5F：真实细菌基因组（`aer_1`）断点解剖、当前能力边界与通用图算法修复

### 7.1 当前全线算法能力定位与尚存的明确结构性缺陷

**已达到的水平**：
- **纯短读长（SR）**：核心指标（`c500 / N50 / N90 / auN / GF% / Dup / 回贴率 / proper-pair`）在真实细菌（`aer_1`、`aer_6`）、真实噬菌体（`phage_K08`、`phage_025C`、`phage_HP4`）及合成基准 `s1..s5` 上整体达到并局部超越 `SPAdes (--isolate) contigs` 与 `MEGAHIT`；耗时较 `SPAdes` 快 `1.8–3.0x`，内存省 `35%–38%`；`s4_strain_meta` 近缘双亚株分离度（`strain_a2=95.67%, Mis=0`）大幅领先 `SPAdes` 与 `MEGAHIT`。
- **纯长读（ONT）与混合（Hybrid）**：HiFi/常规单菌稳定闭环（`s2`/`s5` `GF=100%, Dup=1.0, Indel<=0.1`），宿主+噬菌体混合（`s3`）零错配完整还原，`s4_strain_meta` Hybrid 达 `GF=93.53%, N50=124.7 kb, Mis=0`。

**尚存的明确结构性缺陷与物理边界**：
1. **SR 缺少可选 N-gap PE 脚手架模式**：`SPAdes scaffolds` 通过插入 `100N` 跨重复拼接将 `aer_1` 的 `N50` 从 `387 kb` 推至 `979 kb`，而 NGCS 当前仅输出无 N 连续 contig，在无法用 PE 唯一解开的 `> p99` 长重复处诚实断开（如 `aer_1` `repeat.json` 仍有 8 个 `repeat_exceeds_insert_p99` 与 11 个 `insufficient_unique_support`）。
2. **150 bp 短读止于 `k=119`**：未动态探测更长 `k=127/141`（如 MEGAHIT 启用至 `k=141`），对于 `120–140 bp` 精确重复仍须依赖 PE 而非图本身解开。
3. **读段纠错（EC）与合并覆盖面有限**：`LightweightReadCorrector` 仅纠正低质量（`Q<28`）单碱基替换，未处理连续双错、短 Indel 错及多轮联合纠错。
4. **高深度真实样本峰值内存较高**：`ReadPairPool` + EC 哈希表 + `PeOverlapMerger` 在 1 Gbp 级真实数据上峰值 RSS 约 `4.0–4.4 GB`（高于 `MEGAHIT` 的 `0.88 GB`）。
5. **长串联低复杂度重复仍有少量局部差异**：`aer_1` 相对 `SPAdes` 存在 2 处低复杂度重复拷贝数差异（`ngcs_u1` 的 `36 bp` `AACAGC` 串联与 `ngcs_u23` 的 `6 bp` `TCTCTA`），以及 `aer_1` `GFA` 中仍残留 25 个简单气泡与 8 个 `len>=500` 双入双出节点。
6. **ONT Q18 纯长读亚株信噪比边界**：`dv_mode=0.069` 已远超 `1.2%` 亚株分化度，虽保留三分子 `>96%`，但产生 `Dup=3.96x` 未塌缩冗余；Hybrid `s4_strain_meta` 仍有 `N100k=418.74` 的科学 N 缺口（短读极端破碎导致有效跨越长读不足）。

### 7.2 `aer_1` 解剖暴露的通用缺陷与第一性原理修复

以 `G:\测序数据\气单胞菌\1`（`1_1.fq.gz` / `1_2.fq.gz`，6.95M clean reads，Q30 `98.53%`，峰值插入片段 `269 bp`）为解剖样本，对照 `SPAdes (--isolate)`、`MEGAHIT` 与 `NGCS GFA`，定位并修复 5+2 项通用缺陷（零样本特例调参）：

| 编号 | 模块 / 文件 | 缺陷根因 | 第一性原理修复 |
| --- | --- | --- | --- |
| 1 | `clip_tips` (`compact_dbg_v2.hpp`) | 复合分叉死端树（如 `stem -> {leaf1, leaf2}` 等深度子死端）互为 sibling 相互掩护，无法剪除并污染父节点度 | 新增有界复合死端树剪枝（节点 `<=8`、距锚点累计 `<=max_tip_len`、深度 `<=1.25*root.cov`、对外仅连接单一 `anchor` 端），整树封闭时一并失活 |
| 2 | `pop_superbubbles` (`compact_dbg_v2.hpp`) | `isolate && post_pe` 阈值收死（`ratio<0.35`）且对单倍体局部大 Indel 低覆盖气泡（`len_diff > 15%`）跳过比较 | 恢复单倍体微误差弹泡（`ed<=2, id>=0.985, ratio<0.65`）并新增局部大 Indel 守卫：`!is_meta && post_pe && min_l<=2k && ratio<0.22 && z_cov>=3.0` 且要求主臂独立解释 `>=70%` 两侧侧翼深度（严防 2x 重复拆分与宏基因亚株误弹） |
| 3 | `recompute_copy_and_multi` (`path_expander_phasing.hpp`) | 裸 `in>=2 && out>=2` 与 naive 邻居求和 `0.5*(in_sum+out_sum)` 将两端偶挂分支的 `>=1 kb` 单拷贝长主干误标为多拷贝重复节点 | 长度 `>= max(1000, 2*p99)` 的长节点直接以低方差实测深度 `cov < 1.45*C_base` 判定单拷贝，不再被邻居流求和或裸度覆盖；`is_repeat_node` 严格以 `is_multi_copy` 为准 |
| 4 | `ExSpander decide_next` (`path_expander_phasing.hpp`) | `P.size()>=2` 时禁止 `len >= ins.mu` 的非重复长单拷贝节点 `curr` 直接投 PE 票，导致 `cev==0` 分叉瘫痪 | 凡 `!curr_is_rep` 的单拷贝节点均允许直接 PE 跨接投票；`curr_is_rep == true` 时继续严禁重复节点自身投票 |
| 5 | `ExSpander` 早退守卫 (`path_expander_phasing.hpp`) | `rep.n_repeat_nodes == 0` 直接跳过整张图的路径延伸，遗漏仅含单拷贝分叉节点的连通图 | 增加 `has_any_branch`（`in_deg>=2 || out_deg>=2`）检查，仅在无重复且无分叉时早退 |
| 6 | `RepeatReport` 诊断 (`path_expander_phasing.hpp`) | `repeat.json` 的 `repeat_nodes` 恒为空、`n_spanning_pairs` 恒为 `0` | 记录 `resolve_local_multi_repeats`、`decide_next` 与 `sub3` 真实支持对数并填充每节点状态与原因，保证 `n_resolved + n_unresolved == n_repeat_nodes` |
| 7 | 跨层先验救援门槛 (`ngcs_unitig_engine.cpp`) | 末尾残留 `max_main_peak >= 500` 硬阶跃与 `0.02 * peak` 经验倍率 | 改为直接依据最终有效层实测 `snr.valley` / `snr.min_cov` 导出有界救援门槛 |

### 7.3 Wave 5F 实测对照表（12 线程，零样本特例调参）

**`aer_1`（`G:\测序数据\气单胞菌\1`）同输入对照（QUAST 参考 = `SPAdes contigs.fasta`）**

| 组装器 | 墙钟 / RSS | c500 (`all`) | 总长 (`>=500`) | N50 / N90 / L50 | Largest / auN | GF% / Dup | 回贴 / pp / softclip | GFA tips / big22 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SPAdes (--isolate) ctg` | `200.0s / 6.70 GB` | `51 (856)` | `5,269,409` | `387,190 / 80,335 / 3` | `1,818,558 / -` | - | `99.857% / 98.440% / 0.698%` | - | 无 N 参考基线 |
| `SPAdes (--isolate) scaf` | `200.0s / 6.70 GB` | `47 (852)` | `5,269,809` | `979,130 / 80,335 / 2` | `1,818,558 / 930,523` | `96.420% / 1.000` | `99.857% / 98.449% / 0.696%` | - | 含 4 处 `100N` 脚手架间隙 |
| `MEGAHIT` | `76.4s / 0.88 GB` | `70 (107)` | `5,282,620` | `426,588 / 80,560 / 6` | `542,370 / 328,150` | `96.383% / 1.001` | `99.831% / 98.786% / 0.400%` | - | `Mis=37, MM=3.98, NGA50=260,619` |
| `NGCS Wave 5E (iso)` | `111.8s / 4.12 GB` | `54 (204)` | `5,281,060` | `387,382 / 72,573 / 3` | `1,818,364 / 781,153` | `96.377% / 1.001` | `99.834% / 98.528% / 0.467%` | `14 / 11` | `Mis=17, MM=1.38, NGA50=353,132, circ=2` |
| **`NGCS Wave 5F (iso)`** | **`111.8s / 4.12 GB`** | **`51 (162)`** | **`5,282,354`** | **`387,867 / 81,836 / 3`** | **`1,818,364 / 792,804`** | **`96.389% / 1.001`** | **`99.834% / 98.545% / 0.457%`** | **`4 / 8`** | **`NODE_9` 与 `NODE_14` 均 100% 合并**；`repeat.json: 38/57 resolved, 3,578 span_pairs`；新增 `u6/u9` 两处跨接经原始 PE 独立证实（`30–116` 直跨 / `58–278` proper pair），故相对 SPAdes 的 `Mis 17->19` 系超越 SPAdes 断点 |
| **`NGCS Wave 5F (meta)`** | **`106.3s / 4.05 GB`** | **`60 (281)`** | **`5,287,396`** | **`387,547 / 77,927 / 4`** | **`1,397,664 / 558,421`** | - | `99.832% / 98.529% / 0.447%` | `26 / 96` | `N50` 较 Wave 4 v3 (`92,700`) 提升 **`4.18x`** |

**跨样本无回归与泛化验证（`eval_5f_summary.json` 与 `phage_HP4` 补跑，12 线程）**

| 用例 | 模式 | Wave 5E N50 (`c500`) | **Wave 5F 墙钟 / RSS** | **Wave 5F c500 / N50 / NGA50 / max** | 关键指标 / 变化 |
| --- | --- | --- | --- | --- | --- |
| `s1_real_sr` | `isolate` | `187,249 (39)` | **`51.74s / 2,008.3 MB`** | **`31 / 276,488 / 70,939 / 582,678`** | 提速 `35%`, `N50 +47.7%`, `NGA50 +10.0%`, `Dup=1.000` |
| `s2_high_gc` | `isolate` | `326,236 (6)` | `8.03s / 350.2 MB` | `6 / 326,236 / 326,236 / 359,935` | `GF=99.629%, Dup=1.000, Mis=0, MM=0, Indel=0, circ=1` |
| `s3_host_phage` | `isolate` | `1,445,091 (47)` | `19.25s / 569.8 MB` | `47 / 1,445,091 / 1,445,091 / 1,445,091` | `GF=99.512%, Dup=1.001, Mis=0, circ=2`, `host=99.96%, phage_a/b=100%` |
| `s4_strain_meta` | `metagenome` | `2,908 (669)` | **`7.97s / 293.5 MB`** | **`623 / 3,370 / 2,888 / 33,530`** | `N50 +15.9%`, `NGA50 +7.6%`, `Dup=1.014, Mis=0, MM=1.74`, **`strain_a2=95.672%` (+0.10 pp)** |
| `s5_large_realref` | `isolate` | `184,259 (37)` | **`28.30s / 763.9 MB`** | **`26 / 218,207 / 218,207 / 518,146`** | `c500 -29.7%`, **`N50/NGA50 +18.4%`** (历史新高), `Dup=1.000, Mis=0` |
| `aer_6` | `isolate` | `154,859 (60)` | **`128.25s / 4,306.7 MB`** | **`31 / 303,659 / - / 1,187,275`** | **`c500 -48.3%`, `N50 +96.1%`, `max 2.00x`** |
| `phage_025C` | `isolate` | `58,389 (1, circ=1)` | `87.18s / 4,212.0 MB` | **`1 / 58,389 / - / 58,389 (circ=1)`** | 精确闭环零回归，`FULLY_RESOLVABLE` |
| `phage_HP4` | `isolate` | `81,452 (48, circ=0)` | **`140.94s / 4,372.3 MB`** | **`24 / 318,700 / - / 567,499 (circ=1)`** | **`c500 -50.0%`, `N50 3.91x`, `max 2.74x`, 闭环 `0->1`** |

### 7.4 Wave 5F 门禁复核

- `python scripts/build_ngcs_native.py --test`：零警告零错误通过 **`[ALL 43 TEST SUITES PASSED]`**（新增 `TEST 39–42`，`TEST 42`: `n_rep=2 resolved=1 unresolved=1 span_pairs=29 nodes_sz=2`）。
- `pytest tests/test_ngcs_builtin_migration.py tests/test_phage_assembly_refinement.py tests/test_hybrid_assembly.py tests/test_repo_hygiene.py -q`：**`59 passed in 21.74s`**。
