# SPAdes v4.3.0 拼接引擎全栈整合与在线跟踪升级研发留档（v2.7.165）

日期：2026-12-29

本文档记录将 **SPAdes v4.3.0** 作为可选拼接引擎完整整合至「基因组拼接」工作台，以及在「设置 → 软件更新」中新增 SPAdes 版本跟踪与在线安装/升级能力的架构设计、改动清单、本机真机实测与质量门禁验收结果。本次按需求仅完成 SPAdes 4.3 引擎整合与升级能力落地，未改动内置 NGCS 核心拼接算法。

## 1. 架构设计与分层职责

1. **单向依赖守卫**：SPAdes 运行时管理与执行封装全部沉淀在 `src/assembly/spades/`，严守不反向导入 `src/backend/`；`src/backend/routes/assembly.py` 与 `src/backend/routes/settings.py` 仅作薄路由透传。
2. **托管目录与仓库卫生**：在线安装的 SPAdes 运行时统一落盘至 `tools/runtime/spades/`（已被根目录 `.gitignore` 忽略），通过 `metadata.json` 与 `releases/<version>/bin/spades.py` 管理，严禁二进制与归档进入 Git。
3. **安全下载与防路径穿越解压**：所有外部 HTTP 请求均经 `src/core/http_guard.py` 发出；所有 `.conda` / `.tar.gz` 归档均经 `src/utils/archive_guard.py`（`safe_extract_zip` / `safe_extract_tar`）校验路径穿越，安装后执行版本探针再原子切换目录。
4. **双通道加速与回退**：
   - 版本元数据与 Release Notes 始终以 GitHub `ablab/spades` Releases 为权威源。
   - 实体下载优先匹配 Anaconda Bioconda 同版本精简 `.conda` 包（约 18.7 MB，实测 `ldd` 仅依赖 Linux 标准系统库）并经国内高校官方镜像直连拉取；当镜像或 `zstd` 解压不可用时自动无缝回退至 GitHub 官方 `.tar.gz` 并支持 HTTP `Range` 断点续传。
   - Windows 环境下经 `WSLManager.ensure_project_link()` 映射无空格路径执行，并在 WSL `/tmp` 隔离目录中运行以避免空格路径与 DrvFs 性能瓶颈。

## 2. 改动清单

### 2.1 后端新增与接入

- **新增运行时与版本升级管理**：`src/assembly/spades/manager.py`（`SpadesRuntimeManager`、`get_spades_manager`、`resolve_spades_runner`）
  - 路径解析优先级：`SPADES_BIN`/`SPADES_ROOT` 环境变量 > `config.json` 配置 > 项目托管 `tools/runtime/spades/` > 系统 `PATH` > WSL `which spades.py`。
  - 提供 `get_status()`、`check_for_updates()`、`install_or_upgrade()`、`start_upgrade_async()` 与 `get_upgrade_progress()`。
- **新增 SPAdes 4.3 执行封装**：`src/assembly/spades/runner.py`（`build_spades_command`、`run_spades_assembly`、`match_spades_progress`、`diagnose_spades_exit_code`）
  - 支持 `ILLUMINA`（双端 PE / 单端 SE）与 `HYBRID`（`--nanopore` / `--pacbio` 自动或显式指定）；纯三代长读长（`NANOPORE` / `PACBIO_HIFI`）在步骤前置拦截并提示切换 NGCS。
  - 支持 8 种官方组装模式（`isolate`、`careful`、`meta`、`plasmid`、`metaplasmid`、`metaviral`、`rnaviral`、`default`）、`-k` 格式校验、`-m` 内存上限、`--cov-cutoff`（meta 族自动跳过）、`--only-assembler`（isolate 跳过）以及 SPAdes v4.3.0 新增的 `--frugal` 省内存模式（低于 v4.3.0 时自动降级跳过并记录告警）。
  - 覆盖 SPAdes v4.3.0 退出码 `64 / 65 / 66 / 67 / 68 / -11 / 139` 中文诊断，并将产物规范化输出为 `assembly.fasta`、`assembly.gfa`、`assembly.scaffolds.fasta`、`assembly.contigs.fasta`、`spades.log`、`params.txt` 与 `assembly_manifest.json`，无缝对接下游 CheckV 与基因组注释。
- **拼接流水线与公共模块接入**：
  - `src/assembly/spades/__init__.py`：统一导出接口。
  - `src/assembly/steps/assembler.py`：读取 `params["engine"]`（默认 `ngcs`），选择 `spades` 时走 `_execute_spades()`。
  - `src/assembly/manager.py`：任务日志前缀与失败兜底文案按当前引擎动态区分 `[SPAdes]` / `[NGCS]`。
  - `src/assembly/ngcs/qc/bayes_hammer.py`：`_find_spades_executable()` 优先复用托管 SPAdes 入口，并修复单端纠错下 `corr_r2` 为 `None` 的潜在类型问题。
  - `src/backend/services/assembly_metrics_service.py`：从 `assembly_manifest.json` 透传 `engine` 与 `engine_version` 字段。
