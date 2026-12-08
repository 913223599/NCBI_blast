# 仓库遗留失效文件清理与 Git 跟踪纠偏记录

日期：2026-12-08

## 1. 审计结论

通过 `git ls-files -ci --exclude-standard`、AST 导入扫描、全仓引用核验及本地目录体检，定位到以下四类历史遗留与跟踪问题：

1. **被 `.gitignore` 忽略却仍受 Git 跟踪的矛盾文件（8 项）**
   - 废弃构建与 IDE 残留（2 项）：`build_release.py`（旧版 PyInstaller 打包脚本，引用不存在的 `NCBI_BLAST_GUI.spec` 且直接拷贝私有 `config.json`）、`src/web-next/.vscode/extensions.json`（脚手架残留配置，与根 `.gitignore` 的 `.vscode/` 冲突）。
   - 正式受跟踪脚本漏加白名单（6 项）：`scripts/benchmark_phold_3d_rescue.py`、`scripts/fix_phold_gpu_wsl.ps1`、`scripts/remote_ops_agent.py`、`scripts/remote_ops_client.py`、`scripts/run_protein_fasta_search.py`、`scripts/sensitivity_phage_structure.py`（均已被代码/测试或 `scripts/README.md` 正式引用，但缺失 `/scripts/*` 对应的白名单反选条目）。
2. **仓库内零引用/失效的受跟踪遗留文件（6 项）**
   - 根目录 `package-lock.json`：根目录 `package.json` 已无任何依赖，该锁文件为早期误装 `exceljs` 留下的 v1.0.0 陈旧残留（`exceljs` 已规范声明在 `src/web-next/package.json`）。
   - `tools/generate_help_docs.py`、`tools/scan_docs_errors.py`：面向已废弃目录 `tools/docs/detailed` 的旧工具脚本，`parents[2]` 路径计算已越界失效，全仓零引用。
   - `src/web-next/src/config/pathConfig.ts`：导出旧版 `tools/ncbi_dist` 与 `tools/docs/detailed` 常量，全仓零引用。
   - `src/web-next/src/modules/BioSpatial-Coordinator/strategies/TODO_RiskDistribution.ts`：仅含注释与 `export {}` 的空占位文件，全仓零引用。
   - `src/web-next/README.md`：Vite 脚手架默认英文模板说明。
3. **受跟踪脚本中的失效模块导入（1 项）**
   - `scripts/audit_full_database_terms.py` 第 78 行仍导入已移除模块 `src.analysis.protein_compare.engine.ProteinComparer`。
4. **本地未跟踪临时产物、调试截图与废弃空目录**
   - 根目录冗余 `node_modules/`（28.66 MB，对应已删除的根 `package-lock.json`）。
   - `scripts/archive_outputs/`（21 张 2026-10-30 网页登录/订单调试截图，3.44 MB）及 `scripts/` 下 40 个一次性调试与硬编码单次订单脚本。
   - `electron-shell/dev.log.old`（2.01 MB 历史轮转日志）、`scratch/` 下临时 TiDB 探测文件（`run_tidb_direct.ps1`、`test_tidb_direct.py`、`tidb_direct_result.json`）、`test_data/benchmark_desktop_aligned.fasta`（0 字节残留）及 `reports/`、`test_data/ncbi_samples/`、`src/web-next/src/core/`、`src/web-next/src/views/Analysis/components/`、`src/web-next/src/views/Analysis/modules/viewer/core/`、`tools/__pycache__/` 等空目录/废缓存。

## 2. 实施变更

1. **新增防回流与跟踪一致性守护测试（`tests/test_repo_hygiene.py`）**
   - 新增 `test_no_git_tracked_files_ignored_by_gitignore()`，断言 `git ls-files -ci --exclude-standard` 为空。
   - 扩展 `test_dead_zombie_modules_and_backend_maintenance_scripts_cleaned()`，防回流拦截本次移除的 8 个遗留文件。
2. **移除废弃受跟踪文件并纠偏 `.gitignore`**
   - 执行 `git rm` 移除上述 8 个废弃/错误跟踪文件。
   - 补齐 6 个正式脚本的 `.gitignore` 白名单条目；去重 `config.json`/`mail_config.json` 与 `/ENV/` 规则；清理已消亡历史单文件规则；同步移除 `src/web-next/.gitignore` 中与根目录冲突的 `!.vscode/extensions.json`。
3. **修复脚本死导入与清理本地垃圾**
   - 移除 `scripts/audit_full_database_terms.py` 中对 `ProteinComparer` 的失效导入，保留 `AnnotationFuser.infer_category` 回归核验。
   - 清理上述本地未跟踪临时产物与空目录；完整保留运行期依赖与用户数据（`translations_backup.db`、`scratch/runtime_env.bat`、`scratch/uv-cache/`、`electron-shell/dev.log`、`tools/_deprecated/`、`archive/`、`data/`、`database/`、`models/`、`results/`、`storage/` 及 5 个 11 月科研训练/评测脚本）。

## 3. 保留待用户按需评估的大型本地归档

以下未跟踪目录体积较大，含历史归档或运行时备选依赖，本次未自动删除：
- `archive/databases/pharokka_v1.8.0_databases.tar.gz`（625.77 MB）及 `archive/scratch_legacy_tests/`（194 个历史测试草稿，1.18 MB）
- `tools/_deprecated/`（350.66 MB；其中 `libwinpthread-1.dll` 仍被自愈逻辑列为备选补齐源）
- `data/input.fastq.gz`（887.77 MB 本地测序测试输入）
- `scripts/` 下 5 个未跟踪的 11 月模型训练/特征缓存脚本（`build_local_structure_corpus_cache.py` 等）
