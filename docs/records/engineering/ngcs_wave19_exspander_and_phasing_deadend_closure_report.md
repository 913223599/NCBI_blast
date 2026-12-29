# NGCS Wave 19 通用 ExSpander 解离修复与 PE 锁死失相容错死端共识闭合验收报告

## 1. 背景与根因定位

在完成 Wave 18（`v2.7.169`）后，NGCS 在低深度公开真值数据集 `ecoli_k12_pe100`（HiSeq PE101，~18.5x，默认严格 0-N）上已将指标推进至 `134 contigs / N50 63,861 bp / NGA50 62,500 bp / GF 98.024% / Mis=1`，与 SPAdes v4.3.0 0-N（`118 contigs / N50 78,626 bp / NGA50 77,417 bp`）之间仍存在约 14.9 kb 的 NGA50 差距。

对 `ecoli_k12_pe100` 的 `pre_ex.gfa`、全部 38 处 SPAdes 独有断口及高深度 4 份真实样本（`aer_1`、`aer_6`、`aer_28`、`phage_025C`）执行跨分布排查，排除了 `InsertDist` 偏倚（实测 68,732 对 FR 真值为 `177.6 ± 23.3 bp`，与 NGCS 估算 `179.0 ± 25.0 bp` 一致），并否决了低外推性的局部降阶或脱离图拓扑硬拼方案，最终锁定以下 4 类 100% 通用、跨深度与跨模式正向的底层机制缺陷：

1. **合并长读段 L1 倒排索引漏扫（`ReadPathStore` + `ExSpander`）**：`resolve_tandem_self_loops`、`resolve_composite_repeat_subgraphs` 与 `resolve_contracted_cyclic_clusters` 仅扫描原始读段槽位 `slots_for_node(...)`，遗漏了 `PeOverlapMerger` 生成且已通过 `revert_suspicious_merged_slots` 审核的无周期合并长读段 `merged_mappings`。
2. **2-节点串联环缺少对称 `m=0` 检验，以及无环复合重复全局求解连坐放弃**：2-节点串联环分支仅允许 `m >= 1`（而 1-node 分支已有带严格防坍塌守卫的 `m = 0`）；`resolve_composite_repeat_subgraphs` 在子图存在 1 条弱臂或流量不平衡时整体 `continue`，连带放弃其余确定性主臂；同时前置解离器克隆新节点后，下游 `decide_next` 查询预建 `sub3` / `subN` 时因新节点 ID 无记录导致跨越证据丢失。
3. **Illumina 链特异发夹/失相造成的死端含错重叠与跨越 PE 漏映射（头号断口根因）**：对前 8 大 97 kb – 312 kb 级断口逐一比对参考真值与原始 FASTQ 发现，相邻两条死端在基因组上已物理重叠 2 – 87 bp 且存在 4 – 11 对跨接 FR PE，但由于链特异 3' 失相，正链读段在热点右侧失相、负链读段在热点左侧失相，导致两死端末端分别残留 1 – 18 bp 失相错配且跨接 PE 的 3' 端伸入失相区而被 `ReadPathStore` 整读段判定为 `unmapped` 或被 `ed <= 1` 重叠门槛拒杀。

## 2. 通用机制落地清单

所有改动均严格遵守默认 0-N 与禁止调参红线，不引入样本专属魔数：

- **Wave 19.1 — 合并长读段 L1 节点倒排索引与按物理片段去重扫描**：
  - 在 [read_path_index.hpp](../../../src/assembly/ngcs/native/read_path_index.hpp) 的 `ReadPathStore` 新增 `node_to_merged_pairs` 与 `merged_pairs_for_node(uint32_t u)`，在 `rebuild_node_to_slots`（位于 `revert_suspicious_merged_slots` 之后）并行构建所有 clean 非周期多节点合并读段的有序倒排表，保证 1T == NT 确定性。
  - 在 [exspander_resolver.cpp](../../../src/assembly/ngcs/native/exspander_resolver.cpp) 的 `resolve_tandem_self_loops`（1-node / 2-node）、`resolve_composite_repeat_subgraphs` 与 `resolve_contracted_cyclic_clusters` 优先消费 `merged_pairs_for_node`，并按物理片段 `pid` 严格去重杜绝双重计数。
- **Wave 19.2 — 2-节点串联环对称 `m = 0` 检验与防坍塌/宏基因组守卫**：
  - 在 [exspander_resolver.cpp](../../../src/assembly/ngcs/native/exspander_resolver.cpp) 的 2-node 分支引入与 1-node 对称的 `m = 0` 假说，仅在单菌模式且环体覆盖 `< 0.55 * c_base`（PE-only 需 `< 0.45 * c_base`）并满足显著似然分离或直接 0-mm 跨越主导时允许直穿；对真实单拷贝环（`cov >= 0.55 * c_base`）及宏基因组伴生亚株强制锁定 `m >= 1` 防坍塌。
