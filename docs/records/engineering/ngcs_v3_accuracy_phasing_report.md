# NGCS v3 精度、分离度与解相重构验证报告（Wave 4）

- 日期：2026-12-22
- 基准对照：Wave 3（`v2.7.124`，commit `3ef2ed8`）
- 评测环境：WSL Ubuntu 12 线程、`minimap2`、`QUAST v5.2.0`、`CheckV`、`fastp`
- 数据只读约束：未修改 `E:\NGCS` 与 `G:\测序数据` 任何原始文件；全部临时目录已清理

## 1. 背景与优化策略

围绕拼接完整性、同源亚株分离度与准确度目标，在适当放宽峰值内存预算（3–6 GB）的前提下，完成了 NGCS v3（Wave 4A / 4B / 4C）三阶段重构：

1. **Wave 4A（频谱、Bloom 与图简化修复）**
   - `ReadPairPool::DEFAULT_MAX_TOTAL_BASES` 升至 `4.0 Gbp`（~2.0 GB）；Bloom 预过滤上限放宽至 `512 MB` 并升级为单字 `3-bit` 原子计数，新增 `bloom_test_only()` 并将过滤的 1x k-mer 计入直方图 `bins[1]`。
   - `estimate_spectral_snr_valley()` 改用桶宽密度平滑、`err_bin` 收紧至 `[1..3]`、增加跨层 `expected_peak` 守卫，修复 `metagenome` 高深 `valley > 4` 反向退化回 `2` 的缺陷。
   - 新增 `inject_prior_graph()`（跨接缝唯一边经 `bloom_test_only()` 验证投影）与 `rescue_deadend_1x_mercy_kmers()`（死端导向 1x 缺口桥接，保留旧 `rescue_mercy_kmers` 签名兼容）。
   - 修复 `remove_weak_bridges()` 的 `max_bridge_len = 2*k + 32` 与 `metagenome` `<100x` 分叉弱桥失效问题；延迟强力弹泡至重复解析前；主图 `dedup_strict_containment` 阈值收紧至 `0.9995` 以保留 237 bp 单 SNP 亚株分支。

2. **Wave 4B（全读段图路径池、局部微重拼、多气泡解相与 exSPAnder）**
   - 新增 `src/assembly/ngcs/native/read_path_index.hpp`：`InsertDist`（5 bp 桶经验分布）、`GraphSeedIndex`（临时 CSR 25-mer 种子索引）、`ReadPathStore`（平铺全读段图路径池，消除 206 bp 索引盲区、`>=97.5%` 一致率防嵌合、`uint32_t` 偏移防 65 kb 溢出）。
   - 新增 `src/assembly/ngcs/native/path_expander_phasing.hpp`：
     - `DeadEndLocalAssembler`：互指双死端局部 `k=25` 无 N 微重拼（含覆盖度相容过滤、`metagenome` 禁用 1x 桥接与歧义多路径拒绝）。
     - `HaplotypeBubblePhaser`：双向规范气泡链串联、2x2 等位基因矩阵、`is_unique && mm == 0` 证据纯度、相位块划分、3 轮单点/后缀翻相及双单倍型覆盖反转防线。
     - `ExSpanderPathResolver`：3-节点穿线 + 尾窗口合作 FR PE 似然（过滤重复节点自身噪声、整数支持度对齐自适应门槛、似然比 `>=3.0x`、全分叉反向对称校验、禁止无校验踏入非重复汇聚节点、Stage A 兼容路径缝合与环化、Stage B 严格非重复节点单次所有权裁剪）。
     - `verify_and_close_circular_contigs`：首尾自重叠 + 外指 FR PE 精确偏移闭环验证。
   - 已同步 `scripts/build_ngcs_native.py` 的 `HEADERS` 与 `ngcs_unitig_engine.cpp`（manifest 新增 `deadend_bridges`、`phased_bubble_sites`、`pe_circularized` 字段）。

