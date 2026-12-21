# NGCS 拼接引擎内置化迁移与验收记录

## 1. 背景与目标

将已完成算法优化与基准验证的 NGCS 生产核心（二代短读长 / 三代长读长 / 二三代混合）从原外置工程内化迁入主仓库 `src/assembly/ngcs/`，消除运行时对外置盘符与外部仓库目录的依赖，并满足主仓库全部静态安全守卫、资源守卫与离线 CI 规范。

本次迁移范围边界：
- 仅修改主仓库，未修改原外置工程任何文件；
- 未执行 `git commit`，未变更 `version.json`；
- 仅迁入生产核心模块与 C++20 原生内核源码，剔除 `archive/`、`benchmarks/`、`manuscript/`、`data/`、`scratch/`、`bin/*`、`*.bak` 以及未启用的实验文件（`rle_bayesian_poa.py`、`simd_rle_poa.py`、`homopolymer_corrector.py`、`reconciler.py`、`simd_poa.cpp`、`hybrid_scaffolder.cpp`、`flow_engine_fast_compact.cpp`、`*_validator.cpp`）。

## 2. 内化架构与改动清单

### 2.1 宿主接入与分发
- `src/assembly/utils/path_resolver.py`：新增 `BUILTIN_NGCS_DIR`、`BUILTIN_NGCS_CLI`、`NGCS_NATIVE_RUNTIME_DIR`、`is_builtin_ngcs_cli()`、`resolve_ngcs_native_binary()`；路径解析优先级为显式覆写 > 环境变量 > `config.json` > 内置 `src/assembly/ngcs/cli.py` > 外置兜底。
- `src/assembly/steps/assembler.py`：更新 SR / ONT / Hybrid 进度解析规则；`_build_ngcs_env()` 对内置入口将项目根目录置于 `PYTHONPATH` 首位以兼容 Windows `spawn` 多进程；`_sync_assembly_outputs()` 同步 `repeat_resolvability.json` 与 `hybrid_assembly_manifest.json`。
- `electron-shell/electron-builder.config.js`：`tools/runtime/ngcs` 存在时动态追加至 `extraResources`。
- `.gitignore`：保留 `!/scripts/build_ngcs_native.py` 白名单，编译产物存放于已忽略目录 `tools/runtime/ngcs/`，不入 Git 跟踪。

### 2.2 C++20 原生内核与跨平台构建
- 迁入 `src/assembly/ngcs/native/{CMakeLists.txt, compact_kmer_v2.hpp, compact_dbg_v2.hpp, ngcs_unitig_engine.cpp, test_unitig_engine.cpp}`。
- 新增 `scripts/build_ngcs_native.py`：Windows 默认通过 WSL `g++` 编译 Linux ELF 至 `tools/runtime/ngcs/ngcs_cxx_engine` 并支持 `--test` 执行原生单元测试（修复了空格路径引号与相对头文件包含）。
- 原生单测结果：`ALL 8 TEST SUITES PASSED`。

### 2.3 Python 生产模块与规范收口
- 迁入并统一改写为 `src.assembly.ngcs.*` 包路径，包含：`cli.py`、`runtime.py`、`pipeline.py`、`pipeline_sr.py`、`pipeline_hybrid.py`、`qc/`、`graph/`、`spectral/`、`consensus/`、`scaffolding/`、`shortread/`、`storage/`、`utils/`。
- **统一子进程与 WSL 适配**：`runtime.py` 复用 `src.core.wsl_runtime` 与 `src.core.compat.win_no_window_flags()`，禁止 `shell=True`，强制 UTF-8 解码与显式 `timeout` 参数，提供 PID+UUID 任务隔离 `/tmp` 目录与 ELF 魔数自动识别。
- **离线 CI 与重型依赖兼容**：`graph/bidirected.py` 与 `spectral/gauge.py` 中的 `scipy.sparse` 全部移至函数内延迟导入；`utils/edlib_compat.py` 缺失 `edlib` 时回退至 Biopython `PairwiseAligner` 计算真实编辑距离（禁止假返回 0 距离）。
- **资源守卫收口**：将 `src/assembly/ngcs/` 中 9 处直调 `os.cpu_count()` 统一替换为 `src.core.resource_guard.get_safe_cpu_budget()`。
- **圈复杂度与 Lint 清零**：按职责拆解 `backbone.py`、`post_processor.py`、`hierarchical_polisher.py`、`bidirected.py`、`pipeline.py`、`pipeline_sr.py`、`pipeline_hybrid.py` 中超长函数，保持算法阈值与语义等价；同时补充 `AssemblyPostProcessor.find_dovetail_overlap` 对短重叠（`min_ovlp <= 1000`）带噪场景的锚点加全长 NW 校验兜底。

## 3. 测试与静态检查结果

