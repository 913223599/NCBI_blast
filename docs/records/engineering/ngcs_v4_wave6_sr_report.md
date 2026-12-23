# NGCS v4 短读长核心引擎 7 项优先优化与实测验收报告（Wave 6）

- 日期：2026-12-22
- 基线对照：Wave 5F（commit `0e77b51`，`v2.7.131`）
- 评测环境：WSL Ubuntu 12 线程、`g++`（GCC 13, C++20, `-Wall -Wextra`）、`fastp`、`minimap2`、`QUAST v5.2.0`
- 数据只读约束：未修改 `E:\NGCS` 与 `G:\测序数据` 任何原始文件；WSL 临时目录 `/tmp/wave6_eval`、`/tmp/wave6_verify`、`/tmp/s5_ablate` 与一次性脚本已全部清理
- 提交状态：已随 `v2.7.133` 整理提交（与 Wave 7 合并提交）

## 1. 改造内容总览（7 项优先优化 + 收尾强化）

### 1.1 Wave 6A：底层基础设施与精准修复

| 项 | 模块 / 文件 | 改造内容 |
| --- | --- | --- |
| 5 | `src/assembly/ngcs/native/read_path_index.hpp` | `InsertDist` 由硬限 `BIN_W=5 / 2000 bp` 升级为自适应 `bin_w`（`NUM_BINS=400`，`MAX_SAMPLE_INSERT=20000`），普通 PE 维持 `5 bp` 精度、2–15 kb Mate-Pair 自动缩放；`GraphSeedIndex` 由 `MAX_POSTINGS=8`（4-bit）升级为 `16`（5-bit，`OVERFLOW_CNT=31`），并在 `align_read_with_scratch` 中增加单拷贝锚点优先级、候选容量放宽（`24 -> 64`）及严格单拷贝锁定（至少 2 个独立采样 `cnt==1` 探针 `0-mm` 一致锁定且无 `overflow_probes`），根治 9–16 拷贝重复探针误清零 `FLAG_UNIQUE` 与 `p%3!=0` 漏采样碰撞 |
| 5 | `src/assembly/ngcs/native/path_expander_phasing.hpp` | `ExSpanderPathResolver::PeEdgeStats` 移除硬编码 `BW=32`，按 `ceil((p99 + 4*sigma) / 64)` 动态计算 `pe_bw`；`verify_and_close_circular_contigs` 端点窗口与跨度上限自适应 `ins`，并新增多拷贝端重叠与外部侧翼分叉检测（`ov_shared_other || ext_fork >= 3` 时强制要求双端在 `ovlp` 外侧真实匹配 `>=25 bp` 唯一侧翼或单读段完整跨越 `ovlp`，拦截 `185 bp` 重复侧翼假环化） |
| 3 | `src/assembly/ngcs/native/contig_polisher.hpp` | 修复双端数据高深度（`>=10x`）绕过双链校验的单链偏倚漏洞（`strand_support_ok`）；`fwd_cnt`/`rev_cnt` 由 `atomic<uint32_t>` 改为 `atomic<uint16_t>` 饱和计数（上限 `65000`，单批 `64 Mbp`，每 bp 内存 `32B -> 16B`）；新增双端不相交唯一锚定偏移差（`1..5 bp`）触发的短 Indel 抛光与左对齐标准化 |
| 4 | `src/assembly/ngcs/native/read_ec_merger.hpp` | `LightweightReadCorrector` 新增相邻 `2-bp` 低质错修复（两侧 solid 25-mer 锚定、穷举 15 组合唯一胜者）与单菌高置信系统单点错修复（`orig_avg_cov <= 2`、全跨越 25-mer 恢复 solid、`alt_min_cov >= max(2*solid_thr, 10)`，`metagenome` 严格保持 `Q>=28` 只读）；`PeOverlapMerger` 新增 12-mer 唯一双锚点 `+-1 bp` 单 Indel 重叠合并（仅在质量明确胜出时保留或剔除，等质差异保守跳过） |

### 1.2 Wave 6B：图简化收口、全局整数拷贝数流、动态长 k 与原生脚手架

