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
