# NGCS v4 全线根因修复、内存大幅瘦身与跨模态验收报告（Wave 7）

- 日期：2026-12-23
- 基线对照：Wave 6（[ngcs_v4_wave6_sr_report.md](ngcs_v4_wave6_sr_report.md)，`v2.7.131` 工作区快照 `/tmp/wave7_base/ngcs_cxx_engine_w6`）及 Wave 5E（ONT / Hybrid）
- 评测环境：WSL Ubuntu 12 线程、`g++`（GCC 13, C++20, `-Wall -Wextra`）、`minimap2`、`QUAST v5.2.0`
- 数据只读约束：未修改 `E:\NGCS` 与 `G:\测序数据` 任何原始文件；WSL 临时目录与一次性脚本已全部清理
- 提交状态：已随 `v2.7.133` 整理提交（与 Wave 6 合并提交）

## 1. 深度审计与第一性原理修复总览

Wave 7 先启动 3 位只读深度审计员（覆盖 C++20 图与重复、C++20 性能/EC/抛光、Python ONT/Hybrid/`PolypolishLite`），定位出 5 大包核心根因缺陷后并行实施修复（零样本特例调参）：

### 1.1 包 A：读段纠错、重叠合并与短 Indel 抛光（`read_ec_merger.hpp`、`contig_polisher.hpp`）
- **SoA 紧凑存储 + 分片内 1-bit Bloom 预过滤**：消除 `Entry` 的 `6B/slot` 对齐浪费（`16B -> 10B`），以单原子 `fetch_or` 拦截首见 1x 错误 25-mer；Pass 1 过滤 `Q<15` 噪声 25-mer 进入计数器。
- **修复 `hist[511]` 溢出桶截断**：独立用 28 桶对数密度估计超高深度主峰（杜绝 27,000x 噬菌体把 `peak_cov` 截死在 `511` 虚高 `depth_floor`）。
- **Pass 2 O(1) 位域 XOR 加速与低复杂度防护**：修复 `has_candidate_qual` 在 `isolate` 恒真失效；缓存 `kfwd/krc` 改用 2-bit 位域 XOR 更新；`allow_isolate_sys_err` 拒绝单碱基占比 `>=75%` 或 `>=5 bp` 均聚物内高 Q 改写。
- **`PeOverlapMerger` 并行剪枝与质量 LLR 评分**：合并为单次 `#pragma omp parallel` 区域；增加 L1 友好 12-mer 鸽巢预筛选剪枝绝大多数无重叠对；`N` 跳过不计错配；用质量分档对数似然比（`MIN_LLR_MARGIN = 10.0 bits`）取代 `second_mm <= best_mm + 1`（消除 `ov=120, mm=0` 被 `ov=20, mm=0` 误拒）。
- **`ContigPolisher` LCP/LCS 短 Indel 检测与分母修正**：淘汰 10 探针双簇各 `>=2` 票（约 59% 盲区），单唯一锚点且无间隙错配 `>2` 时用 `LCP/LCS` 支持 `1..10 bp` 任意位置 Indel 及左对齐归一化；增加 `terminal_mm_explained_by_indel` 防末端伪无间隙读段污染参考计数；用 `(d_left + d_right)/2`（缺失时再与内部 `d_mid` 取小）替代 `max(d_left, d_right)`。

### 1.2 包 B：内存尖峰根治与跨阶投影/频谱尺度修复（`compact_dbg_v2.hpp`、`ngcs_unitig_engine.cpp`）
- **根治 `CanonicalKmerTable` 盲预分配 `67M` 空槽位**：取消按 `bloom_bytes_total` 盲目拉升至 `524,288`/分片（原导致 `58 kb` 噬菌体在 `k=77/99/119` 也硬分配 `2.68 GB` 哈希表），改为尊重 `init_per_part` 并由 `ngcs_unitig_engine.cpp` 透传上一阶实测 `est_unique_hint`（+10% 余量，上限 `262,144`/分片）；`bloom_parts` 改并行零初始化。
- **ReadPool EC 后 2-bit 无损瘦身与跨平台原子写保护**：`ngcs_unitig_engine.cpp` 在 EC 与 PE 合并后调用 `pool.shrink_to_2bit_after_ec()`，无损重打包为 2-bit + 稀疏 `N` 表，真实样本单次省下 `262–617 MB` 常驻内存。
- **`estimate_spectral_snr_valley` 分段对数尺度统一**：`[1..511]` 与 `[512..816]` 独立平滑禁止跨桶宽跳变混叠；统一高深度峰/谷判据坐标系并消除 `m_for_ratio >= 20.0` / `0.002 * total` 量纲错误；`bins[1]` 引入无偏 Bloom 填充率反演。
- **`inject_prior_graph` 跨阶边投影修复**：`is_bifurc_first` 由 `&&` 改为 `||`（普通分叉/汇合 1-hop 边均须校验连续性），`MAX_HOPS` 由 `3` 放宽至 `5`；稀疏/空分片在 `for_each` 与 `extract_compacted_unitigs` 中快速跳过。