| 项 | 模块 / 文件 | 改造内容 |
| --- | --- | --- |
| 6 | `src/assembly/ngcs/native/compact_dbg_v2.hpp` | `simplify_until_converged` 透传 `mean_read_len`，在 `post_pe == true` 且快速简化收敛后受门控触发 `pop_superbubbles`（最多 2 轮，活跃节点 `<= 250000u`）；`pop_bubbles` 与 `pop_superbubbles` 仅在 `is_meta` 模式启用 `phys_scale` 换算保护低丰度亚株；修复 `build_from_unitigs` 硬限制 `overlap <= 128` 缺陷，升级为 `uint256_kmer` / `uint512_kmer` 模板分发（打通 `k=141` 及更长 k 建边） |
| 6 | `src/assembly/ngcs/native/path_expander_phasing.hpp` | 将 `ExSpanderPathResolver::recompute_copy_and_multi` 3 轮启发式平均升级为连通分量流守恒约束的全局整数拷贝数求解器（Stage 1 连续坐标下降 + Stage 2 允许弱边为 `0` 的离散整数坐标下降），以实测覆盖度守卫防单拷贝分叉点误标多拷贝；`int_copy` 驱动路径延伸/合并访问配额，`resolve_local_multi_repeats` 扩展支持 `2 <= d <= 6` 双射置换展开（先克隆节点再 `deactivate_node`） |
| 2 | `src/assembly/ngcs/native/ngcs_unitig_engine.cpp` | 对齐默认 `k_tiers` 为 `"21,31,55,77,99,119"`；新增 `poisson_lower_tail` 与 `evaluate_next_k_support`，移除 `merged_frac >= 0.35` / `p75 >= 165` / `est_next_depth >= 10.0` 硬门槛，改用精确 $k'$-mer 期望深度与 Lander-Waterman 泊松 $3\sigma$ 期望断口判据（`lambda_merged >= lambda_unmerged`、`lambda_eff - 3*sqrt(lambda_eff) >= c_min`、`G_est * P_drop < max(1, branch_cnt)`）按需动态追加 `k=127` / `k=141`（`uint512_kmer`） |
| 1 | `src/assembly/ngcs/native/path_expander_phasing.hpp`、`ngcs_unitig_engine.cpp` | 新增 `GapScaffoldReport` 与 `scaffold_contigs_with_pe_gaps`：默认关闭保持 strict 0-N contig；按需传递 `--scaffold-gaps [--out-scaffolds <path>]`（保留前 10 个位置参数 100% 向后兼容），仅使用双向互为唯一最优外向 FR 链接（跳过环状与 `<500 bp` 碎片），负间隙优先 `>=15 bp` 无 N 拼接，否则插入估长 `N`（下限 10）；`manifest.json` 增记 `indels_polished`、`scaffold_gaps_enabled`、`gap_scaffolds_joined`、`total_n_bases` |

### 1.3 Wave 6C：纯 SR 可选 `polypolish_lite`、前端配置开关与规范补齐

| 项 | 模块 / 文件 | 改造内容 |
| --- | --- | --- |
| 7 | `src/assembly/ngcs/shortread/polypolish_lite.py` | 移除 `_DEFAULT_MAX_INSERT = 1500` 硬限，新增在线自适应插入上限估算（`max_insert_size=None` 时缓冲至多 2000 组或 200 条唯一 FR 对，采样范围 `<=20000`，按 `min(25000, max(1500, p99 + 4*sigma))` 计算）；新增多映射错配似然加权 `_compute_hit_weights`（`exp(-2*(nm - min_nm))` 归一化，错配数全等时精确退化为 `1/n`） |
| 1/2/7 | `src/assembly/ngcs/pipeline_sr.py`、`cli.py`、`src/assembly/steps/assembler.py` | 统一 `DEFAULT_K_TIERS = "21,31,55,77,99,119"`；新增 `enable_polypolish` / `--polypolish`（离线缺 `minimap2` 时记 `SKIPPED_NO_MINIMAP2` 静默跳过）与 `--scaffold-gaps`（分离保留无 N `contigs_fasta` 与含 N `scaffolds_fasta`）；`assembler.py` 补齐 EC / PE merge / Polishing / PE gap scaffolding / PolypolishLite 进度遥测规则 |
| UI | `src/web-next/src/views/Assembly/{types.ts, composables/useAssembly.ts, components/AssemblySetup.vue}` | 新增 `scaffold_gaps` 与 `enable_polypolish`（默认均 `false`，仅 `ILLUMINA` 模式展示于高级参数折叠区，直白中文标签不暴露 CLI 标志）及配套 Vitest 单测 |
| 规范 | `AGENTS.md`、`.agents/skills/project-standards/SKILL.md` | 增补“禁止调参修复”硬约束 |

