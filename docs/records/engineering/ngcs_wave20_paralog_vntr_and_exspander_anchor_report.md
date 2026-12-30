# NGCS Wave 20 旁系重复气泡质量守恒、复合重复同向环臂端口与 ExSpander 锚定修复验收报告

## 1. 背景与法医根因定位

在完成 Wave 19（`v2.7.170`）后，针对真实高深度细菌样本 `43_asm`（5.17 Mb）、`1_asm`（5.28 Mb）、`5_asm`（4.49 Mb）与 SPAdes v4.3.0 的全序列及 GFA 逐一断口比对，以及公开低深度真值 `ecoli_k12_pe100`（~18.5x PE101）的跨分布排查，确认了以下两类性质截然不同的差异：

### 1.1 严守信息论底线的不可辨识边界（拒绝盲目猜测）
- `43_asm` 中 `u351`（876 bp，`2x` 接 3,359 bp `u177` 同向环）与 `u323`（1,265 bp，`3.8x` 接 1,333 bp `u488` `2.6x` 环）均远超文库可辨识插入长度（`314 ± 62 bp`，`p99 ≈ 460 bp`）。在 `len(R) > p99` 下，串联整合（`A->R->L->R->B`）与独立环状分子（`A->R->B + circ(R->L)`）具有完全一致的拓扑、拷贝数与短读段分布，信息论严格不可辨识；SPAdes 在 `NODE_23` 上实际将 ~3 拷贝串联环错误塌缩为 1 拷贝。NGCS 在此处保持安全断开是正确行为。
- `43_asm` `NODE_8` 末端的 `u190`（720 bp，`2x`）属于 1.9 kb 长重复复合体（`u190 -> u30 -> u280`）的共享入口，裁回单拷贝边界同样避免误归属。

### 1.2 4 项 100% 通用底层算法根因缺陷
1. **多拷贝不完美重复内真旁系 SNP 气泡在 ExSpander 前被提前压平（`bidirected_graph_v2.cpp`）**：`pop_bubbles` 与 `pop_superbubbles` 在 `post_pe=true`（实际早于 ExSpander 执行）时仅依据 `ed <= 2 && ratio < 0.65` 弹除次臂，未核对侧翼与气泡总深度的拷贝数质量守恒。在 `1_asm` `NODE_7`（126.4 kb）中，`u21`（418 bp，`2x`）实际包含两条真旁系拷贝（`u21_c1 AC` 174x vs `u21_c2 CT` 234x，在 `k=119` 局部波动至 `27/40 ≈ 0.62`），压平后将原本各有 26–75 对 PE 的 4 段短桥塌缩成 441/494 bp 零 PE 黑洞，并篡改 2 个真实旁系 SNP。
2. **纯菌单拷贝主干孤立封闭二臂结构 Indel/VNTR 气泡缺少质量守恒主峰收敛与高-k 物理量纲换算（`bidirected_graph_v2.cpp`）**：在 `43_asm` `NODE_5`（315.7 kb）中，`u142`（216 kb，`1.12x`）与 `u81`（17.8 kb，`1.13x`）之间为严格孤立的二臂 171 bp VNTR 拷贝数多态气泡（`u355` 335 bp 占 68.4%，`u116` 164 bp 占 31.6%，两臂之和 `1.03x` 严格守恒于单拷贝侧翼）。旧逻辑受 `len_diff`/`ratio < 0.35` 限制，且 `!is_meta` 下未对高 `k`（如 `k=141`）的 `k-mer` 深度做保守物理读段量纲换算，将真实 `z ≈ 5.47` 低估为 `2.22 < 3.0`。
3. **无环复合重复子图一刀禁止长单拷贝同向环臂端口（`exspander_resolver.cpp`）**：`resolve_composite_repeat_subgraphs` 在第 2281 行无条件拒绝 `I_ports` 与 `O_ports` 共享同一有向节点 `U`，导致 `1_asm` `NODE_26`（`C={u70-, u136-, u144+}`，`u7-` 长 2,422 bp 同时充当 `O_port` 与 `I_port`）被 DAG 与含环两类解析器互相拒收。
4. **ExSpander `decide_next` 存在两处跨拷贝投票污染漏洞（`exspander_resolver.cpp`）**：
   - 当 `P[end-2]` 本身是重复节点且多跳 `subN` 未命中时，代码落入 `else` 分支盲目消费无单拷贝锚定的 `sub3(REPEAT, REPEAT, c)`，将另一旁系拷贝的局部读段流量错误归因到当前路径（直接引发低深度 `ecoli_k12_pe100` `ngcs_u50` 1.74 Mb 跨拷贝误拼）；
   - 当当前分叉节点 `curr` 未被标为多拷贝（`!curr_is_rep`）时，上游窗口 `W(P)` 中所有多拷贝重复节点仍被放行投票（`if (curr_is_rep && is_repeat_node(hw.nd.u))`），污染下游分叉选择；同时环喉道多拷贝 BFS 仅搜 4 跳，遗漏内嵌 1 个 SNP 气泡的 5–6 跳重复环（如 `1_asm` `u312`、`43_asm` `u361`）。

