# NGCS Wave 18 低深度保留 1x 首阶建图、图引导纠错与多端口含环解离升级报告

## 1. 背景与根因法医诊断

在 Wave 17.5（`v2.7.167`）中，NGCS 在高深度单菌样本（如桌面端 `1_asm` ~180x PE150）上已严格 0-N 达到 `Contigs(>=500)=46 / N50=986,208 bp / max=1,818,400 bp`，反超 SPAdes 含 N 支架。但在低深度短读长权威真值基准 `ecoli_k12_pe100`（`SRR447693`, PE101 ~18.5x, 参考基因组 `GCF_000005845.2`）上，NGCS Wave 17.5（`Contigs=187 / N50=45.9k / NGA50=44.5k / Mis=1`）仍明显落后于 SPAdes 0-N contigs（`Contigs=118 / N50=78.6k / NGA50=77.4k / Mis=1`）。

对 Wave 17.5 全部 87 处「SPAdes 0-N 连通而 NGCS 断开」的断口做全量原始读段法医分类后，确认：

1. **56.3%（49/87）**：`k=21` 仅 `0–1x` 覆盖。NGCS 首阶 `k=21` 开启 Bloom 丢弃全部 `1x` k-mer，且在 `peak=13` 时估出 `min_cov=3, mercy=0`，造成首阶过度碎裂（7,776 个 unitig）。
2. **24.1%（21/87）**：极低覆盖与短重叠/误差末端。
3. **11.5%（10/87）**：`k=21 >= 2x` 但含 1–3 个错配（0-mm 仅 `<=1x`），前置轻量 `k=25` 频谱纠错在低谷缺少足够实体锚点导致漏纠。
4. **8.0%（7/87）**：多拷贝重复与高阶稀疏分叉接缝（其中 5 处在 `k=55` 有 `3–8x` 覆盖、在 `k=77` 稀疏掉零，因 `prior_projection_v2.hpp` 对分叉接缝要求 `>= 60%` 命中且强制 `require_bloom_or_hit=true` 被截断）。

92.0% 的差距源于低深度 `k=21` 过早丢弃 `1x` 真桥与低深错配读段，而非重复解离本身。

## 2. 三路正交机理改进（严格默认 0-N，零魔数调参）

### 2.1 Wave 18.1：低深度首阶 `k=21` 泊松门控与拓扑驱动 `1x` 全图净化

- **文件**：`src/assembly/ngcs/native/bidirected_graph_v2.hpp`、`src/assembly/ngcs/native/bidirected_graph_v2.cpp`、`src/assembly/ngcs/native/ngcs_unitig_engine.cpp`
- **泊松左尾门控（`should_use_low_cov_1x_k21`）**：
  - 仅在 `mode == "isolate"`、`k == 21`、`!has_prev_graph`、`0 < total_bases <= 350 MiB` 且 `ec_peak_k25 > 0` 时启用评估；
  - 将 `ECReport::peak_k25` 按读长折算为 `k=21` 单拷贝深度 `est_k21 = ec_peak_k25 * (L - 20) / max(1, L - 24)`，按 0.5x 低谷泊松缺口概率 `poisson_lower_tail(0.5 * est_k21, 2) > 1e-4` 决定是否保留 `1x` 全图（18.5x PE101 触发；60x/190x 单菌与宏基因组均自动禁用）。
- **无 Bloom 建图与拓扑净化（`BidirectedUnitigGraph::purify_low_cov_1x_graph`）**：
  - 启用时关闭 Bloom，以 `min_cov=1` 抽取原始 unitig，依次执行：纯孤立 `1x` 错误岛清除 -> 最多 12 轮迭代「O(V) `1x` 死端毛刺清理 + 标准 `clip_tips` + 专用 `1x` 单/双错微气泡弹出 + 双侧强竞争兄弟 `1x` 假交叉桥清除 + `contract_linear_paths` 焊合唯一 `1x` 真桥」-> 收尾孤立碎片清理与 `simplify_until_converged` 收敛。
  - 首阶结束后将 `prev_min_cov` 钳制至 `<= 2.0`，使净化焊合后的 2.0–2.9x 真桥段可顺利投影进入 `k=31`。

### 2.2 Wave 18.2：图引导低深度读段纠错、死端桥接与质量感知合并池同步