### 1.3 包 C：全图真频次种子索引、串联重复 ML 展开与解相修复（`read_path_index.hpp`、`path_expander_phasing.hpp`）
- **`GraphSeedIndex` 消除 `p % 3 != 0` 伪唯一盲区**：Pass 1 按 `step=1` 统计全图规范化 25-mer 真实频次（短节点 + 长节点内部 `p % 3 != 0` 共享 25-mer 现精确返回 `cnt >= 2`，杜绝假 `cnt == 1`）；`ReadPathStore::build` 预缓存节点度与活跃标记并提升 `est_slots_per_t` 上限至 `1M`。
- **`HaplotypeBubblePhaser` 死代码 Bug 修复**：修复原先阻断 2-节点内部链的 `g.outs(a0.first)[0] != ex` 检查，补全 `Site::b_exit`、`Arm::last` 与双节点克隆重连。
- **`ExSpanderPathResolver::resolve_tandem_self_loops`**：新增基于未分箱精确 FR 插入片段分布 + Lander-Waterman 覆盖度泊松 + `sub3` 的联合最大似然串联自环展开（在 `TEST 50` 中精确展开 `133 bp` 串联重复 `m=2` 与 `m=3`）。
- **`decide_next` 高支持度二项检验与诊断语义修正**：高支持度（`best_ev >= 12`）补充 `z_ev >= 3.0 && z_s >= 3.0 && best_s >= 1.8 * second_s` 检验；未决节点不再将双向冲突 `sub3` 总和充当 `supporting_pairs`。
- **`verify_and_close_circular_contigs`**：`max_ov_cap` 放宽至 `3,000 bp` 覆盖长 DTR；短自重叠（`<60 bp`）强制要求 `direct_span >= 3`，阻断 `20 bp` 零跨缝微同源假闭环。

### 1.4 包 D：`PolypolishLite` 自举悖论修复/提速与契约修复（`polypolish_lite.py`、`pipeline_sr.py`、`steps/assembler.py`）
- **消除 `NM` 指数惩罚自举悖论**：`_compute_hit_weights` 在候选组含 `I/D` 时回退精确 `1/n` 等权分摊，不再因参考自身缺/多碱基而按 `e^{-2k}` 惩罚正确等位基因；修复缺失 `D` 左对齐后分母覆盖度坐标错位（`_add_uncovered_depth` 防双计）。
- **`PolypolishLite` 流式加速**：缓存 SAM `NM:i:`、`ops`、`has_indel`，启用 `O(1)` 差分覆盖数组与切片相等快路径，子进程异常退出时严格 `terminate/kill` 回收。
- **契约/UTF-8/进度同步修复**：修复 `pipeline_sr.py` `load_paired_reads` 显式 `encoding="utf-8"` 与 SE 安全降级、`steps/assembler.py` 短读 SE 误路由长读与混合 `r2=r1` 伪造契约；补齐 `_HYBRID_PROGRESS_RULES` 与 `assembly.gfa` / `assembly.scaffolds.fasta` 同步；修复 `non_circular` 子串误判闭环。