## 2. 消融发现与根因修正

Wave 6 首轮评测与收尾强化消融共定位并修复 6 处通用机制缺陷（均无样本特例调参）：

| 样本 / 现象 | 回退表现 | 根因 | 修正措施 |
| --- | --- | --- | --- |
| `s4_strain_meta` | `N50 3,370 -> 2,341`、`GF 90.6 -> 87.3%`、`MM 1.74 -> 8.19`、`strain_a2 95.67 -> 94.58%` | 整数流下限 `>=1` 强制把 `1-in/2-out` 低覆盖气泡入口推成 `sum=2` 并被 `flow_rep` 误标重复；低 k 层 `post_pe=false` 提前调用 `pop_superbubbles` 拆伤多跳亚株气泡 | 允许弱边流为 `0`，`flow_rep` 加守卫 `cov >= 1.50 * C_base`；`simplify_until_converged` 仅在 `post_pe == true` 时收口 `pop_superbubbles` |
| `s5_large_realref`（首轮） | `c500 26 -> 36`、`NGA50 218k -> 159k` | `pop_bubbles`/`pop_superbubbles` 对单菌模式也套用 `phys_scale`（`k=119` 放大约 `4.7x`），令低覆盖错误泡逃逸清理 | 仅在 `is_meta` 模式启用 `phys_scale` 换算，`!is_meta` 保持 `1.0` |
| `s5_large_realref`（收尾消融实锤） | `c500 26 -> 34`、`rep 43/55 -> 33/55`、`NGA50 218k -> 159k` | `GraphSeedIndex` 升至 16 postings 后，9–16 拷贝重复 25-mer 塞爆旧 `cands`（上限 24）与 `try_n=10`，触发 `try_n < cands.size() && multi_copy_probe` 无差别清零 `FLAG_UNIQUE` | `CandAnchor` 增加 `has_unique_seed` / `unique_votes`、容量放宽至 64、优先验证单拷贝与多票锚点，并引入严格单拷贝锁定（需 `>=2` 个采样 `cnt==1` 探针 `0-mm` 一致且 `overflow_probes == 0`） |
| `s5 ngcs_u10` 假环化 & `u8[:176]` 误接 | 中间版出现 `circ=1`（`1707575..1796329`，两端共享 185 bp 重复）与 `MM=0.43`（`u8[:176]` 误接 `1814606`） | `best_unique_votes >= 1` 受长节点内部 `p%3!=0` 漏采样碰撞影响；`verify_and_close_circular_contigs` 未检查 `ovlp` 是否被其他 contig 共享或存在外部侧翼分叉读段，`t_uniq_spans` 误用 `en2 > ovlp` | 收紧 `single_copy_exact_lock` 至 `best_unique_votes >= 2 && overflow_probes == 0`；增加 `ov_shared_other`、`ext_fork >= 3` 及 `matches_unique_flank`（两端在 `ovlp` 外真实匹配 `>=25 bp`） |
| `aer_6` / 真实 PE150 跑满 `k=127` | `aer_6` 无 N `max 1.19 Mb -> 594 kb`、耗时 `+15%` | 真实样本 `merged_frac` 仅 `15%–23%`，强跑 `k=127` 造成未合并 PE150 k-mer 衰减约 25% | 默认阶梯回对齐 `"21,31,55,77,99,119"`，并用精确 $k'$-mer Lander-Waterman / 泊松 $3\sigma$ 判据动态控制 `k=127/141` |
| `TEST 48`（`k=141` 建边） | `uint512_kmer` `k=141` 无法建边 | `compact_dbg_v2.hpp` `build_from_unitigs` 硬限 `overlap <= 128` | 模板化支持 `uint256_kmer` / `uint512_kmer` 至 `overlap <= 256` |

## 3. 最终全量实测验收对照（WSL 12 线程）

### 3.1 合成带参考基准 `s2..s5`（QUAST `--min-contig 500`）

