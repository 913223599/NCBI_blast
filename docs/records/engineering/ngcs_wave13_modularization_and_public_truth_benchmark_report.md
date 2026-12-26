# NGCS Wave 13 模块化拆解、废弃清理与公开权威真值基准报告

## 1. 背景与目标

本轮执行工程审视提出的优先级 1 与优先级 3：

1. **方向 1（工程拆解止血）**：将 C++20 三个超大单文件零逻辑改动拆分为独立编译单元并升级并行增量编译；清理 6 个零外部引用的早期 Python 短读长原型；将 `--meta-consensus` 参数全链路打通至 CLI、`AssemblerStep` 与桌面端前端配置页。
2. **方向 3（建立公开权威真实真值基准）**：构建可复现、安全受控的公开真实测序评测脚本与离线单测，并在 12 线程 WSL 环境下执行 NGCS vs SPAdes vs MEGAHIT 统一 QUAST 对比。

本轮不修改 `version.json`（保持 `2.7.147`），不针对评测样本做任何算法调参或修补。

---

## 2. 方向 1：C++20 拆解、增量编译、清理与参数透传

### 2.1 C++20 巨型文件模块化拆分（零算法改动）

| 原文件（拆前） | 拆后门面/入口行数 | 拆分出的模块与精确行数 |
|---|---:|---|
| `compact_dbg_v2.hpp`（7,492 行） | 11 | `dbg_containers_io.hpp` (1,778)、`kmer_table_v2.hpp` (2,513)、`bidirected_graph_v2.hpp` (297) / `.cpp` (2,343)、`prior_projection_v2.hpp` (614) |
| `path_expander_phasing.hpp`（7,713 行） | 11 | `deadend_local_assembler.hpp` (40) / `.cpp` (778)、`haplotype_bubble_phaser.hpp` (57) / `.cpp` (1,317)、`exspander_resolver.hpp` (95) / `.cpp` (3,975)、`circularizer_scaffolder.hpp` (46) / `.cpp` (1,558) |
| `test_unitig_engine.cpp`（6,933 行） | 97 | `tests/test_common.hpp` (370)、`tests/test_core_dbg.cpp` (1,342)、`tests/test_phasing_exspander.cpp` (1,958)、`tests/test_wave8_to_11.cpp` (2,548)、`tests/test_wave12.cpp` (709) |

其它核心文件保持不变：`compact_kmer_v2.hpp` (998)、`contig_polisher.hpp` (1,206)、`ngcs_unitig_engine.cpp` (1,253)、`polypolish_engine.hpp` (1,912)、`read_ec_merger.hpp` (2,050)、`read_path_index.hpp` (2,352)。

### 2.2 多核并行 + `.d` 依赖追踪增量编译