### 1.5 包 E：Hybrid 与 ONT 正确性修复（`pipeline_hybrid.py`、`bidirected.py`、`post_processor.py`）
- **`pipeline_hybrid.py`**：仅在 GFA 含真实 `L` 边时标记 `used_gfa_graph=True` 并保留非空 `orig_names`；修复闭环 `head_trim` 截空边界；无自重叠时不强标闭环；`_is_collinear_probe_contained` 加共线性约束防短片段误删；修复 `minimap2` 非零退出静默解析半成品 PAF 与 `polypolish` 异常状态落盘。
- **`bidirected.py`**：`build_from_read_store` 防空 `db_path` 传入 `sqlite3.connect`；`_detect_chimeras` 要求双侧独立长重叠支持（`min_side_support=2`）防低深度误杀桥接长读；`assemble_from_fastq` 按需代理读取并分批写盘。
- **`post_processor.py`**：`is_syntenic_contained_fast` 修复仅取 `locs[0][0]` 的 Bug（遍历 `locs[:16]` 滑窗计唯一探针）；`scrub_internal_repeat_artifacts` 在流水线启用 `conservative=True` 避免暴力截断高 AT 启动子区内的局部均聚物。

## 2. 跨样本实测验收对照（WSL 12 线程）

### 2.1 短读长合成基准 `s2..s5`（QUAST `--min-contig 500`）