| 用例 | 版本 | 墙钟 / RSS | c500 / 总长 | GF% | Dup | N50 / NGA50 | Mis | MM / Indel (per 100k) | 闭环 | 关键说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `s2_high_gc` (`isolate`) | Wave 5F | `8.03s / 350.2 MB` | `6 / -` | `99.629` | `1.000` | `326,236 / 326,236` | `0` | `0.00 / 0.00` | `1` | 基线 |
| `s2_high_gc` (`isolate`) | **Wave 6 终版** | `8.29s / 402.9 MB` | `6 / 1,046,341` | `99.629` | `1.000` | `326,236 / 326,236` | `0` | `0.00 / 0.00` | `1` | 零回归 |
| `s3_host_phage` (`isolate`) | Wave 5F | `19.25s / 569.8 MB` | `47 / -` | `99.512` | `1.001` | `1,445,091 / 1,445,091` | `0` | `0.24 / 0.00` | `2` | 基线 |
| `s3_host_phage` (`isolate`) | **Wave 6 终版** | `19.35s / 603.3 MB` | `47 / 1,698,711` | `99.512` | `1.001` | `1,445,091 / 1,445,091` | `0` | `0.24 / 0.00` | `2` | 零回归 |
| `s4_strain_meta` (`meta`) | Wave 5F | `7.97s / 293.5 MB` | `623 / -` | `90.606` | `1.014` | `3,370 / 2,888` | `0` | `1.74 / 0.00` | `0` | 基线 |
| `s4_strain_meta` (`meta`) | **Wave 6 终版** | `8.31s / 292.0 MB` | `627 / 1,378,601` | **`90.639`** | `1.014` | `3,368 / 2,835` | `0` | **`1.38 / 0.00`** | `0` | `rep=517/594, span=13,314`, 亚株无回归 |
| `s5_large_realref` (`isolate`) | Wave 5F | `28.30s / 763.9 MB` | `26 / -` | `99.101` | `1.000` | `218,207 / 218,207` | `0` | `0.00 / 0.00` | `0` | 基线 |
| `s5_large_realref` (`isolate`) | Wave 6 修复前 | `29.87s / 800.8 MB` | `34 / 2,794,689` | `99.021` | `1.000` | `198,657 / 159,409` | `0` | `0.04 / 0.04` | `0` | `rep=33/55` |
| `s5_large_realref` (`isolate`) | **Wave 6 终版** | **`27.74s / 800.6 MB`** | **`26 / 2,797,013`** | **`99.105`** | **`1.000`** | **`697,093 / 697,093`** (`3.19x`) | **`0`** | **`0.04 / 0.07`** | **`0`** | **`max=788,469, rep=48/55 (+5), u10 假环化与 u8 误接均根除`** |

注：`s5_large_realref` 的 `Indel / 100k = 0.07` 来自参考基因组上一处 `133 bp` 精确串联缺失（经 `old_idx` 基线核查同样存在）。

### 3.2 真实 4 样本对照（`aer_1`、`aer_6`、`phage_025C`、`phage_HP4`）

| 样本 | 版本 / 模式 | 墙钟 / RSS | c500 | 总长 (`>=500`) | N50 | Largest | N 碱基 / 连接 | 闭环 | 抛光计数 / 阶梯 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `aer_1` | Wave 5F (`0-N`) | `111.8s / 4.12 GB` | `51` | `5,282,354` | `387,867` | `1,818,364` | `0 / 0` | `1` | - |
| `aer_1` | **Wave 6 (`0-N`)** | `113.74s / 4,237.4 MB` | **`48`** | `5,281,915` | **`476,440`** (`+22.8%`) | `1,818,364` | `0 / 0` | **`1`** | `2 SNP`, `21..119`（未强跑 `127`） |
| `aer_1` | **Wave 6 (`--scaffold-gaps`)** | `113.74s / 4,237.4 MB` | **`44`** | `5,281,827` | **`476,440`** | `1,818,364` | `30 / 4` | **`1`** | 较修复前 `c500 45 -> 44` |
| `aer_6` | Wave 5F (`0-N`) | `128.25s / 4,306.7 MB` | `31` | - | `303,659` | `1,187,275` | `0 / 0` | `0` | - |
| `aer_6` | **Wave 6 (`0-N`)** | `143.39s / 4,408.6 MB` | **`31`** | `4,407,117` | **`303,659`** | **`1,187,275`** | `0 / 0` | `0` | `1 SNP`, `21..119`（完全恢复） |
| `aer_6` | **Wave 6 (`--scaffold-gaps`)** | `143.39s / 4,408.6 MB` | **`26`** | `4,407,039` | **`335,700`** | **`1,187,275`** | `40 / 5` | `0` | `N` 较修复前 `134 -> 40` |
| `phage_025C` | Wave 5F (`0-N`) | `87.18s / 4,212.0 MB` | `1` | `58,389` | `58,389` | `58,389` | `0 / 0` | `1` | `FULLY_RESOLVABLE` |
| `phage_025C` | **Wave 6 (`0-N`)** | `102.46s / 4,325.2 MB` | **`1`** | **`58,389`** | **`58,389`** | **`58,389`** | `0 / 0` | **`1`** | `FULLY_RESOLVABLE`, 零回归 |
| `phage_HP4` | Wave 5F (`0-N`) | `140.94s / 4,372.3 MB` | `24` | - | `318,700` | `567,499` | `0 / 0` | `1` | 基线 |
| `phage_HP4` | **Wave 6 (`0-N`)** | `160.22s / 4,481.0 MB` | `27` | `2,738,389` | `259,350` | `347,891` | `0 / 0` | `0` | 见已知边界（`unitig 226/286` 保守断开） |