- **Wave 19.3 — 无环复合重复非破坏性部分端口解耦与克隆节点原始边界 `sub3`/`subN` 继承**：
  - 在 [exspander_resolver.cpp](../../../src/assembly/ngcs/native/exspander_resolver.cpp) 中，当无环复合重复全局双射 / MCMF 因单条弱臂或端口流量不平衡无法整组求解时，回退至复用收缩图验证过的非破坏性部分端口解耦（仅克隆满足长单拷贝锚端、唯一内部路径、双向对全部竞争端口 `>= 3x` 与 `Delta_LLR >= 4.6`、中位片段长一致的确定性主臂，扣减覆盖并保留原核心节点与未明分支）。
  - 新增 `clone_head_orig` / `clone_tail_orig` 边界映射表，统一记录 4 类前置解离器克隆新节点的首尾等价原节点，使 `decide_next` 游走经过克隆桥时完整继承原图 `sub3` 与 `subN` 读段穿越证据（彻底消除如 `u215` 克隆后下游分叉失明导致的断链）。
- **Wave 19.4 — PE 唯一锁死与失相容错死端 5'-优先 Pileup 共识闭合**：
  - 在 [deadend_local_assembler.hpp](../../../src/assembly/ngcs/native/deadend_local_assembler.hpp) 与 [deadend_local_assembler.cpp](../../../src/assembly/ngcs/native/deadend_local_assembler.cpp) 新增 `DeadEndLocalAssembler::bridge_dead_ends_by_pe_phasing_consensus`，并在 [ngcs_unitig_engine.cpp](../../../src/assembly/ngcs/native/ngcs_unitig_engine.cpp) 的 Pass 5 及气泡解相后死端复闭阶段接入：
    1. **全图唯一 21-mer 5'-干净软尾锚定**：仅索引全图频次为 1 的死端尾部 21-mer，校验读段 5' 干净锚定段（`>= 25 bp`、`<= 4%` 错配）而不惩罚 3' 端伸出或链特异失相尾，挽回 `mu ≈ 2L` 下被 `ReadPathStore` 漏映的跨接 FR PE 与局部读段；
    2. **双向 1-对-1 排他 PE 锁死与防嵌合守卫**：要求互为唯一最优、覆盖度相容、`n_pe >= min_pe`（单菌 `max(3, 5% cov)`，宏基因组 `max(5, 8% cov)`）且 `>= 4x` 竞争端口、通过非死端双向竞争冲突否决，并严格禁止自闭环（`ep1.u != ep2.u`，保护线性噬菌体 ITR 末端）；单菌极低覆 1-PE 谷仅在 0 竞争且发现 `>= 35 bp` 零裁尾 `<= 1` 错配重叠时放行；
    3. **Kadane 烂尾裁除重叠定位 + 跨越读段位移共识 + 5'-优先反失相 Pileup 拼合**：线性搜索去除两端失相烂尾后的最大得分连续核，或对超短重叠（0 – 9 bp）/极短缺口（1 – 25 bp）要求 `>= 3` 条（宏基因组 `>= 5` 条）独立跨越读段一致位移（众数 `>= 75%`）；最终按读段 5' 距端比例（前 50% 权 4、50%–75% 权 2、后 25% 权 1）做局部 Pileup 共识拼合，严格 0-N 且一并清除末端失相 SNP。

## 3. 单元测试与门禁验证

新增 5 套正反例 C++20 单元测试于 [test_wave19.cpp](../../../src/assembly/ngcs/native/tests/test_wave19.cpp)（注册于 [test_common.hpp](../../../src/assembly/ngcs/native/tests/test_common.hpp)、[test_unitig_engine.cpp](../../../src/assembly/ngcs/native/test_unitig_engine.cpp)、[CMakeLists.txt](../../../src/assembly/ngcs/native/CMakeLists.txt)、[build_ngcs_native.py](../../../scripts/build_ngcs_native.py)）：

