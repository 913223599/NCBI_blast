# NGCS v4 Wave 8A 短读长性能反超、复合重复图论与统计检验升级报告

本报告记录 Wave 8A（短读长 C++20 引擎优先升级）的根因定位、算法与并发改造、TDD 单测与跨样本 12 线程实测对标结果。所有改动遵循「严禁调参修复」约束，全部基于数据结构、并发架构、图论不变量与严格统计检验推导。

---

## 1. 改动总览

### 1.1 性能与内存优化（根治 Wave 7 真实样本变慢根因）

1. **根治 `ReadPairPool` 2-bit `is_n_pos_2bit()` 二分查找灾难**：
   - 真实样本含 `N` 碱基（`aer_1` 0.161%、`aer_6` 0.173%、`phage_025C` 2.264%、`phage_HP4` 0.187%），Wave 7 压缩为 2-bit 后对每一次正常 ACGT 碱基读取均执行 `std::binary_search(n_positions)`，触发上百亿次随机跳转。
   - 新增每槽 1-bit `slot_has_n_bits` 位图（4-bit 与 2-bit 模式均同步维护）、尾部 8 字节零哨兵填充、`slot_n_range`、`encode_kmer_2bit`（单字 8 字节 `memcpy` 直出 `<=29-mer` 2-bit 编码）与 `for_each_base_in_slot` 零解码高速遍历；`decode_slot_into` 升级为 1 KB `BYTE_2BIT_TO_4CHAR_LUT` 批量映射 4 字符并事后覆写 `'N'`。
2. **`CanonicalKmerTable` 6 阶建图与提取优化**：
   - `KmerCodec<uint256_kmer>` / `KmerCodec<uint512_kmer>` 的 `shift_right` 预计算 `top_bit_shift` 与 `top_sel`，改为无动态下标写入的纯位运算，消除寄存器栈 spill；补齐四个特化的 `first_base_k1`。
   - `bloom_seen_before` 改为 relaxed load 先行的 Test-and-Test-and-Set（消除高深度 `lock or` 缓存行乒乓）；`bloom_word_mask_of` 消除 `while` 分支。
   - 线程局部桶改为 `HashedKmer{key, h, delta}`，临界区刷桶提前 4 步 `prefetch_write_t1` 并复用预计算哈希（`add_sat_init_capped_with_hash` / `add_sat_capped_with_hash`）。
   - `ingest_pool` 与 `ingest_merged_pool` 接入线程局部 4096 槽直连写合并缓存 `LcSlot`（前 8192 次命中率 `< 3%` 自动 flush 旁路；Bloom 开启时 `init_val = min(COUNT_MASK, 1 + delta)`，计数与逐次入桶严格数学恒等）。
   - `extract_compacted_unitigs`：Phase 1 预计算 `ck_rc` 砍掉 87.5% `rev_comp` 并用非原子读；`is_palindrome_k1` 增加 O(1) 首尾碱基快速预检；Phase 2 缓存 `uint32_t*` 槽位指针供 `claim_edges` 免二次查表；Phase 3 并行收集未访问残余节点。
3. **后续阶 `Bloom Filter` 泊松分块精确比特预算缩放**：
   - `TierStats` 新增 `distinct_kmers = unique_canon_kmers + (hist.bins[1] > 0 ? hist.bins[1] : approx_1x_filtered_total())`。
   - 后续阶按单字 3-bit 泊松分块 Bloom 精确预算公式（目标假阳性率 $\epsilon = 0.02$、安全系数 $S = 1.25$，得 `13.6 bits/elem`，含跨阶窗口因子 $\gamma$ 与 `k >= 77` 合并池增量）动态缩放到 `[256 KB, 512 MB]`；允许 `est_unique_hint > 0` 时 `effective_init` 下探至 `256`。
4. **并行读池 I/O 与压缩（R2 精修）**：
   - `FastqFileReader` 设置 `gzbuffer(gz_, 1 MiB)`；`ReadPairPool::try_load` 在双端 `threads >= 2` 时启用 R1/R2 2-线程并行解压与 4-bit 编码；`shrink_to_2bit_after_ec` 改为按 4-base 对齐字节边界多线程并行压缩。