[scripts/build_ngcs_native.py](file:///f:/NCBI%20blast/scripts/build_ngcs_native.py) 与 [src/assembly/ngcs/native/CMakeLists.txt](file:///f:/NCBI%20blast/src/assembly/ngcs/native/CMakeLists.txt) 已升级为多核并行编译与 `-MMD -MF .d` 头文件依赖追踪（对象缓存落盘至被忽略的 `tools/runtime/ngcs/obj_lin_o3` 与 `obj_lin_o2`），并保留 `_compile_target` 兼容入口（满足迁移单测静态失败自动回退动态链接的契约）以及 WSL 隔空格 UTF-16 `localhost` 代理提示过滤。

| 编译场景 | 实测耗时 | 备注 |
|---|---:|---|
| 全量 `-O3` 编译链接 `ngcs_cxx_engine` | `26.62s` | `2,280,368` bytes，零警告 |
| 无变更检查（主引擎 `[SKIP]`） | `0.01s` | 命中 `.o` 与 `.d` 缓存 |
| 修改 `haplotype_bubble_phaser.cpp` 单模块增量重编 + 链接（主引擎） | `5.49s` | `rebuilt=1` |
| 修改 `haplotype_bubble_phaser.cpp` 单模块增量重编 + 链接（测试） | `5.85s` | `rebuilt=1` |
| 单模块增量编译 + 83 组 C++20 单元测试全跑总耗时 | `18.43s` | `[ALL 83 TEST SUITES PASSED]` |

### 2.3 废弃 Python 短读长原型清理

经全仓扫描确认无外部业务引用后，移除 `src/assembly/ngcs/shortread/` 下 6 个早期原型文件：

- `audit.py`
- `extender.py`
- `gap_closer.py`
- `manifold_dbg.py`
- `paired_gauge.py`
- `spectral_assembler.py`

同时瘦身 [src/assembly/ngcs/shortread/\_\_init\_\_.py](file:///f:/NCBI%20blast/src/assembly/ngcs/shortread/__init__.py)（保留 `BayesianConsensusPolisher`、`ParallelReaperContext`、`reverse_complement`，并将 `assemble_paired_end` 作为兼容入口统一委托至 `pipeline_sr.assemble_short_reads`），并清理 [src/assembly/ngcs/pipeline_sr.py](file:///f:/NCBI%20blast/src/assembly/ngcs/pipeline_sr.py) 中 `_try_paired_python_assembly` 对旧原型的调度（`engine="paired"` 显式记录并路由至残差流回退）。保留被活跃模块引用的 `parallel_engine.py`、`polisher.py`、`polypolish_lite.py` 及 `spectral/` 模块。

### 2.4 `--meta-consensus` 全链路打通

- **CLI**：[src/assembly/ngcs/cli.py](file:///f:/NCBI%20blast/src/assembly/ngcs/cli.py) 注册 `--meta-consensus` 并透传至 `assemble_short_reads(..., meta_consensus=...)`。
- **调度层**：[src/assembly/steps/assembler.py](file:///f:/NCBI%20blast/src/assembly/steps/assembler.py) 在 `_append_optional_flags` 纯短读长分支透传 `--meta-consensus`（长读长与混合模式不传）；`_SHORT_READ_PROGRESS_RULES` 增加 `Meta consensus backbone:` 进度规则（`78%`，介于 `76%` 解相与 `82%` `ExSpander` 之间）；`_sync_assembly_outputs` 增加同步 `strain_variants.gfa`。
- **前端配置页**：[types.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/types.ts)、[useAssembly.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/composables/useAssembly.ts)、[AssemblySetup.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/components/AssemblySetup.vue) 新增 `meta_consensus` 布尔选项，默认 `false`，仅在 `tech === 'ILLUMINA'` 且处于宏基因组模式（`metagenome` / `metagenome_deep` / `unconstrained`）时展示，文案明确提示合并极高相似单点微气泡并导出 `strain_variants.gfa`。
- **定向单测**：[tests/test_ngcs_wave6_sr.py](file:///f:/NCBI%20blast/tests/test_ngcs_wave6_sr.py) 覆盖纯短读长透传、`cli.py` 参数解析、进度单调性及 `strain_variants.gfa` 同步（`7 passed`）。

---

## 3. 方向 3：公开权威真实真值评测框架与首次实测

### 3.1 评测脚本与安全/复现设计

新增 [scripts/benchmark_public_truth.py](file:///f:/NCBI%20blast/scripts/benchmark_public_truth.py) 与离线单测 [tests/test_benchmark_public_truth.py](file:///f:/NCBI%20blast/tests/test_benchmark_public_truth.py)（`4 passed`）：

- **下载与解压安全**：所有网络请求经 [src/core/http_guard.py](file:///f:/NCBI%20blast/src/core/http_guard.py) 与主机白名单（`ftp.sra.ebi.ac.uk`、`ftp.ncbi.nlm.nih.gov`、`s3.amazonaws.com`）；非 ENA 主机强制 HTTPS；Zymo 参考 ZIP 解压经 [src/utils/archive_guard.py](file:///f:/NCBI%20blast/src/utils/archive_guard.py) 防路径穿越。
- **弱网断点续传与校验**：单流 `256 KiB` `Range` 分片断点续传，捕获 `http.client.IncompleteRead` 逐片重试，落盘前校验总字节数、GZIP 魔数及 ENA 官方 MD5。
- **Zymo 参考透明分离**：自动区分 `Genomes/` 下 8 株原核细菌与 2 株真核酵母（`Saccharomyces`、`Cryptococcus`），并把包含与排除清单写入 `reference_meta.json`。
- **WSL 原生隔离评测**：在 WSL `/tmp/ngcs_pub_bench/<dataset>/` 建立无空格软链接目录运行三家引擎，规避 `spades-core` 含空格路径异常与 `megahit` 在 NTFS 挂载盘不支持 FIFO 的问题；`spades` 同次输出额外对 `contigs.fasta` 运行 `quast.py`（记为 `spades_contigs`）。
- **目录卫生**：原始测序数据与产物落盘于 `.gitignore` 已忽略的 `benchmarks/public_truth/`，不进入 Git。

### 3.2 三组公开权威真值集清单

| 数据集标识 | 模式 | 测序来源 / Accession | 压缩体积 | 官方参考基因组 | 本轮状态 |
|---|---|---|---:|---|---|
| `ecoli_k12_pe100` | `isolate` | ENA `SRR447693`（HiSeq 2000 PE101，~18.5x，`N_frac=0.6%`，`Q20=88.2%`） | 36.9 MB | RefSeq `GCF_000005845.2` | **已完成**（MD5 校验通过） |
| `bpertussis_tohama_gc68` | `isolate` | ENA `ERR11767288`（NovaSeq 6000 PE76，GC 67.7%） | 48.8 MB | RefSeq `GCF_000195715.1` | 待网络恢复续传 |
| `zymo_mock_pe150` | `metagenome` | ENA `SRR33973432`（MiniSeq PE151，8 菌合成群落） | 74.3 MB | `ZymoBIOMICS.STD.refseq.v2.zip`（20.5 MB） | 待网络恢复续传 |

因当前出口代理有效带宽实测降至 `11.7–13.0 KB/s`（仅 `ecoli_k12_pe100` 下载耗时 51 分钟），后两组预计合计需 3 小时以上下载时间，本轮未阻塞等待。后续网络充裕时可直接运行：

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_public_truth.py --datasets bpertussis_tohama_gc68 --run --threads 12 --timeout 900
.\.venv\Scripts\python.exe scripts/benchmark_public_truth.py --datasets zymo_mock_pe150 --run --threads 12 --timeout 900
.\.venv\Scripts\python.exe scripts/benchmark_public_truth.py --run --threads 12
```

### 3.3 `ecoli_k12_pe100` 12 线程 QUAST 横向实测结果

数据源：直接来自 `benchmarks/public_truth/summary.md`（统一 `quast.py -t 8 --min-contig 500 --no-plots --no-html --no-icarus -r GCF_000005845.2`）：

| 数据集 | 引擎 | 状态 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb | 环状数 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ecoli_k12_pe100 | ngcs | OK | 15.21 | 711.4 | 1450 | 4411892 | 4675 | 4455 | 94.449 | 1.006 | 3 | 5.15 | 0.09 | 0 |
| ecoli_k12_pe100 | spades | OK | 24.07 | 1060.0 | 113 | 4551639 | 81165 | 81165 | 98.016 | 1.0 | 1 | 3.78 | 0.4 | 0 |
| ecoli_k12_pe100 | spades_contigs | OK | 24.07 | 1060.0 | 118 | 4551139 | 78626 | 77417 | 98.018 | 1.0 | 1 | 3.78 | 0.33 | 0 |
| ecoli_k12_pe100 | megahit | OK | 14.94 | 298.4 | 127 | 4566426 | 71735 | 62543 | 98.321 | 1.0 | 5 | 6.99 | 0.77 | 0 |

**客观对比结论**：
- **优势**：NGCS `Indel/100kb = 0.09`，低于 SPAdes（`0.40` / `0.33`）与 MEGAHIT（`0.77`）；`Dup = 1.006` 冗余极低；耗时 `15.21s` 快于 SPAdes（`24.07s`）并与 MEGAHIT（`14.94s`）接近。
- **明显短板**：在 ~18.5x 弱覆盖真实 PE101 上，NGCS 严重碎片化（`Contigs = 1,450`，`N50 = 4,675`，落后 SPAdes `81,165` 约 17.4 倍、落后 MEGAHIT `71,735` 约 15.3 倍），`GF = 94.449%` 低于 SPAdes（`98.016%`）与 MEGAHIT（`98.321%`），`Mis = 3` 高于 SPAdes（`1`）。

### 3.4 首次暴露的 3 个代码级机制缺陷（Wave 14 修复靶点）

对照 `benchmarks/public_truth/ecoli_k12_pe100/run_ngcs/cxx_manifest.json` 逐阶频谱，确认碎片化与统计失真均来自具体代码机制而非单样本偶发：

| 阶梯 `k` | `unique_canon_kmers` | `main_peak` | `has_clear_valley` | `min_cov` | `mercy_rescued_kmers` | `raw_unitigs` | `simplified_unitigs` |
|---:|---:|---:|---|---:|---:|---:|---:|
| 21 | 4,793,077 | 11 | true | 4 | 0 | 14,720 | 10,418 |
| 31 | 4,723,372 | 9 | true | 3 | 0 | 16,077 | 8,106 |
| 55 | 4,559,150 | 6 | true | 2 | 5 | 49,058 | 31,160 |
| 77 | 3,628,753 | 21 | false | 2 | 86,809 | 43,644 | 26,536 |
| 99 | 240,271 | 0 | false | 2 | 170,168 | 19,346 | 19,156 |
| 119 | 0 | 0 | false | 2 | 1,023 | 3,285 | 2,998 |

1. **`rescue_mercy_kmers` 门控在弱覆盖下关闭**（`src/assembly/ngcs/native/kmer_table_v2.hpp:1169`）：条件要求 `min_cov >= 3u`，导致 ~18.5x 的 `k=55`（`main_peak=6`, `min_cov=2`）无法救援真实低覆盖 1x 桥接 k-mer（`mercy_rescued_kmers=5`）；叠加 `k=21/31` 在低峰下切在 `min_cov=4/3` 提前砍断低覆盖区，引发 `k=55` 断口爆炸（`raw_unitigs=49,058`、`simplified_unitigs=31,160`）。
2. **低合并率 + 无有效 k-mer 阶梯仍强推至 `k=77/99/119`**（`src/assembly/ngcs/native/ngcs_unitig_engine.cpp:781`）：虽然仅 `143,079 / 423,901`（`33.7%`）读段对合并成功（`p75_len=179`），阶梯仍继续推进至 `k=99`（`unique_canon_kmers=240,271`, `main_peak=0`）与 `k=119`（`unique_canon_kmers=0`），完全依赖 `prior_raised_kmers` 重建，把 `k=31` 的 `8,106` 个片段一路切裂至 `N50=4,580`。
3. **`avg_depth` 在 `final_k > mean_read_len` 时失真放大约 100 倍**（`src/assembly/ngcs/native/ngcs_unitig_engine.cpp:577`）：`avg_phys_depth = kmer_cov_to_phys_depth(avg_kmer_cov, rstats.mean_len, final_k)` 在 `final_k=119 > mean_read_len=101` 时分母钳位为 `1`，将 `avg_kmer_depth=3.02` 直接乘以 `101.0` 输出 `avg_depth=304.68`（实际物理深度约 `18.5x`）。

以上三项均需在 Wave 14 从第一性原理推导（按实测分布、Lander-Waterman 覆盖率与有效 `k` 谱峰停机门控）修复，并在补全 `bpertussis_tohama_gc68` 与 `zymo_mock_pe150` 后做跨分布回归验证。

---

## 4. 验证门禁汇总

- `build_ngcs_native.py --check` / `--test`：`[OK]`，`[ALL 83 TEST SUITES PASSED]`
- `ruff check`：全部改动与新增 Python 文件 `All checks passed!`
- `pyright`：`pyrightconfig.ci.json` 与定向 `pyrightconfig.json` 均 `0 errors, 0 warnings, 0 informations`
- `pytest`：`tests/test_ngcs_wave6_sr.py`（`7 passed`）、`-m offline` 合并运行 `tests/test_ngcs_assembler_step.py`、`tests/test_ngcs_builtin_migration.py`、`tests/test_hybrid_assembly.py`、`tests/test_benchmark_public_truth.py`（`46 passed, 2 deselected`，其中 `test_ngcs_builtin_migration` 23、`test_hybrid_assembly` 19、`test_benchmark_public_truth` 4）
- 前端：`npm --prefix src/web-next run build && npm --prefix src/web-next run lint` 通过
- 版本检查：`node scripts/sync_version.mjs --check` 保持 `2.7.147` 一致