- **薄路由接口**：
  - `src/backend/routes/assembly.py`：新增 `GET /api/assembly/engines`，返回 NGCS 与 SPAdes 就绪态、当前版本、来源与支持测序平台。
  - `src/backend/routes/settings.py`：新增 `GET /api/settings/update/spades/status`、`GET /api/settings/update/spades/check`、`POST /api/settings/update/spades/upgrade`、`GET /api/settings/update/spades/progress`。
- **可选依赖声明同步**：
  - `requirements-optional.txt` 与 `src/utils/dependency_manifest.py` 新增可选依赖 `zstandard`（缺失时自动降级至系统 `zstd`/WSL 或 GitHub `.tar.gz`）。

### 2.2 前端与多语言改造

- **基因组拼接工作台**：
  - `src/web-next/src/views/Assembly/types.ts`、`src/web-next/src/views/Assembly/composables/useAssembly.ts`：新增 `AssemblyEngineId`、`SpadesAssemblyMode`、`AssemblyEngineOption` 与提交参数透传。
  - `src/web-next/src/views/Assembly/components/AssemblySetup.vue`：挂载拉取 `/api/assembly/engines`，使用语义化 `<fieldset>` + 单选卡片在 **NGCS** 与 **SPAdes** 间切换；选中 SPAdes 时展示专属组装模式、高级参数折叠面板（含 `--frugal`、K-mer 列表、内存上限、覆盖度阈值、跳过读段纠错、混合组装长读类型）、纯三代测序拦截提示与未就绪时前往设置页安装入口。
  - `src/web-next/src/views/Assembly/components/AssemblyHistory.vue`、`AssemblyProgress.vue`、`AssemblyResults.vue`：展示 SPAdes 引擎标签、运行标题及结果元信息版本号。
- **设置 → 软件更新**：
  - 新增 `src/web-next/src/components/settings/SpadesUpdateCard.vue` 并挂载至 `src/web-next/src/components/settings/UpdatePanel.vue`，支持查看当前安装版本/运行来源、检查 GitHub 最新 Release、展示更新说明并一键异步安装/升级与进度/日志回显。
  - `src/web-next/src/views/SettingsView.vue`：支持 `?panel=update` 查询参数直达软件更新页。
- **双语字典**：`src/resources/locales/zh_CN/workbench.json` 与 `src/resources/locales/en_US/workbench.json` 保持 285 项键 1:1 完全对称。

## 3. 本机真机安装与端到端拼接实测

在 Windows + WSL2 (Ubuntu x86_64) 本机环境执行真实全链路验收（总耗时 19 秒）：

1. **在线托管安装 SPAdes v4.3.0**：
   - `SpadesRuntimeManager.install_or_upgrade(target_version="4.3.0")` 查询 GitHub `ablab/spades` 元数据并匹配官方 Bioconda 镜像包 `spades-4.3.0-hde4eca7_2.conda`（18.7 MB）。
   - 完成流式下载、防路径穿越安全解压、WSL 探针验证（`SPAdes v4.3.0`）与原子目录切换。
   - 激活后状态：`installed=True`、`ready=True`、`version="4.3.0"`、`source="managed"`、`exec_mode="wsl"`、`supports_frugal=True`，落盘于 `tools/runtime/spades/releases/4.3.0/bin/spades.py`。
2. **真实双端数据端到端拼接（`--isolate --frugal`）**：
   - 通过 `AssemblerStep` 驱动托管 SPAdes v4.3.0 运行真实双端测序数据，完整走通参数构建、WSL `/tmp` 隔离执行、阶段进度回调与产物规范化回写。
   - 输出统计：`contigs=1`、`total_length=5,996 bp`、`n50=5,996 bp`、`gc_percent=50.93%`、`avg_depth=35.0`、`engine="SPAdes"`、`engine_version="4.3.0"`。
3. **路由冒烟验证**：
   - FastAPI `TestClient` 实测 `GET /api/assembly/engines`、`GET /api/settings/update/spades/status`、`GET /api/settings/update/spades/progress` 均返回 HTTP 200 及完整预期载荷。

## 4. 定向质量门禁验收

- **后端 Lint（Ruff，含 `C901 <= 25` 与安全规则）**：全部新增与修改文件 `All checks passed!`。
- **后端类型检查（Pyright）**：`pyrightconfig.ci.json` 与定向改动文件均 `0 errors, 0 warnings, 0 informations`。
- **后端测试（Pytest）**：新增 `tests/test_spades_integration.py`（9 项离线单测覆盖版本比较、资产筛选、防路径穿越解压拦截、命令行构建、v4.3.0 `--frugal` 版本降级、退出码诊断、进度匹配防误触发及纯三代前置拦截），连同 `test_ngcs_wave6_sr.py`、`test_static_safety_guards.py`、`test_core_layer_and_task_db.py`、`test_repo_hygiene.py` 共计 51 项测试全部通过。
- **前端测试、Lint 与生产构建**：新增 `src/web-next/src/views/Assembly/__tests__/spadesIntegration.test.ts`，3 个拼接前端测试文件 11 项用例全部通过，`npm run lint` 0 错误，`npm run build`（`vue-tsc -b && vite build`）通过。
- **仓库卫生**：`git status` 确认 `tools/runtime/spades/` 已被 `.gitignore` 忽略，无二进制或临时缓存文件进入跟踪区。