| 用例 | 版本 | 墙钟 / 峰值 RSS | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel (per 100k) | 闭环 | 关键观察 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s2_high_gc` (`isolate`) | Wave 6 | `8.29s / 402.9 MB` | `6 / 1,046,341` | `99.629` | `1.000` | `326,236 / 326,236` | `0` | `0.00 / 0.00` | `1` | 基线 |
| `s2_high_gc` (`isolate`) | **Wave 7** | **`7.09s / 341.2 MB`** | `6 / 1,046,341` | `99.629` | `1.000` | `326,236 / 326,236` | `0` | `0.00 / 0.00` | `1` | **提速 14.5%，RSS -15.3%，零回归** |
| `s3_host_phage` (`isolate`) | Wave 6 | `19.35s / 603.3 MB` | `47 / 1,698,711` | `99.512` | `1.001` | `1,445,091 / 1,445,091` | `0` | `0.24 / 0.00` | `2` | `host=99.96%, phage_a/b=100%, prophage=95.713%` |
| `s3_host_phage` (`isolate`) | **Wave 7** | **`17.71s / 539.5 MB`** | `47 / 1,698,711` | `99.512` | `1.001` | `1,445,091 / 1,445,091` | `0` | `0.24 / 0.00` | `2` | **提速 8.5%，RSS -10.6%，零回归** |
| `s4_strain_meta` (`meta`) | Wave 6 | `8.31s / 292.0 MB` | `627 / 1,378,601` | `90.639` | `1.014` | `3,368 / 2,835` | `0` | `1.38 / 0.00` | `0` | 基线 |
| `s4_strain_meta` (`meta`) | **Wave 7** | **`7.58s / 335.9 MB`** | **`612 / 1,378,991`** | **`90.731`** | **`1.013`** | **`3,433 / 2,907`** | **`0`** | **`1.38 / 0.00`** | `0` | **`strain_a1=98.86%, strain_a2=95.94% (99.9972%), companion_b=92.82%`（新高）** |
| `s5_large_realref` (`isolate`) | Wave 6 | `27.74s / 800.6 MB` | `26 / 2,797,013` | `99.105` | `1.000` | `697,093 / 697,093` | `0` | `0.04 / 0.07` | `0` | 基线 |
| `s5_large_realref` (`isolate`) | **Wave 7** | `31.63s / 768.9 MB` | `29 / 2,797,570` | **`99.118`** | **`1.000`** | `199,702 / 199,702` | **`0`** | **`0.04 / 0.04`** | `0` | **消除了 13 bp 缺失（Indel 仅剩 1 处 `133 bp`）；N50 回落源自 step=1 消假唯一，见第 3 节** |

### 2.2 真实 4 样本对照（Wave 7 R2 含 `est_unique_hint`，12 线程）

| 样本 | 版本 | 墙钟 / 峰值 RSS | 2-bit 省内存 | c500 (`scaf`) | 总长 (`>=500`) | N50 (`scaf`) | Largest | N 碱基 | 闭环 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `aer_1` | Wave 6 | `113.74s / 4,237.4 MB` | - | `48 (44)` | `5,281,915` | `476,440 (476,440)` | `1,818,364` | `30` | `1` |
| `aer_1` | **Wave 7 R2** | `134.83s / `**`1,941.7 MB`** (`-54.2%`) | `262.3 MB` | `50 (46)` | `5,281,873` | **`476,440 (509,106)`** | **`1,818,515`** | **`10`** | **`1`** |
| `aer_6` | Wave 6 | `143.39s / 4,408.6 MB` | - | `31 (26)` | `4,407,117` | `303,659 (335,700)` | `1,187,275` | `40` | `0` |
| `aer_6` | **Wave 7 R2** | `201.37s / `**`2,135.3 MB`** (`-51.6%`) | `616.9 MB` | `31 (26)` | `4,407,092` | `303,659 (335,578)` | `1,187,275` | `40` | `0` |
| `phage_025C` | Wave 6 | `102.46s / 4,325.2 MB` | - | `1` | `58,389` | `58,389` | `58,389` | `0` | `1` |
| `phage_025C` | **Wave 7 R2** | `125.01s / `**`1,716.5 MB`** (`-60.3%`) | `614.8 MB` | **`1`** | **`58,389`** | **`58,389`** | **`58,389`** | `0` | **`1`** |
| `phage_HP4` | Wave 6 | `160.22s / 4,481.0 MB` | - | `27` | `2,738,389` | `259,350` | `347,891` | `0` | `0` |
| `phage_HP4` | **Wave 7 R2** | `192.52s / `**`3,049.3 MB`** (`-31.9%`) | `575.9 MB` | **`26`** | `2,737,607` | `259,350` | `347,891` | `0` | `0` |

- **`PolypolishLite`（`aer_1`，3.48M 对，2 轮）**：墙钟由 **`309.5s -> 181.2s`（-41.5%）**；在 Wave 7 产物上仅剩 `1` 处 SNP 待修（Wave 6 为 `6` 处）。

### 2.3 Hybrid 与 ONT 合成基准对照（vs Wave 5E）

| 用例 / 管线 | 版本 | 墙钟 / 峰值 RSS | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel / N (per 100k) | 闭环 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s2_high_gc` Hybrid | Wave 5E | `20.53s / 384.0 MB` | `2 / 1,050,000` | `100.000` | `1.000` | `1,000,000 / 1,000,000` | `0` | `0.00 / 0.00 / 0.00` | `2` |
| `s2_high_gc` Hybrid | **Wave 7** | `47.63s / 1,254.3 MB` | `2 / 1,050,000` | `100.000` | `1.000` | `1,000,000 / 1,000,000` | `0` | `0.00 / 0.00 / 0.00` | `2` |
| `s3_host_phage` Hybrid | Wave 5E | `50.80s / 741.6 MB` | `9 / 1,706,833` | `99.978` | `1.001` | `1,500,000 / 1,500,000` | `0` | `1.29 / 0.00 / 0.00` | `3` |
| `s3_host_phage` Hybrid | **Wave 7** | `62.23s / 1,299.1 MB` | `11 / 1,703,421` | `99.902` | **`1.000`** | `1,500,000 / 1,500,000` | `0` | **`0.06 / 0.00 / 0.00`** | `3` |
| `s4_strain_meta` Hybrid | Wave 5E | `32.40s / 284.3 MB` | `200 / 1,434,776` | `93.529` | `1.019` | `124,667 / 123,772` | `0` | `81.80 / 24.26 / 418.74` | `0` |
| `s4_strain_meta` Hybrid | **Wave 7** | `52.33s / 1,253.8 MB` | **`171 / 1,449,321`** | **`94.974`** | **`1.015`** | `86,488 / 86,488` | **`0`** | **`50.70 / 18.74 / 413.23`** | `0` |
| `s5_large_realref` Hybrid | Wave 5E | `82.59s / 807.6 MB` | `8 / 2,814,340` | `99.755` | `1.000` | `818,573 / 512,061` | `1` | `1.81 / 0.32 / 0.00` | `0` |
| `s5_large_realref` Hybrid | **Wave 7** | `93.75s / 1,303.5 MB` | **`3 / 2,819,878`** | **`99.963`** | **`1.000`** | **`1,594,320 / 1,594,320`** | **`0`** | **`0.85 / 0.57 / 0.00`** | `0` |
| `s2_high_gc` ONT | **Wave 7** | `47.27s / 727.9 MB` | `2 / 1,049,999` | `100.000` | `1.000` | `999,999 / 999,999` | `0` | `0.00 / 0.10 / 0.00` | `2` |
| `s5_large_realref` ONT | **Wave 7** | `97.78s / 1,735.0 MB` | `1 / 2,821,359` | `100.000` | `1.000` | `2,821,359 / 2,821,359` | `0` | `0.00 / 0.07 / 0.00` | `1` |