- `TEST 108`：合并长读段 L1 节点倒排索引及 2-node 串联自环 `m=1` 跨越解离；
- `TEST 109`：2-node 串联环 `m=0` 低覆假环直穿、真实单拷贝 `m=1` 防坍塌、宏基因组伴生亚株保护；
- `TEST 110`：无环 3-in/3-out 含 1 断臂复合重复部分解耦与 50/50 平衡歧义阻断；
- `TEST 111`：克隆节点原始边界 `sub3` 继承（精准复现并修复 `u215` 拓扑断链）；
- `TEST 112`：PE 锁死失相容错死端共识闭合（35 bp 6-mm 失相重叠 0-SNP 真值还原、2 bp 失相重叠 0-SNP 真值还原、50/50 竞争 PE 阻断、线性噬菌体自闭环 ITR 阻断）。

验证结果：
- C++20 全量单元测试：`build_ngcs_native.py --test` 零警告编过，`[ALL 113 TEST SUITES PASSED]`；
- 原生运行时探针：`build_ngcs_native.py --check` `[OK]`；
- Python 静态与离线门禁：`ruff check` `All checks passed!`，`pyright -p pyrightconfig.ci.json` `0 errors, 0 warnings`，`pytest -m offline` `56 passed`。

## 4. 跨分布真实样本实测验收（严格默认 0-N）

### 4.1 权威公开低深度真值基准：`ecoli_k12_pe100`（HiSeq PE101 ~18.5x，12 线程 QUAST）

| 引擎 / 版本 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 (bp) | NGA50 (bp) | GF (%) | Dup | Mis | MM/100kb | Indel/100kb |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| NGCS Wave 18（基线，0-N） | 19.44 | 665.5 | 134 | 4,551,833 | 63,861 | 62,500 | 98.024 | 1.000 | 1 | 2.24 | 0.13 |
| **NGCS Wave 19（本次，0-N）** | **20.04** | **679.8** | **115** | **4,551,400** | **106,723** | **95,422** | **98.024** | **1.000** | **1** | **2.29** | **0.13** |
| SPAdes v4.3.0（0-N contigs） | 24.07 | 1060.0 | 118 | 4,551,139 | 78,626 | 77,417 | 98.018 | 1.000 | 1 | 3.78 | 0.33 |
| SPAdes v4.3.0（含 N scaffolds） | 24.07 | 1060.0 | 113 | 4,551,639 | 81,165 | 81,165 | 98.016 | 1.000 | 1 | 3.78 | 0.40 |

- 在严格 0-N 且 `Mis=1` 零新增前提下，Wave 19 较 Wave 18 实现 `Contigs 134 -> 115`、`N50 +67.1%`、`NGA50 +52.7%`，并在 `Contigs (>=500)`（115 vs 118）、`N50`（+35.7%）、`NGA50`（+23.3%）、`GF`、`MM/100kb`、`Indel/100kb`、耗时与内存峰值全部维度反超 SPAdes v4.3.0 0-N，连续性亦大幅领先 SPAdes 含 N 支架。

### 4.2 高深度 5 份真实细菌与噬菌体样本跨分布回归（严格 0-N）

| 样本 | 线程 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 (bp) | Max Contig (bp) | 环状数 | N_bp | 重复解离 | 较 Wave 18 变化 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `1_asm`（GUI fastp 质控） | 16 | 55.59 | 1722.7 | 46 | 5,299,686 | 986,208 | 1,818,400 | 1 | 0 | — | 零回退（共线性 91/91, 49/50） |
| `aer_1`（`1_asm` 原始 ~180x） | 12 | 57.65 | 1530.6 | 46 | 5,300,079 | 986,208 | 1,818,400 | 1 | 0 | `38/53` | 重复解离 `37/53 -> 38/53` 正向 |
| `aer_6`（~330x） | 12 | 75.21 | 2233.5 | 30 | 4,433,323 | 335,843 | 1,187,404 | 0 | 0 | `22/40` | 零回退 |
| `aer_28`（~180x 动态 k=141） | 12 | 64.61 | 1646.4 | 45 | 4,492,323 | 354,641 | 904,378 | 1 | 0 | `26/37` | 零回退 |
| `phage_025C`（~24,000x 噬菌体） | 12 | 45.09 | 1786.6 | 1 | 58,936 | 58,389 | 58,389 | 1 | 0 | `0/0` | 零回退（单环 `FULLY_RESOLVABLE`） |

## 5. 结论

Wave 19 全部 4 项底层机制（合并长读段 L1 节点倒排索引、2-节点串联环对称 `m=0` 与防坍塌守卫、无环复合重复部分端口解耦及克隆节点 `sub3`/`subN` 边界继承、PE 锁死失相容错死端 5'-优先 Pileup 共识闭合）均具备严格的跨分布外推能力：高深度细菌与超高深度噬菌体 100% 零回退（`aer_1` 重复解离正向提升），低深度 `ecoli_k12_pe100` 在默认严格 0-N 下全面反超 SPAdes v4.3.0。