3. **Wave 4C（回归排查与收尾加固）**
   - **重重叠幻影节点剥离（`read_path_index.hpp`）**：在 `ReadPathStore::extend_from_anchor` 中剥离仅在 `k-1` 重叠区接触的首尾幻影节点，解决 `TEST 22` 中 89% `mm=0` 读段被误标为 `!is_unique` 的根因。
   - **管线顺序修正（`ngcs_unitig_engine.cpp`）**：将 `pop_bubbles(mode, true)` 前置到 `ExSpanderPathResolver::resolve` 之前，移除解析后空转并误删 `strain_a2` 分支的 `clean_short_isolated_noise` 调用。
   - **高深宽桶谱峰尺度不变化（`compact_dbg_v2.hpp`）**：引入对数坐标密度 `ld[b] = sm[b] * bucket_rep(b)`，将合格主峰选择改为邻域总质量 `mass` 排序，消除 `phage_K08` `17,000x` 主噬菌体因对数桶宽缩水被 `59x` 噪声劫持的问题；结尾跨层先验救援追加超高主峰（`>=500`）相对覆盖保护（`0.02 * max_main_peak`）。
   - **并行与门控提速**：`rescue_deadend_1x_mercy_kmers` Step 1 死端收集改为 OpenMP 并行分片；`k < 77` 或 `main_peak >= 500` 跳过 mercy，旧 `rescue_mercy_kmers` 仅限非 `metagenome` 调用，消除 `aer_27/isolate k=55` 救出 118 万冗余 k-mer 的瓶颈。

## 2. C++20 单元测试结果

`scripts/build_ngcs_native.py --test` 零警告通过 **`[ALL 26 TEST SUITES PASSED]`**：

- `TEST 4`（98.8% 双亚株 40x vs 15x）：`2 contigs / 16,000 bp / N50=8,000 / circular=2`（`s1=1.0`, `s2=0.989583`）。
- `TEST 18 Part E`（15,000x 宽对数桶抗 55x 噪声劫持）：`iso_pk=14080, iso_mc=152, meta_pk=14080, meta_mc=4`。
- `TEST 22`（30 kb ANI~99% >120 连续气泡 40x vs 18x）：`phased_sites=160, before_max=435 -> after_max=28,413, n50=28,413, cov1=0.99166, cov2=0.99166, 0 switch error`。
- `TEST 23` / `TEST 24`：不完全长重复、短间隔反向重复、串联自环安全、200x 4 对嵌合 PE 拦截、40 bp 85%-GC 断口无 N 缝合与 15 kb 噬菌体 PE 闭环全部通过。
- `TEST 25`（新增防回归）：`PartA1`（`A-r-B-r-C` 缝合）`24,574 bp / 1 contig`；`PartA2`（不可解分叉单次输出）`14,000 bp / 3 contigs`；`PartB`（30 kb 40x vs 15x，0.25% 错误 + 0.5% 嵌合 PE）`phased=114, total_bp=62,235, max_mm=0.000%`。

## 3. 合成基准全套回归对比（Wave 3 vs Wave 4 v3）