Hybrid 逐分子详情（Wave 7）：
- `s2_high_gc`：`chr1=100.000% (100.0000%)`、`plasmid1=100.000% (100.0000%)`
- `s3_host_phage`：`host=100.000% (99.9999%)`、`phage_a/b=100.000% (100.0000%)`、`prophage=98.330% (100.0000%)`
- `s4_strain_meta`：`strain_a1=97.544% (99.9954%)`、`strain_a2=90.250% (99.5750%)`、`companion_b=98.569% (99.6044%)`
- `s5_large_realref`：`NC_007795.1=99.963% (99.9744%)`（`Mis: 1 -> 0`、`NGA50: 3.11x`）

注：Hybrid 峰值 RSS 约 `1.25–1.30 GB` 来自子进程 `minimap2`/Python 管线与 `PolypolishLite`（较 Wave 5E 高约 `0.4–0.9 GB`，主因缓存 `ops`/`seq` 与 `ReadStore`）。

## 3. 质量门禁与如实记录的已知边界

- **C++20 原生引擎**：`python scripts/build_ngcs_native.py --test` 零警告通过 **`[ALL 52 TEST SUITES PASSED]`**（新增 `TEST 50` 全图 `step=1` 种子计数 + `133 bp` 串联重复 `m=2/m=3` 精确展开、`TEST 51` `ContigPolisher` `8 bp` 缺失恢复 + `PeOverlapMerger` LLR 抗短重复伪冲突 + `20 bp` 零跨缝微同源拒闭环）。
- **Python 静态检查与定向离线单测**：`ruff check src/assembly tests/test_ngcs_wave6_sr.py tests/test_hybrid_assembly.py` -> `All checks passed!`；`npx.cmd pyright -p pyrightconfig.ci.json` -> `0 errors, 0 warnings, 0 informations`；定向 `pytest -m offline` -> **`67 passed, 18 deselected in 16.56s`**。

**如实记录的边界与后续优化方向**：
1. **`s5_large_realref` 纯 SR `N50`（`697k -> 200k`，仍优于 Wave 5E `184k`）与 `133 bp` 串联 3 拷贝**：
   - `NC_007795.1` 在 `ref_pos=623,832..624,231` 实为 **3 拷贝** `133 bp` 串联重复（总重复跨度 `3×133 + 118 = 517 bp`），超过 `s5` 实测 PE 分布均值（`450 ± 50 bp`），属纯短读长物理可辨识边界（Hybrid 结合 ONT 后已还原至 **`c500=3, NGA50=1,594,320, Mis=0`**）。
   - `s5` 纯 SR `N50` 由 Wave 6 的 `697,093` 回到 `199,702`，是因为 `GraphSeedIndex` 升级 `step=1` 真频次后消除了 Wave 6 存在的 `p%3!=0` 伪唯一碰撞（更诚实，无误接，`Indel` 由 `2 -> 1`）。
2. **真实样本墙钟时间（Wave 7 R2 vs Wave 6）**：
   - 内存暴降 **`32%–60%`**（如 `aer_1` `4.24 -> 1.94 GB`、`phage_025C` `4.33 -> 1.72 GB`），但真实大样本墙钟慢约 `19%–40%`（如 `aer_1` `113.7s -> 134.8s`、`aer_6` `143.4s -> 201.4s`），主要来自 `CanonicalKmerTable` 6 阶全扫未做多线程分片预分配平衡与 `GraphSeedIndex` 全量 `step=1` 两遍扫描。下一波可重点将 `GraphSeedIndex` 改为 256 分片并行计数并把 `ReadPathStore` 改为增量局部更新以收回耗时。
3. **`PolypolishLite`（`aer_1` `181s`）**：已提速 `41.5%`，后续若需降至 `<20s`，可下沉为 C++20 管道或增加第 2 轮 ROI 局部重抛光。
4. **`phage_HP4` 仍为 `circ=0, max=347,891`**：`unitig 91/108/368`（`119/123 bp` 多拷贝重复）保持保守断开，未做特例调参。