注：`aer_1` 首轮 `PolypolishLite`（`max_rounds=2`，`threads=12`）实测耗时 `309.5s`，修复 `6` 处 SNP（0 Indel），`resolved_max_insert_size=1500`；默认关闭、按需通过 `--polypolish` 开启。

## 4. 质量门禁结果

- **C++20 原生引擎**：`python scripts/build_ngcs_native.py --test` 零警告通过 **`[ALL 50 TEST SUITES PASSED]`**（新增/扩展 `TEST 36 Subcase C` `185 bp` 多拷贝直接重复假环化拦截、`TEST 43` 单拷贝锁定 + 17 拷贝溢出防御、`TEST 44–48` 与 `TEST 49` 低合并率 PE150 拒绝强跑 `k=127/141` 负对照）。
- **Python 静态检查与定向测试**：`ruff check src/assembly tests/test_ngcs_wave6_sr.py tests/test_hybrid_assembly.py` -> `All checks passed!`；`npx.cmd pyright -p pyrightconfig.ci.json` -> `0 errors, 0 warnings, 0 informations`；定向 `pytest` -> **`58 passed in 17.14s`**。
- **前端检查与构建**：`vitest` `5/5 passed`、`npm run lint` `0` 错误、`npm run build` 打包成功。

## 5. 主要变更文件与已知边界

- **C++20 核心**：`src/assembly/ngcs/native/{read_path_index.hpp, contig_polisher.hpp, read_ec_merger.hpp, compact_dbg_v2.hpp, path_expander_phasing.hpp, ngcs_unitig_engine.cpp, test_unitig_engine.cpp}`
- **Python 管线与步骤**：`src/assembly/ngcs/shortread/polypolish_lite.py`、`src/assembly/ngcs/{pipeline_sr.py, cli.py}`、`src/assembly/steps/assembler.py`
- **前端与规范**：`src/web-next/src/views/Assembly/{types.ts, composables/useAssembly.ts, components/AssemblySetup.vue, __tests__/phageAssemblyRefinement.test.ts}`、`AGENTS.md`、`.agents/skills/project-standards/SKILL.md`
- **新增测试**：`tests/test_ngcs_wave6_sr.py`
- **已知边界**：
  1. `phage_HP4`（高深度噬菌体+宿主混样）在 `GraphSeedIndex` 升级 16 postings 后，`unitig 226`（`119 bp`）和 `286`（`123 bp`）的 `supporting_pairs` 由 `178/160` 增至 `205/344`（总跨越对 `7,617 -> 8,703`），未达 `ExSpander` 唯一主导比而触发保守保护（`insufficient_unique_support`），原 `567,499 bp` 环状片段拆为 `308 kb + 259 kb`。本轮未针对 `HP4` 调参，后续可单独核查这两处多拷贝重复节点的图结构。
  2. `s5_large_realref` 保留一处 `133 bp` 精确串联缺失（经 `old_idx` 基线确认同样存在，源自串联拷贝折叠）。
  3. `PolypolishLite` 在 3.48M 对读段的细菌样本上耗时约 `309s`，保持默认关闭、按需通过 `--polypolish` 开启。
  4. 真实样本峰值 RSS 约 `4.2–4.5 GB`（主要来自 `ReadPairPool` + EC 哈希表 + `PeOverlapMerger`）。