## 2. Wave 20 通用机制实现清单

所有改动严格遵守默认 0-N 与禁止调参红线，完全由覆盖度质量守恒与图拓扑第一性原理推导：

- **Wave 20.1a — 低拷贝（2x–3x）不完美重复真旁系气泡保护（[bidirected_graph_v2.cpp](../../../src/assembly/ngcs/native/bidirected_graph_v2.cpp)）**：
  - 在 `pop_bubbles` 与 `pop_superbubbles`（`!is_meta && post_pe`）计算连通分量长度加权中位深度 `comp_med`。
  - 当两端侧翼均达多拷贝（`>= 1.35 * comp_med`）、两臂之和构成多拷贝（`>= 1.40 * comp_med`）、次臂达单拷贝级深度（`>= 0.45 * comp_med` 且 `>= 5.0`）、且处于真低拷贝旁系区间（`ratio >= 0.35 && hi_cov <= 2.50 * comp_med`，确保 10x 高拷贝重复上 5% 测序错误照常弹出）时，禁止提前压平次臂，完整保留旁系 SNP 供 ExSpander 锚定解离。
- **Wave 20.1b — 纯菌单拷贝主干孤立封闭二臂结构 Indel/VNTR 主峰收敛（[bidirected_graph_v2.cpp](../../../src/assembly/ngcs/native/bidirected_graph_v2.cpp)）**：
  - 仅在 `!is_meta && post_pe` 下，对严格孤立封闭二臂气泡（`paths.size()==2`、`out_deg(src)==2 && in_deg(exit)==2`、内部节点互不相交且严格 1-in 1-out、两端侧翼均 `>= max(2k, 500)` 且位于单拷贝区间 `[0.65, 1.45] * comp_med`、两臂之和严格守恒于单拷贝侧翼 `[0.75, 1.35] * flank_mean` 且 `<= 1.45 * comp_med`），使用保守物理独立读段缩放下界 `eff_scale = clamp(L / (L - k + 1), 1.0, 4.0)` 计算 `z_cov`；仅当主臂显著占优（`ratio < 0.65`、`hi >= 0.55 * flank_min`、`z_cov >= 3.0`）时收敛至优势主峰并将次臂覆盖度守恒加回主臂节点。宏基因组、50/50 均衡多态与 2x 重复劈裂均严格拒绝。
- **Wave 20.2 — 无环复合重复子图支持长单拷贝同向环臂端口（[exspander_resolver.cpp](../../../src/assembly/ngcs/native/exspander_resolver.cpp)）**：
  - 在 `resolve_composite_repeat_subgraphs` 中，当同一有向节点 `U` 同时出现在 `I_ports` 与 `O_ports` 时，若 `!is_repeat_node(U.u)` 且 `len(U) >= max(anchor_min_len, ceil(ins.p99 + eff_sigma))`（5' 入口与 3' 出口在物理插入片段上完全解耦），允许放行进入全局置换 / MCMF / 部分端口解耦；
  - 严格禁止自环配对（`I_ports[ii] == O_ports[oi]` 跳过 / 容量置 0），并在 Layer 2 跳过单节点内部常规 FR PE 对，防止 `U` 内部读段污染跨簇竞争统计。