5. **`GraphSeedIndex` 64 分片并行化与 `ReadPathStore` 增量局部重映射**：
   - `GraphSeedIndex` 升级为 64 分片 `meta_parts` / `posting_parts`，`CHUNK_BP = 65536` 切片负载均衡，Pass 1 线程局部 64 桶 + 单次 `upsert_seed_count_with_hash`，Pass 2 冻结表 `std::atomic_ref<uint64_t>` 全无锁原子游标写 CSR，末尾并行排序 `cnt in [2..16]` 小段确保 `1T == NT` 位级确定性；新增 `lookup_with_overflow` 合并两次查表为一次。
   - 新增 `GraphNodeSig` / `GraphSnapshot`（覆盖全序列哈希、双方向邻接哈希与标志位）与 `ReadPathStore::incremental_rebuild`：全槽并行线性扫描未映射、非唯一及路径触及脏节点槽位（禁用稀疏 `node_to_slots` 反查），超出 65% 自动回退全量重建，紧凑重建 `path_pool` 消除碎片。
   - `ReadPathStore`、`ContigPolisher`、`verify_and_close_circular_contigs` 与 `scaffold_contigs_with_pe_gaps` 探针阶段统一接入零解码 `encode_kmer_2bit`；`ContigPolisher` 在 `batch_bases <= 1,000,000` 时启用线程私有非原子 `uint16_t` 计数数组并在扫描结束后归约，消除高深度噬菌体原子写竞争。

### 1.2 图论重复展开、严格统计检验与支架防嵌合修复

1. **前置 `recompute_copy_and_multi()` 并按物理 DNA 片段去重 `sub3` / `pe_links`**：
   - 按 `pi = 0..n_pairs-1` 单次构建：R1/R2 路径可连贯合并（Case 1）仅写片段内去重 `sub3`、不重复写 `pe_links`；物理分离（Case 2）各选最靠内侧的单拷贝锚点写入对称 `pe_links`，并仅在各自外侧内部提取去重 `sub3`。
2. **扩展 `resolve_tandem_self_loops` 支持 2-节点串联环 `A -> (R -> L)^m -> R -> B`**：
   - 严格检验 `!has_self`、`in_deg(R) == 2 && out_deg(R) == 2`、纯净 1-入 1-出环体 `Ln`、`A/B/R/L` 互异与侧翼覆盖兼容；以双节点 Lander-Waterman 泊松覆盖似然与精确 FR 片段密度联合 ML 求解 `m`，先批量克隆 `m+1` 个 `R` 与 `m` 个 `L` 再停用原节点并重连。
3. **新增有界复合重复子图联合 ML 展开 `resolve_composite_repeat_subgraphs(2)`**：
   - 6 条防嵌合拓扑硬约束（`2 <= |C| <= 8`、双链无自折叠规范方向、Kahn 拓扑排序严控 DAG 无环、单拷贝港口纯净封闭且 `units(I)/units(O)/units(C)` 两两不交拦倒位夹持、DAG 最长净步长 `< ins.p99`、每对简单路径 `<= 32`）。
   - 双层按 `pid` 去重证据（层 1 全跨越单读段 + 层 2 上下游单拷贝链跨簇 FR 配对）+ 内部路径唯一性检验（等长竞争须层 1 精确跨越 `>= 3` 且 `>= 3x` 次优）+ 全排列 ML（`d <= 6, d! <= 720`，零节点丢失）+ 四重门控。
4. **`ExSpanderPathResolver::decide_next` 升级为期望配对面积 + 条件二项/轮廓 LLR 检验**：
   - `InsertDist` 预计算归一化 `cdf` 与二次积分 `cdf_int`，`expected_pair_area(g, l_h, l_t)` 用 4 点二阶差分 $O(1)$ 计算精确面积（严格满足切分可加性、对称性与长节点极限 $\to \mathbb{E}[X]$）。
   - 删除 `pow(eff_win_bp / 400.0, 0.35)`；对每对 `(hw, ci)` 将有效区分下游区间排序并做一维区间并集后累加 `expected_pair_area`；基于独立 `pe_cnt`（零假设 $p_0 = A_i / (A_i + A_j)$ 条件二项轮廓 LLR）与独立 `sub3_cnt`（对称 $p_s = 0.5$ 二项 LLR）执行 Condorcet 两两严格胜出判定。
   - 正反向全链路解除跳数盲区：`W(P)` `16 -> 64`（按 `pkey` 去重保最近），前向 Dijkstra `dep 6 -> 24` / `reach 64 -> 256` / `popped < 512`，`extend_dir` 反向汇入、`verify_reverse_symmetry` 与 `can_merge_seq` 反向窗口同步放宽至 `24`。