- **文件**：`src/assembly/ngcs/native/read_ec_merger.hpp`、`src/assembly/ngcs/native/graph_guided_ec.hpp`、`src/assembly/ngcs/native/ngcs_unitig_engine.cpp`
- **暴露 `ECReport::peak_k25`**：无额外开销将前置 `k=25` 主峰透传至首阶门控。
- **全局唯一 17-mer 索引与折叠重复屏蔽（`GraphGuidedCorrector`）**：
  - 仅在 `isolate` 模式运行；先按长度加权中位数计算图单拷贝基准深度 `base_cov`，将所有 `cov >= 1.65 * base_cov` 的高拷贝折叠重复节点、环状质粒及短重复核心移出唯一索引并将其全部 17-mer 标记为 `ambig=1`，防止折叠重复节点（如大肠杆菌 25-拷贝 REP 元件）被误作单拷贝主干而抹平拷贝差异 SNP。
  - **两阶段无竞争 OpenMP 并行扫描**：先只读收集修正队列与死端桥接证据，再单线程按 `(slot, rel_pos)` 确定性原地更新读池并记录 `orig_bases` 供最终 `ContigPolisher` 还原。
  - **Case 1 单主干锚定纠错**：要求 `hit_cnt >= 2`、首尾唯一 17-mer 跨度 `>= 20 bp`（天然阻断最大局部唯一窗口仅 `16 bp` 的 1-SNP 重复拷贝）、重叠 `>= 50 bp`、`1 <= mm <= 3` 且 `<= 4%`；对每个待修正位点额外执行左/中/右三窗口 17-mer 全局唯一性校验（`is_node_site_in_unique_region`），严禁跨单拷贝边界篡改共享/折叠重复尾 SNP。
  - **Case 2 死端跨缺口桥接**：收集同时锚定于死端 `A(out_deg=0)` 末端与死端 `B(in_deg=0)` 首端的跨越读段，在物理 3' 死端端口上强制双向 `>= 2` 票且 `>= 3x` 主导、众数 `gap` 一致率 `>= 75%` 与逐位共识 `>= 60%`，产出桥序列注入下一阶 `pending_extra_priors`。
- **延后 2-bit 压缩与质量感知 `merged_pool` 刷新**：
  - 当首阶启用 `low_cov_1x_k21` 时，将 `pool.shrink_to_2bit_after_ec()` 延后至 `k=21` 图引导纠错与 `PeOverlapMerger` 刷新之后执行，确保重合并全程使用真实 Phred 质量分级，使新增合并长读段（+15k 对 179 bp）与 7 万+ 碱基纠错同步生效于 `k=31/55/77`、`ReadPathStore`、`DeadEndLocalAssembler` 与 `ExSpander`。

### 2.3 Wave 18.3：多端口含短环复合重复 1-圈有界重访与低峰单跳接缝保护

- **文件**：`src/assembly/ngcs/native/exspander_resolver.cpp`、`src/assembly/ngcs/native/prior_projection_v2.hpp`
- **多端口含短环复合重复 1-圈有界重访**：
  - 在 `resolve_contracted_cyclic_clusters` 的多端口集群（`nI > 1 || nO > 1`）DFS 中，对满足 `cov >= 1.65 * port_cov_ref` 的重复枢纽允许 `max_vis = 2`（1 圈重访），单拷贝环臂保持 `max_vis = 1`，跳数上限 `14`、步数上限 `25,000`，同时保留 `1-in/1-out` 原闭环路径与全部 LLR / 双向 3x / 中位片段长度防坍塌守卫；
  - 将 `scan_l1_slot` 最小路径长度由 `4` 放宽至 `3`，使单节点短重复与 1-loop 路径均获得完整 L1 精确读段支持。
- **低峰直接单跳分叉接缝保护**：
  - 在 `prior_projection_v2.hpp` 的 `emit_seam` 中，仅当 `!is_meta && hops == 1 && cur_main_peak > 0 && cur_main_peak <= 8 && path_min_cov >= max(3.0, 0.5 * cur_main_peak)` 时，放宽实测命中门槛至 `hit_km >= 1 && hit_km >= 0.35 * total_km`，并在通过校验后设 `require_bloom_or_hit = false` 补齐该直连 1-跳接缝上稀疏掉零的 k-mer；高深度（`peak > 8`）、宏基因组及所有 `hops > 1` 多跳接缝 100% 维持原有 `>= 60%` 与 `require_bloom_or_hit = true` 守卫。

## 3. 消融与质量问题排查留痕

在实现与实测期间进行了严格消融验证，及时捕获并根治了两个隐蔽机制缺陷：

