# CI #114 前后端回归测试失败排查与修复记录

日期：2026-12-21

## 现象
GitHub Actions CI #114 两个 Job 均在测试步骤失败：
1. `Backend Lint & Hygiene Guard` → `Core hygiene, security & offline regression suites`（`python -m pytest -m offline -q`）
2. `Frontend Vitest, TypeCheck & Build` → `Run Vitest suite`（`npm run test -- --run`）

## 根因与修复

### 1. 后端 `pytest -m offline`（6 处历史契约漂移）
- [test_pan_genomics_engine.py](file:///f:/NCBI%20blast/tests/test_pan_genomics_engine.py)：`v2.7.110` 接入统一 RBP 判别器（`MIN_RBP_AA_LEN=100`）后，旧 mock 中 `tail fiber`/`tail spike` 蛋白仅 10–15 aa（尽管 CDS 标注为 600 bp = 200 aa），被过滤导致 `res.tail_proteins` 为空。保留生产阈值不变，将 3 条 mock 尾蛋白扩充至 ≥120 aa。
- [test_phase2_pangenomics_and_phylo_queue.py](file:///f:/NCBI%20blast/tests/test_phase2_pangenomics_and_phylo_queue.py)：同上，将 `_make_sample_features` 中 `tail fiber protein` 的 `translation` 扩充至 ≥120 aa。
- [test_phase2_bio_runtime.py](file:///f:/NCBI%20blast/tests/test_phase2_bio_runtime.py)：`v2.7.107` 新增 `src/core/bio_runtime/gpu_lease.py` 后模块数从 8 增至 9，将硬编码 `assert len(py_files) == 8` 改为校验核心 9 个模块集合存在，保留全量层纯度与禁用 API 检查。
- [test_phold_gpu_diagnostics.py](file:///f:/NCBI%20blast/tests/test_phold_gpu_diagnostics.py)：`prepare_phold_input_gbk()` 上线后简略测试 GenBank 缺少 `FEATURES`/`ORIGIN`/`/translation` 导致 `SeqIO.parse` 报错或被过滤；且旧测试未 mock 常驻 Worker 且期待返回 `0` 而非正式契约 `RuntimeError`。补全合法 GenBank 与 `/translation`、mock `predict_with_resident_worker` 与 `release_phold_gpu_worker`，并改用 `pytest.raises(RuntimeError, ...)` 校验异常抛出与资源清理顺序。
- [test_lifestyle_classifier.py](file:///f:/NCBI%20blast/tests/test_lifestyle_classifier.py)：当本地 `results/annotations/` 仅含 1 株真实样本（`0 < verified < 10`）时误触发 `assert verified >= 10`；改为 `if verified < 10: pytest.skip(...)`。
- [test_phase1_database_providers.py](file:///f:/NCBI%20blast/tests/test_phase1_database_providers.py)：适配 `PhageScopeUpdater._build_makeblastdb_command(staging_dir, in_fasta=...)` 新签名（避免跨盘符 `os.path.relpath` 报错），并将 `build_blastdb()` 单测目录重定向至 `tmp_path` 且 mock 生成 `.pin` 索引文件。

### 2. 前端 `npm run test -- --run`（1 处 mock 缺失 + 2 处并发竞态/超时）
- [phageAssemblyRefinement.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Assembly/__tests__/phageAssemblyRefinement.test.ts)：`AssemblyResults.vue` 内嵌的 `TaskSampleLinkBadge.vue` 调用 `useStrainStore()` → `setupSync()` → `onEvent()`，而测试的 `vi.mock('../../../bridge')` 缺少 `onEvent`（及 `API_BASE`/`apiGet`/`apiPost`/`getClientId`/`listAnalysisLinks`）。已补齐 mock。
- [phase3RoutingAndNav.test.ts](file:///f:/NCBI%20blast/src/web-next/src/router/__tests__/phase3RoutingAndNav.test.ts)：`TaskCenterDrawer` 跳转懒加载路由 `/sequence/blast` 在 86 文件并发下尚未解析完即断言路径；改用 `vi.waitFor(..., { timeout: 10000 })` 等待路由切换完成，并为用例 1、4 设置 `15000ms` 超时。
- [CloudDbPanel.test.ts](file:///f:/NCBI%20blast/src/web-next/src/components/settings/__tests__/CloudDbPanel.test.ts)：首次动态 `import('../CloudDbPanel.vue')` 在高并发下超出默认 `5000ms`，放宽该用例超时至 `15000ms`。

## 验证结果
- 后端：
  - 分批扫描覆盖全量 866 条 `offline` 测试（含 `test_lifestyle_classifier`、`test_pan_genomics_engine`、`test_phase1_database_providers`、`test_phase2_bio_runtime`、`test_phase2_pangenomics_and_phylo_queue`、`test_phold_gpu_diagnostics`、`test_phase0_backend_fixes` 及前半段 443 条 + 后半段其余用例全部通过，仅 `test_lifestyle_classifier` 因本地仅 1 株样本跳过）。
  - `ruff check`（全部 6 个修改的测试文件）→ `All checks passed!`
  - `pyright -p pyrightconfig.ci.json` → `0 errors, 0 warnings, 0 informations`
- 前端（`src/web-next`）：
  - `npm run test -- --run` → `86 passed (86)` / `495 passed (495)`
  - `npm run lint`、`npm run lint:electron`、`npm run build`（含 `vue-tsc -b` + `vite build`）→ 全部通过（`built in 34.68s`）。

## 补充修复：CI #115 极简离线依赖兼容性（无 `openpyxl` / `torch`）

### 现象与定位
- CI #115 中，前端 Job `Frontend Vitest, TypeCheck & Build` 已全部通过；
- 后端 `Core hygiene, security & offline regression suites` 以 `exit code 2` 在 pytest collection 阶段中断；
- 通过本地 `sys.meta_path` 包装器屏蔽 CI 极简环境未安装的可选包（`openpyxl`、`pymysql`、`playwright`、`pandas`、`torch`、`pyrodigal`、`cryptography`、`sklearn`、`cv2`、`qrcode`、`barcode`、`pylibdmtx`）扫描全部 `offline` 测试，精准定位 6 处问题（未修改 `.github/workflows/ci.yml`）：

### 改动明细
1. **生产代码解耦零 `torch` 导入**：
   - 新增 [model_files.py](file:///f:/NCBI%20blast/src/phage_discovery/inference/model_files.py)：仅使用标准库，承载 `_first_existing_file()` 与 `resolve_model_dir_files()`。
   - 更新 [scanner.py](file:///f:/NCBI%20blast/src/phage_discovery/inference/scanner.py)：删除本地重复定义，在顶部改为从 `.model_files` 导入并保持对外导出。
   - 更新 [model_registry.py](file:///f:/NCBI%20blast/src/analysis/phage_finder/model_registry.py)：`_inspect_v4_2_dir()` 改为从 `...phage_discovery.inference.model_files` 导入 `resolve_model_dir_files`，避免 `test_phage_discovery_directory_batch.py::test_manager_submit_batch_tasks_and_routes` 间接触发 `import torch`。
2. **修复测试收集与运行期 `openpyxl` 硬依赖**：
   - [test_biobank_matching_option1_sync.py](file:///f:/NCBI%20blast/tests/test_biobank_matching_option1_sync.py)：移除顶层 `import openpyxl`；分层载荷用例保留前置核心断言并仅在缺失 `openpyxl` 时提前跳过末尾工作簿校验；矩阵拉取用例使用 `pytest.importorskip("openpyxl")`；将 5005 条防截断断言拆出为独立用例 `test_list_assays_no_5000_row_truncation`。
   - [test_biobank_connectors_and_plugins.py](file:///f:/NCBI%20blast/tests/test_biobank_connectors_and_plugins.py)：无 `openpyxl` 分支中保留坏字节 `zipfile.BadZipFile` 校验，并用纯标准库 `zipfile` 构造最小合法 `.xlsx` 真实覆盖 XML 降级解析路径。
   - [test_biobank_label_print.py](file:///f:/NCBI%20blast/tests/test_biobank_label_print.py)：将模板 Excel 导出与回读拆分为独立用例 `test_template_manager_sample_excel_export_and_parse` 并使用 `pytest.importorskip("openpyxl")`，保留模板 CRUD/宏/路径穿越测试在极简环境常跑。
   - [test_tencent_docs_sheet_db.py](file:///f:/NCBI%20blast/tests/test_tencent_docs_sheet_db.py)：`test_plan_detects_missing_remote_sheets_and_format_errors_and_creates_remote_sheet` 改用 `pytest.importorskip("openpyxl")`。
   - [test_biobank_matching_online_sync.py](file:///f:/NCBI%20blast/tests/test_biobank_matching_online_sync.py)：`test_matching_single_species_pull_prunes_only_target_group_and_empty_group_cleanup` 补充 `pytest.importorskip("openpyxl")`。

### 验证结果
- 模拟 CI 极简依赖全量收集：`868 tests collected in 2.36s`（0 collection errors）。
- 模拟 CI 极简依赖定向测试（9 文件，含 `test_repo_hygiene`、`test_core_layer_and_task_db`、`test_offline_lazy_imports_and_state_guards` 与全部改动文件）：`132 passed, 9 skipped in 42.03s`（0 failed）。
- 完整本地环境回归测试（6 个修改测试文件）：`111 passed in 35.48s`（0 skipped, 0 failed）。
- `ruff check`（全部 8 个改动/新增 Python 文件）：`All checks passed!`。
- `pyright -p pyrightconfig.ci.json` 与定向 `pyright src/phage_discovery/inference/model_files.py src/analysis/phage_finder/model_registry.py` → 均 `0 errors, 0 warnings, 0 informations`。

## 补充修复：CI #116 Linux 路径回退断言与 blastn 探测超时守卫

### 现象
- GitHub Actions CI #116 中，前端 Job 全绿，后端 `Core hygiene, security & offline regression suites` 实测 `1 failed, 853 passed, 14 skipped, 31 warnings in 327.50s`（`exit code 1`）。
- 唯一失败用例：`tests/test_wsl_resilience_and_annotation_guard.py::test_resolve_wsl_db_dir_cache_validation_and_fallback`（第 116 行）。
- 另在本地排查时发现 `OrthoANICalculator._is_runnable_blastn()` 未捕获 `subprocess.TimeoutExpired`，且 Windows 下缺少 `CREATE_NO_WINDOW`。

### 根因与改动明细
1. [test_wsl_resilience_and_annotation_guard.py](file:///f:/NCBI%20blast/tests/test_wsl_resilience_and_annotation_guard.py)：
   - `WSLManager.resolve_wsl_db_dir()` 回退时调用 `WSLManager.to_wsl_path(str(win_db_dir))`；在 `ubuntu-latest` 下 `tmp_path` 为 POSIX 路径 `/tmp/pytest-of-runner/...`，`to_wsl_path()` 按契约原样返回该 POSIX 路径，导致硬编码 `startswith("/mnt/") or startswith("/ncbi_blast_link")` 的断言失败。
   - 改为先计算 `expected_fallback = WSLManager.to_wsl_path(str(win_db))`，统一校验 `mode2 == "drvfs"`、`path2 == expected_fallback`、`path2.endswith("/phold_db")` 且 `not path2.startswith("/opt/ncbi_db/")`，并在 `os.name == "nt"` 时继续严格校验 `/mnt/` 或 `/ncbi_blast_link` 前缀。
2. [ani_calculator.py](file:///f:/NCBI%20blast/src/analysis/pan_genomics/ani_calculator.py)：
   - `OrthoANICalculator._is_runnable_blastn()` 补充 `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)`。
   - 将 `except OSError:` 扩展为 `except (OSError, subprocess.TimeoutExpired) as exc:`，记录告警日志并返回 `False`，避免 `blastn -version` 卡死时击穿构造与降级路径。
3. [test_ortho_ani.py](file:///f:/NCBI%20blast/tests/test_ortho_ani.py)：
   - 新增 `test_is_runnable_blastn_returns_false_on_timeout` 回归测试，先验证修复前稳定抛出 `subprocess.TimeoutExpired` 失败，再确认修复后安全返回 `False`。

### 验证结果
- 修复前复现：`& '.venv/Scripts/python.exe' -m pytest tests/test_ortho_ani.py -k test_is_runnable_blastn_returns_false_on_timeout -q` → `1 failed, 5 deselected in 11.38s`（抛出 `subprocess.TimeoutExpired`）。
- 修复后定向回归：`tests/test_wsl_resilience_and_annotation_guard.py`、`tests/test_ortho_ani.py`、`tests/test_phase2_pangenomics_and_phylo_queue.py`、`tests/test_repo_hygiene.py` → `39 passed in 53.36s`。
- POSIX 路径回退核验：`WSLManager.to_wsl_path('/tmp/pytest-of-runner/phold_db')` 返回原 POSIX 路径；模拟 `PurePosixPath('/tmp/pytest-of-runner/pytest-0/phold_db')` 指纹不一致回退返回 `('/tmp/pytest-of-runner/pytest-0/phold_db', 'drvfs')`（`MOCK_POSIX_FALLBACK_OK`）。
- 静态与类型门禁：
  - 系统 `ruff check`（`tests/test_wsl_resilience_and_annotation_guard.py`、`tests/test_ortho_ani.py`、`src/analysis/pan_genomics/ani_calculator.py`）→ `All checks passed!`（注：本机 `.venv/Scripts/ruff.exe` 未安装，已使用系统 `ruff` 执行）。
  - `pyright -p pyrightconfig.ci.json` → `0 errors, 0 warnings, 0 informations`。
  - `pyright src/analysis/pan_genomics/ani_calculator.py` → `0 errors, 0 warnings, 0 informations`。