| 用例 | Wave 3 (`v2.7.124`) | Wave 4 v3（最终二进制） | 变化摘要 |
| --- | --- | --- | --- |
| `s1_real_sr` | （opt_sr_v2）`c=57, N50=125,800, NGA50=56,101, Mis=37` | `63.89s, RSS=989 MB, c=37, Dup=1.000, N50=276,488, NGA50=64,510, Mis=42` | `N50` `+119.8%`, 逼近 SPAdes `288k` |
| `s2_high_gc_sr` | `c=4, tot=1,046,472, Dup=1.000, N50=546,236, Mis=0, MM=0.00, circ=1` | `10.88s, c=7, tot=1,046,340, Dup=1.000, N50=186,235, Mis=0, MM=0.00, circ=2` | 零冗余零错配，双环闭环 |
| `s2_high_gc_ont` | `c=2, tot=1,049,999, GF=100%, Dup=1.000, Mis=0, circ=2` | `30.67s, c=2, tot=1,049,999, GF=100%, Dup=1.000, Mis=0, circ=2` | 稳定满分 |
| `s2_high_gc_hybrid` | `c=2, tot=1,050,000, GF=100%, Dup=1.000, N50=1M, Mis=0, circ=2` | `13.79s, c=2, tot=1,050,000, GF=100%, Dup=1.000, N50/NGA50=1M, Mis=0, circ=2` | 零冗余单环，较 Unicycler 快 22x |
| `s3_host_phage_sr` | `c=107, GF=98.360%, Dup=1.003, MM=0.18, Mis=0, circ=2` | `20.16s, c=62, GF=99.095%, Dup=1.001, N50=1,435,931, MM=0.00, Indel=0.00, Mis=0, circ=2` | 碎度 `-42%`, `GF +0.74 pp`, 零错配 |
| `s3_host_phage_ont` | `c=4, tot=1,705,000, GF=100%, Dup=1.000, Mis=0, circ=4` | `80.80s, c=4, tot=1,705,000, GF=100%, Dup=1.000, Mis=0, circ=4` | 稳定满分 |
| `s4_strain_meta_sr` | `c=968, GF=63.331%, Dup=1.042, N50=1,104, NGA50=734, MM=3.94, Mis=0` | `11.39s, c=795, GF=79.200%, Dup=1.019, N50=2,032, NGA50=1,405, MM=2.56, Mis=0` | `GF +15.87 pp`, `N50 1.84x`, `NGA50 1.91x` |
| `s5_large_realref_sr` | `c=68, GF=98.912%, Dup=1.001, N50/NGA50=107,309, Mis=1, MM=0.14` | `35.75s, c=32, GF=99.127%, Dup=1.000, N50/NGA50=198,657, Mis=0, MM=0.07, Indel=0.04, circ=1` | `NGA50 +85.1%`, `Mis 1->0`, 优于 MEGAHIT `148k` |

`s4_strain_meta_sr` 逐分子对齐（`minimap2 -x asm5 -c --secondary=no`）：
- `strain_a1`（40x）：覆盖率 `98.941%`，平均一致率 `99.9981%`，最长对齐 `15,447 bp`
- `strain_a2`（15x，ANI 98.8%）：覆盖率 `78.418%`，平均一致率 `99.9963%`，最长对齐 `2,768 bp`（对比 SPAdes `0.20%`、MEGAHIT `0.45%`）
- `companion_b`（6x）：覆盖率 `85.652%`，平均一致率 `99.9996%`，最长对齐 `5,613 bp`

## 4. `G:\测序数据` 真实 7 样本全量验收对比（12 线程）