- **Wave 20.3 — ExSpander 单拷贝锚定纯化与环喉道探测补齐（[exspander_resolver.cpp](../../../src/assembly/ngcs/native/exspander_resolver.cpp)）**：
  - 在 `decide_next` 与 `verify_reverse_symmetry` 禁止消费 `is_repeat_node(P[end-2].u)` 的无单拷贝锚定 `sub3(REPEAT, REPEAT, c)`；
  - 在 `decide_next` 三处 `W(P)` 投票循环中统一改用 `if (is_repeat_node(hw.nd.u)) continue;`，彻底封杀上游多拷贝重复节点污染下游分叉选择；
  - 将环喉道多拷贝 BFS 深度从 4 放宽至 8（上限 64 节点），使内嵌 SNP 气泡的短重复环喉道节点正确归类为多拷贝。

## 3. 单元测试与门禁验证

新增 4 套正反例 C++20 单元测试于 [test_wave20.cpp](../../../src/assembly/ngcs/native/tests/test_wave20.cpp)（注册于 [test_common.hpp](../../../src/assembly/ngcs/native/tests/test_common.hpp)、[test_unitig_engine.cpp](../../../src/assembly/ngcs/native/test_unitig_engine.cpp)、[CMakeLists.txt](../../../src/assembly/ngcs/native/CMakeLists.txt)、[build_ngcs_native.py](../../../scripts/build_ngcs_native.py)）：

- `TEST 113`：2x 不完美重复 2-SNP 旁系气泡保护（`pop_superbubbles` & `pop_bubbles`）、端到端 ExSpander 双路解离与 1x 单拷贝错误气泡清理验证；
- `TEST 114`：高-k（`k=141`）保守物理量纲下 68/32 单拷贝 VNTR 气泡主峰收敛，及 50/50 均衡、2x 重复劈裂、宏基因组三项拒绝守卫；
- `TEST 115`：3-in/3-out 复合无环重复子图长单拷贝同向环臂端口 `U` 全局解离与 50/50 歧义阻断；
- `TEST 116`：10x 超高拷贝重复 5% 测序错误气泡照常弹除，及无单拷贝锚定 `sub3(REPEAT, REPEAT, c)` 跨拷贝嵌合阻断。

门禁结果：
- C++20 单元测试与运行时校验：`build_ngcs_native.py --test` 零警告编过，**`[ALL 117 TEST SUITES PASSED]`**；`build_ngcs_native.py --check` `[OK]`；
- Python 静态与离线单测：`ruff check src/assembly/ngcs` `All checks passed!`，`pyright -p pyrightconfig.json scripts/build_ngcs_native.py` `0 errors, 0 warnings`，`pytest`（`test_repo_hygiene.py`、`test_static_safety_guards.py`、`test_core_layer_and_task_db.py`、4 个 NGCS 套件）共 **80 passed**。

## 4. 跨分布实测与权威真值基准验收（12 线程，严格默认 0-N）

### 4.1 真实高深度细菌样本对比（`>= 500 bp` 口径，全量 0-N）