5. **修复 `scaffold_contigs_with_pe_gaps` 全基因组重复掩蔽缺陷**：
   - R1 实测发现 `s5_large_realref` 支架阶段出现 `1` 例 `relocation=2304`（而 contig 本身 `0` 错误），定位为 `eidx_map` 仅索引 `>=500 bp` 候选 contig 的头尾窗口，未掩蔽 `<500 bp` 短重复 contig、环状 contig 与长 contig 内部区域的同源 25-mer，且重叠裁剪未校验与 `mgap` 的距离一致性。
   - 补齐全基因组非端点区域 25-mer 掩蔽与 `|cand + mgap| <= max(80, 2.5*sigma)` 重叠容差校验后，`s5` contigs 与 scaffolds 均恢复为 **0 misassembly**。

---

## 2. 涉及文件

- [compact_kmer_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_kmer_v2.hpp)
- [compact_dbg_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/compact_dbg_v2.hpp)
- [read_path_index.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/read_path_index.hpp)
- [contig_polisher.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/contig_polisher.hpp)
- [path_expander_phasing.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/path_expander_phasing.hpp)
- [ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)
- [test_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/test_unitig_engine.cpp)（新增 `TEST 52`–`TEST 57`）

---

## 3. 测试与 12 线程跨样本实测对标（Wave 8A R2 vs Wave 7 `v2.7.133`）

### 3.1 C++20 单元测试

- 新增 `TEST 52`（2-bit N 位图、`encode_kmer_2bit`、`for_each_base_in_slot` 与 256/512 无栈溢写 `shift_right`）、`TEST 53`（64 分片 `GraphSeedIndex` `1T == 8T` 确定性与 `incremental_rebuild` 逐槽等价）、`TEST 54`（`expected_pair_area` 切分可加性 `<1e-9`、10:1 面积失衡条件二项判定与 8 跳短链双向贯通）、`TEST 55`（2-节点串联环 `m=1, m=2` 精确展开）、`TEST 56`（2x2 级联复合 DAG 展开与倒位夹持/等长内部气泡防嵌合）、`TEST 57`（`<500 bp` 重复 contig 掩蔽防假连接与并行 `try_load` / `shrink_to_2bit_after_ec` 比特恒等）。
- `python scripts/build_ngcs_native.py --test --force`：**58/58 套全部通过**。

### 3.2 真实 4 样本实测对比（WSL 12 线程）