### 3.1 静态检查与门禁
- `python -m ruff check src tests scripts/build_ngcs_native.py`：`All checks passed!`
- `pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
- `node --check electron-shell/electron-builder.config.js`：退出码 0
- `pytest tests/test_resource_guard_and_hygiene_p2.py tests/test_ngcs_builtin_migration.py tests/test_ngcs_defects_evaluation.py tests/test_static_safety_guards.py tests/test_repo_hygiene.py -q`：`49 passed`

### 3.2 新增与更新测试
- 新增 `tests/test_ngcs_builtin_migration.py`（`@pytest.mark.offline`）：覆盖内置路由优先级、`PYTHONPATH` 注入、`resolve_ngcs_native_binary` 优先级、`edlib_compat` 防假 0 距离、高 GC/AT 防误删、4,500 bp 带噪重叠扩展、isolate/metagenome 覆盖过滤语义、`fastp_qc` 任务隔离临时目录、`SpectralScaffolder` 第 4 分支 `HEAD`、`pipeline_hybrid` 3-unitig 闭环与双向延伸、`NGCSSrAssembler` 无原生内核平滑回退、同聚物双链校准证据守卫、以及无已剔除实验模块引用校验。
- 更新 `tests/test_assembly_postproc_and_depth.py`、`tests/test_ngcs_defects_evaluation.py`、`tests/test_ngcs_defects_solution_prototype.py`：解除对原外置工程路径的耦合。

### 3.3 离线 CI 全量回归说明
- 首次运行 `pytest -m offline -q`：`891 passed, 1 skipped, 4 failed`：
  - 其中 `test_ngcs_builtin_migration.py::test_p1_pipeline_hybrid_three_unitig_cycle_and_bidirectional_extension`（线性测试数据误复用闭环输入）与 `test_ngcs_defects_evaluation.py::test_defect_2_dovetail_zero_tolerance_failure`（480 bp 短重叠探针间距不足）已在本次修复并复测通过；
  - `test_resource_guard_and_hygiene_p2.py` 的两项失败（`runtime.py` `timeout` 显式传参及 9 处 `os.cpu_count()` 直调）已在本次修复并复测通过；
- 另外在组装定向集合中观测到 1 项**既有无关失败**：`tests/test_engineering_optimizations.py::test_other_tools_modular_schemas_and_clean_imports`（`SANGON_CSV_HEADERS` 现有 12 列含「原始编号」，断言仍为旧值 11），本次未改动 `other_tools.py`，保留原状并如实上报。

## 4. 脱离外置引擎的 `s2_high_gc` 端到端 QUAST 验收

清除 `NGCS_ROOT` 与 `NGCS_CLI_PATH`，仅设 `PYTHONPATH` 指向主仓库根目录，直接调用内置 `src/assembly/ngcs/cli.py`（12 线程，输出至系统临时目录，验收后已清理）并用 WSL `quast.py --min-contig 500 --threads 12 --no-plots --no-html --no-icarus` 评测：

| 模式 | 总耗时（基准对比） | Contigs | Genome Fraction | Dup Ratio | NGA50 | Misasm | MM/100k | Indel/100k | N/100k | 闭环数 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| SR（`--no-qc`） | 10.64s（基准 10.81s） | 4 | 99.638% | 1.000 | 546,196 | 0 | 0.00 | 0.00 | 0.00 | 1/1 |
| SR（默认含 `fastp` QC） | 44.26s（C++20 核心 10.31s） | 4 | 99.638% | 1.000 | 546,196 | 0 | 0.00 | 0.00 | 0.00 | 1/1 |
| ONT | 36.10s（基准 37.35s） | 2 | 100.000% | 1.000 | 999,999 | 0 | 0.00 | 0.10 | 0.00 | 2/2 |
| Hybrid | 45.57s（基准 48.76s） | 2 | 100.000% | 1.000 | 1,000,000 | 0 | 0.00 | 0.00 | 0.00 | 2/2 |

注：首次混合并发验收期间（与 `pytest -m offline` 并行抢占 CPU），SR 子进程曾偶发回退至纯 Python 引擎（耗时 224.05s、8 contigs、NGA50 186,195、Misasm 0）；空载独立复测（含默认 QC、`--no-qc` 及直调 `ngcs_cxx_engine` 三次）均稳定命中 `NGCSSrAssembler_NativeCXX20_v2_BidirectedUnitig`，核心指标与原外置优化基准完全一致。

## 5. 跨版本平滑升级兼容性补全

针对老用户从旧版本更新至 `v2.7.122+` 时的 4 项缺口完成补全：

1. **启动自愈自动构建 C++20 短读长核心**：在 `src/utils/bio_tools_healer.py` 新增 `heal_ngcs_native_engine()`（通过子进程调用 `scripts/build_ngcs_native.py`，禁 `src/` 反向导入 `scripts/`），接入 `src/utils/verify_and_install_deps.py`（自动按需构建、失败仅提示不阻塞启动）与 `src/utils/environment_checker.py`（只读状态诊断）；同步修正缺失 `edlib` 的旧告警文案。
2. **WSL 生信工具链补齐 `racon` 与 `zlib1g-dev`**：更新 `scripts/setup_assembly_env.sh`（`SYSTEM_DEPS` 补充 `zlib1g-dev`，新增 `racon` 幂等安装与 `TOOLS` 汇总）、`src/assembly/env/dependency_manager.py`（`self.tools` 与 apt 兜底补充 `racon` / `zlib1g-dev`，顺带复用 `WSLManager.get_best_distro()` 与 `win_no_window_flags()`）及 `bio_tools_healer.inspect_wsl_and_gpu_capabilities()` 探测清单。
3. **跨机兼容编译与静态链接选项**：`scripts/build_ngcs_native.py` 默认改为 `-march=x86-64-v2 -mtune=generic`（可选 `--native-arch` 启用 `-march=native`）；`--native-win` 默认尝试静态链接单文件 `.exe`（失败自动回退动态链接，亦可通过 `--no-static` 关闭）；根目录 `package.json` 新增 `build:ngcs` 脚本并同步 `docs/RELEASE_CHECKLIST.md`。
4. **引擎来源与核心状态显式日志**：`AssemblerStep._log_ngcs_engine_source()` 在启动组装时明确打印项目内置路径及 C++20 核心状态；若命中 `NGCS_ROOT` / `NGCS_CLI_PATH` / `config.json` 外部覆写路径则输出 WARNING 并提示切换方法。