| 样本 | 版本 / 引擎 | Contigs (>=500) | Total bp (>=500) | N50 (bp) | N90 (bp) | Max Contig (bp) | 环状数 | N_bp | 关键断口与 BWA 审计结论 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `43_asm` | Wave 19 (基线) | 43 | 5,168,266 | 1,360,272 | 107,204 | 1,539,350 | 0 | 0 | `NODE_5` 断为 216k+107k |
| **`43_asm`** | **Wave 20 (本次)** | **41 (-2)** | **5,168,741** | **1,360,272** | **116,756** | **1,750,990 (+212k)** | **0** | **0** | `NODE_5` 全贯通（323 kb，保留 68.4% 主峰 `u355`，`0.0%` soft-clip）；新增 1.75 Mb 接缝获 89 对 PE / 60 对 MAPQ>=20（`p50=325 bp`）铁证；BWA 全库正常配对率升至 `98.79%` |
| `43_asm` | SPAdes v4.3.0 | 37 | 5,160,679 | 886,696 | 100,247 | 1,362,095 | — | 400 | 含 400 N；`NODE_5` 误选 31.6% 次峰致 22.2% soft-clip；`NODE_23` 串联重复塌缩 |
| `1_asm` | Wave 19 (基线) | 46 | 5,280,108 | 986,208 | 77,927 | 1,818,400 | 1 | 0 | `NODE_7` 断 3 段、`NODE_26` 断 2 段 |
| **`1_asm`** | **Wave 20 (本次)** | **40 (-6)** | **5,282,192** | **986,208** | **80,514** | **1,818,400** | **1** | **0** | **`NODE_7` (126,400 bp) 与 `NODE_26` (8,510 bp -> 13,228 bp) 100.000% 全贯通**，保留全部旁系 SNP；BWA 桥区软剪切 `0.1% / 0.3%`，全库正常配对率升至 `98.44%` |
| `1_asm` | SPAdes v4.3.0 | 49 | 5,273,907 | 979,130 | — | — | — | 400 | contigs 比 NGCS Wave 20 多 9 条且含 400 N |
| `5_asm` | Wave 19 (基线) | 44 | 4,491,200 | 195,835 | 73,540 | 665,924 | 0 | 0 | 回归基线 |
| **`5_asm`** | **Wave 20 (本次)** | **43 (-1)** | **4,491,182** | **195,835** | **77,140** | **665,924** | **0** | **0** | 零回退且 Contigs 再减 1、N90 提升 +3.6 kb |

### 4.2 跨分布权威真值基准 QUAST 验收（低深度 / 极端高重复高 GC / 巨型与普通噬菌体，严格 0-N）

| 真值数据集 | 引擎 / 版本 | Contigs (>=500) | N50 (bp) | NGA50 (bp) | GF (%) | Mis | Loc | MM/100kb | Indel/100kb | Unaligned (bp) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `ecoli_k12_pe100` (~18.5x PE101) | Wave 19 (基线) | 115 | 106,723 | 95,422 | 98.024 | 1 | 2 | 2.29 | 0.13 | 507 |
| **`ecoli_k12_pe100` (~18.5x PE101)** | **Wave 20 (本次)** | **118** | **106,723** | **95,422** | **98.013** | **1** | **2** | **2.00 (-12.7%)** | **0.09 (-30.8%)** | **0 (-507)** |
| `ecoli_k12_pe100` (~18.5x PE101) | SPAdes v4.3.0 (0-N) | 118 | 78,626 | 77,417 | 98.018 | 1 | 2 | 3.78 | 0.33 | — |
| **`B. pertussis Tohama I` (GC 67.7%, >200 IS481)** | **Wave 20 (本次)** | **263** | **22,565** | **20,880** | **94.250** | **0** | **0** | **0.00** | **0.00** | **0** |
| **`Ralstonia` jumbo phage (225.6 kb)** | **Wave 20 (本次)** | **1** | **225,623** | **225,623** | **99.993** | **0** | **0** | **0.00** | **0.00** | **0** |
| **`Staph` phage (129.5 kb)** | **Wave 20 (本次)** | **1** | **129,464** | **129,464** | **99.983** | **0** | **0** | **0.00** | **0.00** | **0** |

## 5. 结论

Wave 20 通过覆盖度质量守恒对称重构（保护低拷贝真旁系 SNP 气泡 + 收敛单拷贝封闭二臂 VNTR 主峰）、无环复合重复长单拷贝同向环臂端口解离、以及根治 `decide_next` 无锚定 `sub3(REPEAT, REPEAT, c)` 与上游重复节点投票污染，在严格 0-N 且零新增 Misassembly 前提下，实现了 `1_asm` 全量 3/3 断口原生闭环（`46 -> 40` contigs）、`43_asm` 打通 323 kb 主峰 VNTR 主干与 1.75 Mb 超级主干（`43 -> 41` contigs，`max +212 kb`）、`5_asm` 零回退再减 1 contig，且低深度 `ecoli_k12_pe100` 错配/Indel/未对齐碱基全面下降、高重复 `B. pertussis` 与两株噬菌体保持绝对 0 误拼与 0 碱基错配。