| 样本 | 版本 | 墙钟 (s) | 变化 | 峰值 RSS (MB) | 变化 | Contigs >=500 (scaf) | N50 (scaf) | Max (scaf) | Circ | N |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1` | Wave 7 | 134.83 | — | 1,941.7 | — | 50 (46) | 476,440 (509,106) | 1,818,515 | 1 | 10 |
| `aer_1` | **Wave 8A R2** | **88.77** | **-34.2%** | **1,507.8** | **-22.3%** | 50 (43) | 476,440 (509,272) | 1,818,246 | 1 | 20 |
| `aer_6` | Wave 7 | 201.37 | — | 2,135.3 | — | 31 (26) | 303,659 (335,578) | 1,187,275 | 0 | 40 |
| `aer_6` | **Wave 8A R2** | **127.46** | **-36.7%** | **1,985.1** | **-7.0%** | 32 (27) | 303,659 (303,659) | 1,187,275 | 0 | 20 |
| `phage_025C` | Wave 7 | 125.01 | — | 1,716.5 | — | 1 (1) | 58,389 | 58,389 | 1 | 0 |
| `phage_025C` | **Wave 8A R2** | **64.86** | **-48.1%** | **1,680.4** | **-2.1%** | 1 (1) | 58,389 | 58,389 | 1 | 0 |
| `phage_HP4` | Wave 7 | 192.52 | — | 3,049.3 | — | 26 | 259,350 | 347,891 | 0 | — |
| `phage_HP4` | **Wave 8A R2** | **122.77** | **-36.2%** | **2,588.8** | **-15.1%** | 27 (16) | 240,507 (528,411) | **567,573 (1,209,352)** | 0 | 10 |

### 3.3 合成 4 样本实测对比（WSL 12 线程，QUAST `--min-contig 500`）

| 样本 | 版本 | 墙钟 (s) | RSS (MB) | c500 (scaf) | GF% | Dup | N50 (scaf) | NGA50 (scaf) | Mis (scaf) | MM/100k | Indel/100k | Circ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `s2_high_gc` | Wave 7 | 7.09 | 341.2 | 6 | — | — | 326,236 | — | 0 | 0.00 | 0.00 | 1 |
| `s2_high_gc` | **Wave 8A R2** | **5.01** | 354.9 | 6 (4) | 99.629 (99.642) | 1.000 | 326,236 (546,209) | 326,236 (546,209) | **0 (0)** | 0.00 | 0.00 (0.19) | 1 |
| `s3_host_phage` | Wave 7 | 17.71 | 539.5 | 47 | — | — | 1,445,091 | — | 0 | — | — | 2 |
| `s3_host_phage` | **Wave 8A R2** | **9.41** | 553.4 | **38 (26)** | 99.657 (99.650) | 1.001 (1.000) | **1,455,585 (1,467,737)** | **1,455,585 (1,467,737)** | **0 (0)** | 0.00 | 0.00 | 2 |
| `s4_strain_meta` | Wave 7 | 7.58 | 335.9 | 612 | 90.731 | 1.013 | 3,433 | 2,907 | 0 | 1.38 | — | 0 |
| `s4_strain_meta` | **Wave 8A R2** | **6.17** | **227.1** | 639 (475) | 90.609 (90.611) | 1.015 (1.005) | 3,260 (4,944) | 2,765 (4,021) | **0 (0)** | 1.59 (1.54) | 0.00 (1.32) | 0 |
| `s5_large_realref` | Wave 7 | 31.63 | 768.9 | 29 (15) | 99.118 (99.123) | 1.000 | 199,702 (697,093) | 199,702 (697,093) | 0 (0) | 0.04 | 0.04 (0.21) | 0 |
| `s5_large_realref` | **Wave 8A R2** | **22.69** | **751.6** | 29 (17) | 99.099 (99.102) | 1.000 | **200,447 (697,156)** | **200,447 (697,156)** | **0 (0)** | 0.07 | 0.04 (0.18) | 0 |

`s4_strain_meta` 逐分子同口径覆盖率（`minimap2 -x asm5`, `qlen >= 500`, `id >= 99%`）：

| 指标 | Wave 7 | Wave 8A R2 |
|---|---:|---:|
| `strain_a1` primary / all | 97.82% / 98.37% | 97.81% / 98.27% |
| `strain_a2` primary / all | 87.15% / 87.42% | 86.88% / 87.24% |
| `companion_b` primary / all | 79.02% / 79.02% | 78.28% / 78.28% |

---

## 4. 已知边界与后续方向

1. **`aer_6`（127.5s）与 `phage_HP4`（122.8s）墙钟距离 `< 100s` 的剩余热点**：
   - 在 `phage_025C` 逐阶段剖面中，R1 阶段 28.9s 为 gzip 读入（R2 已并行解压压缩提速约 20s），剩余大头集中在 `k=77`（~13s）与 `k=99`（~10s）的 `uint256_kmer` 建图与 `merged_pool` 注入（`1.29M` 条长合并读段在 `uint256_kmer` 表中的随机哈希访问）。若后续继续压低时间，可优先考虑 `libdeflate`/多块并行 gzip 或 `k=77/99` 合并读段按分片桶预分流。
2. **`s5_large_realref` 剩余 10 个未解重复**：
   - 4 个超过 `insert_p99`（`769 / 1448 / 1675 / 2933 bp`），属短读长 PE 物理不可辨识边界；
   - `node 274 (127 bp)` 与 `node 9 (167 bp)` 为周期 `58 bp` 的串联重复（参考基因组实测 `m=1`），在 `k=119` 下 `2*step_R + step_L + 1 = 186 bp > 150 bp` 且 58 bp 周期性导致短读段在重复内部存在多重映射，后续可评估放宽 2-节点环对 `d_sum` 锚点的上游回溯窗口（不仅限于直接相邻 `A`/`B` 端口）或利用合并伪长读跨越。