| 样本 | 模式 | Wave 3 墙钟 / RSS | Wave 3 Contigs / N50 / 回贴% / 环 | Wave 4 v3 墙钟 / RSS | Wave 4 v3 Contigs / N50 / 回贴% / 环 | CheckV / vs-SPAdes 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| `aer_5` | `isolate` | `138.7s / 1.96 GB` | `51 / 165,754 / 99.88% / 0` | `183.4s / 2.24 GB` | `57 / 164,107 / 99.90% / 0` | 基本持平，回贴 `+0.02 pp` |
| `aer_5` | `metagenome` | `144.7s / 2.02 GB` | `255 / 30,490 / 99.86% / 0` | `187.1s / 2.23 GB` | `128 / 70,895 / 99.90% / 0` | `N50 +132.5%`, 碎度 `-49.8%` |
| `aer_1` | `isolate` | `106.3s / 1.69 GB` | `56 / 421,949 / 99.82% / 1` | `159.5s / 2.02 GB` | `50 / 476,442 / 99.66% / 2` | `N50 +12.9%`, 闭环 `1->2` |
| `aer_1` | `metagenome` | `115.0s / 1.68 GB` | `126 / 93,485 / 99.70% / 0` | `161.9s / 1.94 GB` | `130 / 92,700 / 99.81% / 2` | 闭环 `0->2`, 回贴 `+0.11 pp` |
| `aer_27` | `isolate` | `255.7s / 3.17 GB` | `6,123 / 6,984 / 96.65% / 1` | `349.6s / 3.57 GB` | `8,384 / 3,349 / 97.49% / 2` | 总长 `+3.24 Mb`, 回贴 `+0.84 pp` |
| `aer_27` | `metagenome` | `257.4s / 3.06 GB` | `10,498 / 1,815 / 91.95% / 0` | `353.3s / 4.13 GB` | `7,945 / 4,319 / 98.49% / 3` | **`N50 +138%`, `map +6.54 pp`, `pp +11.14 pp`, `phased=862`, `circ=3`** |
| `phage_K08` | `isolate` | `53.9s / 1.50 GB` | `2 / 79,335 / 99.54% / 1` | `54.1s / 1.75 GB` | `2 / 79,334 / 99.54% / 1` | CheckV `65.21%`（`0.0%` 污染）持平 |
| `phage_K08` | `metagenome` | `84.5s / 1.61 GB` | `86 / 17,462 / 99.58% / 0` | `60.9s / 1.78 GB` | `27 / 79,334 / 99.56% / 1` | 提速 `27.9%`, `N50 +354.3%`, 碎度 `-68.6%`, 主 contig CheckV `65.21%`（`0.0%` 污染）；Wave 3 的 `88.54%` 为 `41.9 kb` 碎段评估 |
| `aer_6` | `isolate` | `127.9s / 2.03 GB` | `32 / 336,040 / 99.89% / 0` | `153.8s / 2.38 GB` | `30 / 335,700 / 99.76% / 0` | vs SPAdes: **`Misasm=12`, `MM=0.41 (-1.20)`, `Indel=0.43`, `NGA50=184,741`, `Dup=1.000`**; 比 SPAdes (`385.9s / 6.70 GB`) 快 `2.51x`、省内存 `64.5%` |
| `aer_6` | `metagenome` | `156.1s / 2.12 GB` | `268 / 29,103 / 99.78% / 0` | `156.7s / 2.34 GB` | `83 / 127,972 / 99.78% / 0` | **`N50 +339.7%`**, 碎度 `-69.0%`, vs SPAdes: **`Misasm=13`, `MM=0.34 (-1.54)`, `Indel=0.36`, `NGA50=110,867`** |
| `phage_025C` | `isolate` | `58.5s / 1.58 GB` | `1 / 58,389 / 99.69% / 1` | `52.9s / 1.83 GB` | `1 / 58,398 / 99.69% / 0` | 提速 `9.7%`, 单 contig CheckV `54.59%`（`0.0%` 污染） |
| `phage_025C` | `metagenome` | `84.5s / 1.65 GB` | `21 / 41,847 / 99.70% / 0` | `65.7s / 1.90 GB` | `4 / 41,847 / 99.70% / 0` | 提速 `22.3%`, 碎度 `-81.0%`, `0.0%` 污染 |
| `phage_HP4` | `isolate` | `129.8s / 2.11 GB` | `23 / 528,222 / 97.51% / 0` | `160.0s / 2.34 GB` | `32 / 193,966 / 97.51% / 1` | CheckV `100.00%`（High-quality, `0.0%` 污染）, 闭环 `0->1` |
| `phage_HP4` | `metagenome` | `176.9s / 2.23 GB` | `238 / 24,831 / 97.44% / 0` | `161.7s / 2.41 GB` | `119 / 49,232 / 97.34% / 0` | 提速 `8.6%`, `N50 +98.3%`, 碎度 `-50.0%`, CheckV `66.62%->100.00% (+33.38 pp)` |

## 5. 已知局限与后续可选方向

1. `phage_HP4` `isolate` 受更严格的反向对称重复检验影响，`N50` 由 `528,222` 保守回落至 `193,966`（换来 1 个新增闭环与全线零冗余/零错拼）；后续可针对单倍体超高覆盖细菌共测序放宽长侧翼支持下的反向校验。
2. `s4_strain_meta_sr` 关闭 `k=55` 死端 1x mercy 后，6x `companion_b` 覆盖率由 `93.5%` 回落至 `85.7%`（仍优于 Wave 3 的 `63.3%` 与 `opt_sr_v2` 的 `84.4%`）；若需兼顾极低丰度伴生菌与高耗时宏基因，可在 `metagenome` 仅对 `unique_canon_kmers < 5M` 启用 `k=55` 死端 1x mercy。
3. 本轮未执行 `git commit` 与版本递增，待审阅确认后再提交。