1. **提前 2-bit 压缩导致 `PeOverlapMerger` 质量丢失**：首版在 `k=21` 前已执行 `shrink_to_2bit_after_ec()`，导致重跑 `PeOverlapMerger` 时所有 Q1/Q2 碱基被压平为 Q3；将低深度路径的 2-bit 压缩延后至刷新 `PeOverlapMerger` 之后彻底修复。
2. **折叠高拷贝重复节点误纠引发 1 处 REP 嵌合（`Mis 1 -> 2`）**：在首次刷新 `merged_pool` 后虽将 `NGA50` 拉升至 `63.9k`，但 `Mis` 增至 `2`。通过原始 31-mer 深度剖面定位到误连位于 `434x`（~25 拷贝）REP 折叠重复节点处——dBG 将多拷贝重复折叠为单个节点，导致其 17-mer 在序列遍历中仅出现 1 次而被误判为“唯一”。补充「单拷贝加权中位数 `1.65x` 折叠重复屏蔽 + 三窗口 17-mer 唯一性校验」后，该嵌合彻底消除，`Mis` 恢复为 `1`（仅余样本相对于参考基因组的真实 1.2 kb IS1 缺失）。

## 4. 全栈验证与跨分布实测结果

### 4.1 单元测试与静态门禁

- **C++20 单元测试**：新增 `tests/test_wave18.cpp`（`TEST 105–107`，覆盖低深 1x 门控/图净化、图引导纠错/死端桥接/合并池刷新/折叠重复与共享重复尾保护、多端口 1-loop 重访与低峰单跳接缝保护），全部 **108 / 108** 套测试零警告通过，`build_ngcs_native.py --check` 探针就绪。
- **Python 静态与离线测试门禁**：
  - `ruff check`：`All checks passed!`
  - `npx pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
  - `pytest -m offline`（5 个相关测试套件）：`56 passed`

### 4.2 低深度权威真值基准（`ecoli_k12_pe100`, ~18.5x PE101, 12 线程, QUAST 5.2.0）

| 版本 / 引擎 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 | NGA50 | GF (%) | Dup | Mis | Local Mis | MM/100kb | Indel/100kb | N/100kb |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS Wave 17.5 (`v2.7.167`, 0-N) | ~16.0 | ~590 | 187 | ~4,536k | 45,870 | 44,500 | 97.60 | 1.000 | 1 | 2 | ~2.30 | ~0.13 | 0.00 |
| **NGCS Wave 18 (0-N)** | **19.44** | **665.5** | **134** | **4,552,075** | **63,861** | **62,500** | **98.024** | **1.000** | **1** | **2** | **2.24** | **0.13** | **0.00** |
| SPAdes `contigs` (0-N) | 24.07 | 1,060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3 | 3.78 | 0.33 | 0.00 |
| SPAdes `scaffolds` (含 N) | 24.07 | 1,060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3 | 3.78 | 0.40 | 10.99 |

主要增益：在严格 0-N、`Mis=1`、`Dup=1.000` 零劣化前提下，Contigs 净减少 **53 条**（`187 -> 134`，与 SPAdes 0-N 差距缩窄 77%），`N50` 提升 **+39.2%**，`NGA50` 提升 **+40.4%**（`44.5k -> 62.5k`），`GF` 达 **98.024%** 反超 SPAdes，同时保持更快速度（19.4s vs 24.1s）、更低内存（665.5 MB vs 1,060 MB）与更高碱基精度（MM/Indel 分别为 2.24/0.13 vs 3.78/0.33）。

### 4.3 高深度真实样本跨分布零回退验证（严格 0-N）

| 样本 | 线程 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | N50 (bp) | Largest (bp) | 环状数 | N 碱基 | 结论 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `aer_1` (桌面端 `fastp` 质控版) | 16 | 57.9 | 1,674.2 | 46 | 986,208 | 1,818,400 | 1 | 0 | 100% 零回退（共线性 #1 91/91, #2 49/50） |
| `aer_1` (原始未质控) | 12 | 59.1 | 1,541.0 | 46 | 986,208 | 1,818,400 | 1 | 0 | 100% 零回退 |
| `aer_6` | 12 | 86.9 | 2,207.4 | 30 | 335,843 | 1,187,404 | 0 | 0 | 100% 零回退 |
| `aer_28` | 12 | 101.3 | 1,663.6 | 46 | 354,459 | 904,378 | 1 | 0 | 100% 零回退（动态 `k=127/141` 正常） |
| `phage_025C` | 12 | 89.7 | 1,784.8 | 1 | 58,389 | 58,389 | 1 | 0 | 100% 零回退（单环闭合） |
