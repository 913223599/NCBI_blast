# NGCS Wave 17 串联自环连通性解耦、收缩图含环重复解离与短毛刺阻塞根治验收报告

日期：2026-12-29

本报告记录 NGCS 内置短读长（C++20）拼接引擎在 **Wave 17** 阶段，基于本机 **SPAdes v4.3.0** 与 **NGCS Wave 16** 的同样本逐断点法医解剖（含桌面端 `fastp` 质控后 tRNA 串联重复区两处断口解剖），在**严格保持默认 0-N（不提供 N-gap 支架）**且严守 `AGENTS.md` 第 9 条「禁止调参修复」前提下完成的五项图论与统计机理改进（Wave 17.1–17.5）、105 套 C++20 单元测试、公开权威真值集 QUAST 评测及 4 份真实高深度样本（含桌面端 `fastp` 质控输入）跨分布回归验收结果。

- 基线对照：Wave 16 验收报告（[ngcs_wave16_local_read_graph_and_polisher_report.md](ngcs_wave16_local_read_graph_and_polisher_report.md)）
- 规范约束：全部改动源自图论结构与统计模型根因，先写回归测试验红灯再实现验绿灯；未改动任何原始测序数据，WSL 临时诊断目录 `/tmp/diag_w17` 与 `/tmp/diag_ecoli_*` 已全部清理。

---

## 1. 同样本（`1_asm` 与 `ecoli_k12_pe100`）断点法医解剖结论

1. **口径辨析（`1_asm`, ~191x PE150）**：
   - SPAdes v4.3.0 默认输出的 `assembly.fasta` 为 `scaffolds`（`N50=979,130 bp`，内含 4 处共 `400 N` 支架），其严格 0-N 的 `contigs.fasta` 实际 `N50=387,190 bp`、`Contigs(>=500)=53`；NGCS Wave 16 严格 0-N 的 `N50=690,417 bp`、`Contigs(>=500)=47`。
   - 剥离 N-gap 口径后，SPAdes 在 `1_asm` 上仍领先两处真实连接：一是 `NODE_1`（`1,818,558 bp`，0-N）打通了 NGCS `#1 (1.36 Mb) + #4 (458.6 kb)`；二是 `NODE_2` 第二断口打通了 `897 kb + 88 kb`。
2. **四项纯机制根因**：
   - **Wave 17.1（封闭短周期串联自环 VNTR 误杀）**：`1_asm` 断点为完全封闭拓扑 `node 42(+) [426.5k] -> self-loop 176(+) [124 bp, 有效步长仅 6 bp GCAACA] -> node 174(-) [458.6k]`。原 `resolve_tandem_self_loops` 用相邻拷贝数似然差 `delta_ll >= 4.0` 同时把关拓扑连通性与整数拷贝数点估计；当 `step_R = 6 bp << insert_sigma (64 bp)` 时，相邻拷贝 `m` 与 `m±1` 物理间距仅差 6 bp，统计学上不可能达到 `55:1` 似然比，导致确定连通的封闭拓扑被整段放弃。
   - **Wave 17.2（高 `k` 阶梯 M/D/∞ 预期断口簇净收益门控）**：原 `evaluate_next_k_support` 对原始读长内高 `k` 仅查 `lambda_eff < c_min`，未考虑极端低覆盖下 `c < 2` 独立断口簇数是否远超该阶梯可解短分支数。
   - **Wave 17.3（复合重复子图 `DAG-only` 遇内部短环即放弃）**：`1_asm` 的 `897k <-> 88k` 仅隔 `144 bp` 却因内部存在 3 节点短环 `101 -> 153 -> 64 -> 101` 被原 `resolve_composite_repeat_subgraphs` 的 Kahn 拓扑排序直接跳过。
   - **Wave 17.4（低覆盖毛刺阻塞与管线时序缺陷）**：对 `ecoli_k12_pe100` GFA 解剖发现：（a）存在单拷贝非重复锚点上仅 `1 bp` 净长（总长 `77 bp, KC=7`）的系统错死端毛刺，因局部均值略高于 28.5 kb 兄弟主干而逃过 `clip_tips`，直接卡死 `107 kb` 线性缩并；（b）7 处 3k–96k 长主干末端分出 2 根覆盖度相近的极短纯死端毛刺（死端束），导致 `clip_tips` 僵局且使主干因 `out_deg >= 2` 逃离所有死端桥接器；（c）死端桥接全部位于 `pop_superbubbles` 与 `HaplotypeBubblePhaser` 之前，清理气泡后新露出的死端（如精确重叠 68 bp 的 `40.2k <-> 429bp`）再无机会桥接。
   - **Wave 17.5（桌面端 `fastp` 质控后 tRNA 串联重复区两处断口暴露的引擎脆性）**：桌面端 `1_asm优化` 在 `fastp` 正确切除 tRNA 强茎环发夹区真实接头读穿与 3' 低质尾后，局部 `24%–37.5%` 读段被截短至 `<150 bp`（部分 `<119 bp`），导致该区 `k=119` 覆盖度天然下降 `22%–30%`，暴露出两项纯机制缺陷：（a）断口 1（`509k <-> 387k`）中 4 拷贝串联 tRNA 环体必经喉道 `118-`（总长仅 `119 bp` 即 1 个 k-mer，流守恒已算出 `int_copy=2`）因单 k-mer 深度跌至 `1.33x`（低于 `1.50x` 硬阈值）被误判为单拷贝节点，触发 `ExSpander` 反向汇合检查（`in_deg >= 2 && !is_repeat_node`）用残缺尾窗撞墙断开；（b）断口 2（`387k <-> 60.7k`）为绝对封闭 `1-in / 1-out` 含 3-节点环集群并伴生 2 条低覆盖滑移捷径边（`226-` 0.25x 与 `224+` 0.41x），Wave 17.3 无重访简单路径 DFS 漏掉了真实绕环路径且错误套用多端口防嵌合门禁，导致两段无法打通（桌面端 N50 停在 `509,586 bp`）。

---

## 2. 机理修复清单

- **Wave 17.1 — 封闭串联自环连通性与拷贝数解耦**（[exspander_resolver.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/exspander_resolver.cpp)）：
  - 在 `resolve_tandem_self_loops`（单节点自环与 2-节点串联环）中，当拓扑严格封闭（左右侧翼均为非重复节点且无外部竞争端口）、相邻候选峰值呈单峰短步长（`|best_m - sec_m| == 1` 或 `dm * step_R <= 0.75 * eff_sigma`）、且跨越 `A <-> B` 的 FR 片段对连通似然比 `LLR_link >= 6.0` 且实测片段中位数落在 `mu ± 2*sigma` 内时，将“是否连通”与“相邻拷贝数精确区分”解耦，按联合最大似然 `best_m` 展开。
- **Wave 17.2 — Lander-Waterman `M/D/∞` 断口簇净收益门控**（[bidirected_graph_v2.hpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/bidirected_graph_v2.hpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
  - 在 `evaluate_next_k_support` 中按零双重计数口径精确统计有效读段窗口 `mean_win`，计算 `M/D/∞` 独立低覆盖断口簇期望值 $E[\text{gap\_clusters}] = (G / \text{mean\_win}) \cdot \lambda^2 e^{-\lambda}$ 与可解 `< next_k` 短分支数 `resolvable_k_branches`；当单位点低于固相概率 $P(\text{Pois}(\lambda) < 2) > 0.02$ 且断口簇数超过 `max(20, 2 * resolvable_k_branches)` 时提前停机，防止低覆盖撕裂。
- **Wave 17.3 — 收缩图（Contracted Graph）含短环复合重复集群端口解离**（[exspander_resolver.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/exspander_resolver.cpp)）：
  - 借鉴 SPAdes v4.3.0 / SPlitteR 收缩图思想新增 `resolve_contracted_cyclic_clusters`：将相邻短于锚点阈值 `max(ins.p99, 500)` 且包含内部有向环的重复节点收缩为单一复合集群 `C`，在 `G[C]` 上做有界无重访简单路径枚举（`net_bp < ins.p99`），聚合全外部端口（含竞争端口）的物理片段双层证据（跨全簇单读段 + 跨簇 FR PE），对双向 3x 且 `Delta_LLR >= 4.6` 占优、且片段中位数与简单路径净长一致的长单拷贝端口对 `(I_i, O_o)` 执行**非破坏性克隆桥接与端口解耦**（不删除共享环体，避免误伤未解分支）。
- **Wave 17.4 — 极短系统错毛刺质量压倒、死端短毛刺束桥接与气泡后死端收口**（[bidirected_graph_v2.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/bidirected_graph_v2.cpp)、[deadend_local_assembler.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/deadend_local_assembler.cpp)、[ngcs_unitig_engine.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/ngcs_unitig_engine.cpp)）：
  - `clip_tips`（仅 `!is_meta` 单菌模式）：对挂载于非重复单拷贝锚点的极短死端毛刺（净长 `<= 15 bp`），若存在长兄弟主干且毛刺总 k-mer 支持量不足兄弟的 `1%` 且 `cov <= 2.0 * anchor_cov`，判定为单拷贝位点系统错毛刺并剪除（宏基因组与 2x 重复锚点严格豁免）。
  - `DeadEndLocalAssembler`（`spanning_reads` 与 `local_read_graph`）：将全部出边均为 `< 2*k` 纯死端毛刺的「死端束」长主干端点纳入有效死端候选，放行 `path_len <= 2` 命中毛刺簇的读段召回，并在桥接双向验证通过后同步摘除对应假毛刺簇（未桥接则原样保留）；同时在 `local_read_graph` 预筛中放宽入口探针至 `2 bp` 避免 101 bp 短读段截断误杀。
  - `ngcs_unitig_engine.cpp`：在 `pop_superbubbles` / `HaplotypeBubblePhaser` 之后、`write_gfa` / `ExSpander` 之前，若发生过气泡或相位清理，补跑一轮死端桥接收口（`spanning_reads` + `local_read_graph` + `exact_overlap`）。
- **Wave 17.5 — 环体必经喉道多拷贝判定与封闭 `1-in / 1-out` 含环集群最大似然解离**（[exspander_resolver.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/exspander_resolver.cpp)）：
  - **环体必经喉道多拷贝判定**（`recompute_copy_and_multi`，仅 `!is_meta`）：对非长单拷贝且满足流守恒 `int_copy[u] >= 2`、`cov >= 1.15 * base` 的短分叉节点（`in==1 && out>=2` 或对称），若其唯一单边邻接节点为已确认多拷贝节点且在 4 跳有向 BFS 内成环，将其归类为多拷贝重复节点，避免发夹短读段衰减导致的单 k-mer 误判。
  - **封闭 `1-in / 1-out` 含环重复集群有界重访 + 联合最大似然解离**（`resolve_contracted_cyclic_clusters` 的 `!is_meta && nI==1 && nO==1` 分支）：先剥离边缘纯线性单链挂尾并追溯上下游单拷贝长臂（`L_up/L_dn >= anchor_min_len`），在可辨识性守卫（`L_cov <= 1.5*p99 + 2*sigma`、`max_node_ratio <= 3.5`，防 `TEST 69` 超长 5-拷贝阵列坍塌）下执行覆盖度有界重访 DFS（单节点重访上限 `clamp(ceil(1.35*ratio), 1, 4)`）；在固定物理观测池上计算三项联合对数似然（全路径混合 PE 密度 $\frac{1}{k}\sum p_{\text{ins}}$ 防多圈膨胀 + 全集群 Lander-Waterman 泊松覆盖度 + `sub3/sub4` 读段穿越似然）；最后经次优显著性（`Delta_LL >= 4.0`）、节点拷贝质量守恒与逐割点物理连通性验证（防零 PE 断连融合）后安全克隆桥接并停用封闭集群。

---

## 3. 单元测试与静态门禁结果

- **C++20 原生构建与单元测试**（`scripts/build_ngcs_native.py --test` / `--check`）：
  - 新增 [test_wave17.cpp](file:///f:/NCBI%20blast/src/assembly/ngcs/native/tests/test_wave17.cpp)（`TEST 100–104`）：
    - `TEST 100`：6 bp 短周期 VNTR 封闭自环（`m=7`）精确展开（`8160 == 8160`）+ 零跨对断连负例 + 外部竞争分支防误连负例；
    - `TEST 101`：Lander-Waterman `M/D/∞` 断口簇门控（18.5x PE101 `k=77` 拦截、35x PE150 `k=77` 放行、180x PE150 `k=119` 放行）；
    - `TEST 102`：含 3 节点内部环与低覆盖谷底的复合重复集群收缩图端口解离（两条真染色体 0-N 还原）+ 50/50 均等重组防嵌合负例；
    - `TEST 103`：单拷贝 1-bp 系统错毛刺质量压倒（含宏基因组与 2x 重复锚点双负例）+ 死端短毛刺束有效死端桥接（含活路分支防误摘负例）；
    - `TEST 104`：封闭 `1-in / 1-out` 含 3-节点环 + 15%–20% 滑移重组假捷径 1-loop 精确还原（`8533 == 8533`, `active=1`）+ 零跨簇 PE 断连负例 + 宏基因组亚株保护负例 + `1.33x` 单 k-mer 环体喉道双拷贝 SNP 环精确还原（`7694 == 7694`, `active=1`）。
  - 结果：零编译警告，**`[ALL 105 TEST SUITES PASSED]`**（含 `TEST 69` 5-拷贝 1230 bp 防坍塌回归），主引擎 `tools/runtime/ngcs/ngcs_cxx_engine` 探针校验通过。
- **Python 静态与离线单测门禁**：
  - `ruff check src/assembly/ scripts/build_ngcs_native.py tests/test_ngcs_builtin_migration.py tests/test_benchmark_public_truth.py tests/test_ngcs_wave6_sr.py tests/test_repo_hygiene.py`：`All checks passed!`
  - `npx pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
  - `pytest -m offline tests/test_ngcs_builtin_migration.py tests/test_benchmark_public_truth.py tests/test_ngcs_wave6_sr.py tests/test_static_safety_guards.py tests/test_repo_hygiene.py`：`56 passed`。

---

## 4. WSL 真机跨分布实测验收（严格 0-N）

### 4.1 桌面端同输入（`fastp` 质控版 `1_asm`）与 4 份真实高深度样本跨分布回归（严格 0-N）

| 样本 | 版本 / 引擎 | 耗时 (s) | 峰值 RSS (MB) | Contigs (总 / >=500) | Total bp | **N50** | **最长 Contig** | 环状数 | N 碱基 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `aer_1 (1_asm, fastp 桌面端)` | SPAdes v4.3.0 (`contigs`, 0-N) | - | - | 848 / 53 | 5,270,922 (`>=500`) | 387,190 | 1,818,558 | 0 | 0 |
| `aer_1 (1_asm, fastp 桌面端)` | SPAdes v4.3.0 (`scaffolds`, 含 N) | - | - | 49 / 49 | 5,271,322 | 979,130 | 1,818,558 | 0 | **400** |
| `aer_1 (1_asm, fastp 桌面端)` | NGCS Wave 17.4 (16T, 0-N) | 52.55 | - | 128 / 48 | 5,299,906 | 509,586 | 1,818,400 | 2 | 0 |
| **`aer_1 (1_asm, fastp 桌面端)`** | **NGCS Wave 17.5 (16T, 0-N)** | **51.18** | **1,718.7** | **124 / 46** | **5,299,686** | **986,208 (+93.5%)** | **1,818,400** | **1** | **0** |
| `aer_1 (1_asm, 原始)` | NGCS Wave 16 (12T, 0-N) | 76.89 | 1,528.7 | 129 / 47 | 5,300,250 | 690,417 | 1,359,797 | 1 | 0 |
| **`aer_1 (1_asm, 原始)`** | **NGCS Wave 17.5 (12T, 0-N)** | **54.58** | **1,523.1** | **127 / 46** | **5,300,079** | **986,208 (+42.8%)** | **1,818,400 (+33.7%)** | **1** | **0** |
| `aer_6` (~362x) | NGCS Wave 16 (12T, 0-N) | 109.18 | 2,178.3 | 190 / 34 | 4,434,452 | 263,833 | 1,187,404 | 0 | 0 |
| **`aer_6` (~362x)** | **NGCS Wave 17.5 (12T, 0-N)** | **86.50** | **2,193.7** | **177 / 30 (-4)** | **4,433,323** | **335,843 (+27.3%)** | **1,187,404** | **0** | **0** |
| `aer_28` (~219x) | NGCS Wave 16 (12T, 0-N) | 71.91 | 1,647.9 | 438 / 46 | 4,492,737 | 354,459 | 904,378 | 1 | 0 |
| **`aer_28` (~219x)** | **NGCS Wave 17.5 (12T, 0-N)** | **71.03** | **1,629.8** | **438 / 46** | **4,492,737** | **354,459** | **904,378** | **1** | **0** |
| `phage_025C` | NGCS Wave 16 (12T, 0-N) | 74.90 | 1,785.9 | 4 / 1 | 58,936 | 58,389 | 58,389 | 1 | 0 |
| **`phage_025C`** | **NGCS Wave 17.5 (12T, 0-N)** | **49.19** | **1,777.2** | **4 / 1** | **58,936** | **58,389** | **58,389** | **1** | **0** |

**结构一致性防嵌合核验（`aer_1` Wave 17.5 桌面端 `fastp` 版 vs SPAdes v4.3.0）**：
- `Wave 17.5 #1 (1,818,400 bp, 0-N)` 对 `SPAdes #1 (1,818,558 bp, 0-N)` 每 20 kb 精确 80-mer 检查点：`91/91` 命中、`90/90` 严格单调共线、`0` 倒位/重排；
- `Wave 17.5 #2 (986,208 bp, 0-N)` 对 `SPAdes #2 (979,130 bp, 含 2 处 100N)`：`49/50` 命中（唯一未命中位于 SPAdes N-gap/末端延展区）、`48/48` 严格单调共线、`0` 倒位/重排，且质控版与原始版完全收敛至相同的 `986,208 bp`（较 Wave 17.4 的 `986,074 bp` 精准多还原 1 圈由 5 条 `120->78->295` 读段证实的 134 bp 串联 tRNA 拷贝）。

### 4.2 公开权威真值集 `ecoli_k12_pe100`（`SRR447693`, PE101 ~18.5x, QUAST `--min-contig 500`）

| 引擎 / 版本 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp (>=500) | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS Wave 16 | 21.42 | 647.0 | 197 | 4,551,443 | 40,713 | 40,180 | 98.006 | 1.000 | 1 | 2.26 | 0.15 |
| NGCS Wave 17.4 | 17.30 | 647.3 | 190 | 4,551,368 | 41,574 | 41,341 | 98.007 | 1.000 | 1 | 2.31 | 0.15 |
| **NGCS Wave 17.5** | **16.39** | **650.1** | **187 (-10)** | **4,551,804** | **45,157 (+10.9%)** | **44,467 (+10.7%)** | **98.018** | **1.000** | **1** | **2.33** | **0.15** |
| SPAdes (`--isolate` scaffolds) | 24.07 | 1,060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3.78 | 0.40 |
| SPAdes (`contigs`) | 24.07 | 1,060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3.78 | 0.33 |
| MEGAHIT | 14.94 | 298.4 | 127 | 4,566,426 | 71,735 | 62,543 | 98.321 | 1.000 | 5 | 6.99 | 0.77 |

说明：
- `ecoli_k12_pe100` 经 Wave 17.4 与 Wave 17.5 叠加后，`Contigs (>=500)` 从 `197` 降至 `187`（`-10`），`N50` 从 `40,713` 升至 `45,157`（`+10.9%`），参考基因组对齐真连续性 `NGA50` 从 `40,180` 升至 `44,467`（`+10.7%`），`GF` 升至 `98.018%`，同时 `Mis=1`、`Dup=1.000`、`Indel/100kb=0.15` 保持零退化；`benchmarks/public_truth/summary.json` 与 `summary.md` 已同步更新。
- 剩余 `ecoli_k12_pe100` 低深度断口（约 85 处）经原始读段 13-mer 全召回法医证实：主要是 18.5x PE101 局部仅 1–2x 覆盖且单条跨越读段含 1–10 个 3' 低质错配，NGCS 的 Bloom 过滤器在低 `k` 阶段丢弃 `1x` k-mer 所致（而 SPAdes 保留 `1x` 图边并通过图拓扑剪枝挽救 1x 真桥，但也因此使 `MM/100kb=3.78`、`Indel/100kb=0.33` 显著高于 NGCS 的 `2.31 / 0.15`）。后续若需攻克极低深度（`<20x`）单菌连续性，可在低深度 `k=21` 首阶评估关闭 Bloom 保留 `1x` 无分支真桥并配合图拓扑微气泡清理。
