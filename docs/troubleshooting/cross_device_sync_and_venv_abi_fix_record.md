# 跨设备运行自检与腾讯文档懒加载写回并发误报修复记录

## 1. 现场问题现象与根因分析

1. **腾讯文档直写“第 X 行在写入前已被并发占用，已安全中止防覆写”误报**：
   - **现象**：另一台设备提交批量保藏写回 `NMBC`（第 3 行）或 `QDBA`（第 28 行）时被 `_stage_plan_updates` 中止，实际并未有人同时编辑文档。
   - **根因**：`TencentDocsSheetDBSession.ensure_sheet_loaded()` 刚切换到未加载过的懒加载页签并等到 `getIsInitialized() == true` 时，前端表格模型的数据水合仍可能在数百毫秒内分批完成；紧接着 `read_sheet_live()` 只扫描到部分行并误将第 3 / 28 行判为空末行；待进入 `_stage_plan_updates` 执行 `read_cells_batch_live()` 复核时，目标行刚完成水合并出现已有编号，触发硬性 `RuntimeError` 防覆写中止且无重扫重规划机制。
2. **`.venv` Python 3.14 ABI 错配导致 `vendor/ete4` 不可用及日志刷屏**：
   - **现象**：启动器 `[0/3]` 已正确探测到 `tools\miniconda\python.exe` (v3.13.12)，但 `RUN_DEV_ELECTRON.bat` 仅判断旧 `.venv >= 3.11`，未拦截跨设备/旧环境残留的 Python 3.14 `.venv` (`cp314`)；每次保藏算号遍历物种均触发一次 `TaxonomyProvider.ncbi` 异常并在控制台连续输出数十条 `[ERROR]`。
3. **`wsl -l -q` 无发行版时将帮助文案误报为已就绪**：
   - **现象**：未安装 WSL 发行版时 `wsl -l -q` 非 0 退出并输出 UTF-16LE `wsl.exe` 帮助文案；`bio_tools_healer.inspect_wsl_and_gpu_capabilities()` 未校验退出码并按行解析，把帮助文本拼接后打印为 `WSL 环境就绪 (..., 生信工具 0/0 可用)`。

---

## 2. 修复方案与核心改动

1. **腾讯文档懒加载数据水合等待与安全重扫重规划**（[tencent_docs_sheet_db.py](../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[remote_sheet_writer.py](../../src/backend/services/biobank/remote_sheet_writer.py)）：
   - 在 `TencentDocsSheetDBSession` 新增 `_probe_sheet_row_signature()` 与 `_wait_sheet_data_stable()`；切页从“未初始化 -> 就绪”后以及 `read_sheet_live(..., wait_stable=True)` 时轮询等待非空行签名连续两次稳定；同时修复 JS 中 `formattedValue` 标量/对象双格式兼容。
   - 在 `remote_sheet_writer.py` 定义 `_StageOccupancyConflictError`；在 `_plan_and_dispatch_in_session()` 中仅当**尚未调用 `batch_set_cells`** 时捕获预检冲突，等待水合稳定并使用 `wait_stable=True` 重扫重规划（最多 2 次）；若重扫后发现真实并发占用，依然严格中止且 `0` 次写入，彻底守住防覆写红线。
2. **启动器 `.venv` ABI 自愈与 `TaxonomyProvider` 降级去重**（[RUN_DEV_ELECTRON.bat](../../RUN_DEV_ELECTRON.bat)、[taxonomy_provider.py](../../src/utils/taxonomy_provider.py)）：
   - `RUN_DEV_ELECTRON.bat` 在已有 `.venv` 为 `>= 3.14` 且引导解释器 `PYTHON_EXE` 满足 `(3, 11) <= ver < (3, 14)` 时自动移除并重建为 `3.13` 虚拟环境，修复 `vendor/ete4` (`cp313`) 加载失败。
   - `TaxonomyProvider` 新增 `_ete4_unavailable_reason` 状态标记：首次触发 ABI 或依赖异常时打印 1 条 `WARNING` 并置位缓存，后续谱系查询直接快速降级返回 `[]`，消除重复刷屏；在重新构建数据库时清零重试。
3. **WSL 发行版探测过滤**（[bio_tools_healer.py](../../src/utils/bio_tools_healer.py)）：
   - 提取 `_parse_wsl_distro_list(stdout_bytes, returncode)`：仅在 `returncode == 0` 且不包含 `wsl.exe` / `Usage:` / `用法:` / `--install` / `微软` 等帮助文本特征时判定发行版就绪，并为 `subprocess.run` 补充 `CREATE_NO_WINDOW`。

---

## 3. 验证记录

- **新增离线回归测试**：
  - [tests/test_tencent_docs_sheet_db.py](../../tests/test_tencent_docs_sheet_db.py)：覆盖懒加载滞后误占触发重扫纠偏写入、持续真并发占用的严格拦截（`0` 次 `batch_set_cells`）以及 `_wait_sheet_data_stable` 签名稳定逻辑。
  - [tests/test_runtime_self_healing.py](../../tests/test_runtime_self_healing.py)：覆盖 WSL 帮助文本/非 0 退出码过滤、`TaxonomyProvider` 降级单次日志去重、`RUN_DEV_ELECTRON.bat` `3.14 -> 3.13` `.venv` 重建逻辑及 `CREATE_NO_WINDOW`。
- **静检与单测执行结果**：
  - `ruff check` 与 `ruff check --select C901 --config "lint.mccabe.max-complexity=25"`：全部通过。
  - `npx pyright`：0 errors, 0 warnings, 0 informations。
  - `.\.venv\Scripts\python.exe -m pytest tests/test_tencent_docs_sheet_db.py tests/test_runtime_self_healing.py tests/test_biobank_preservation_workflow.py -q`：**53 passed in 12.65s**。

---

## 4. 续修记录：Playwright 内核修订号错配、腾讯文档 `.menu-button-file` 超时及可选依赖逐包回退

1. **新 Playwright 版本内核修订号误判与启动路径兜底**（[headless_browser_manager.py](../../src/utils/headless_browser_manager.py)、[tests/test_headless_browser_manager.py](../../tests/test_headless_browser_manager.py)）：
   - **现象**：新机 `playwright 1.59.0` 期望 `chromium-1255` 与 `chromium_headless_shell-1255`，但本地仅保留旧版 `1208` 时，`repair_headless_browser` 误判内核已完整跳过下载；实际打开腾讯文档时找不到 `chromium-1255` 被迫回退系统 Edge（并反复弹出警告）。
   - **修复**：`_find_chromium_artifacts` 与 `inspect_headless_browser` 新增 `chromium_revision_exact` / `headless_shell_revision_exact` 精确修订号比对及 `chromium_revision_mismatch` 诊断项；`repair_headless_browser` 改为按精确修订号补齐；`get_launch_options` 在未对齐且本地存在完整旧版 Chromium 时自动将旧版 `chrome.exe` 作为 `executable_path` 兜底，避免无可用浏览器或离线频繁报错。
2. **移除 `.menu-button-file` 15 秒硬等待阻塞**（[tencent_docs_sheet_db.py](../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[tests/test_tencent_docs_sheet_db.py](../../tests/test_tencent_docs_sheet_db.py)）：
   - **现象**：主界面菜单按钮（`.menu-button-file`）在部分 Edge 回退/慢加载环境下因可见性判定超时 15 秒中断，而下方 `SpreadsheetApp` 实际可正常等待。
   - **修复**：`TencentDocsSheetDBSession.__enter__` 移除 `wait_for_selector(".menu-button-file")`，改为 `wait_for_function`（`timeout >= 35000ms`），同时识别登录跳转 URL 与 `SpreadsheetApp.workbook.worksheetManager` 就绪状态。
3. **可选依赖开启逐包兜底安装**（[verify_and_install_deps.py](../../src/utils/verify_and_install_deps.py)、[tests/test_runtime_self_healing.py](../../tests/test_runtime_self_healing.py)）：
   - **现象**：Windows 下 `edlib` 缺少预编译 wheel，原 `retry_each=False` 导致同批 `torch`、`pyrodigal`、`scikit-learn`、`joblib`、`xgboost`、`onnx` 被连坐跳过。
   - **修复**：改为 `retry_each=True` 逐包安装，并仅在 `edlib` 缺失时输出 NGCS 降级提示。
4. **验证结果**：
   - `ruff check` 与 `C901 <= 25`、`npx pyright`（0 errors, 0 warnings）全部通过。
   - `.\.venv\Scripts\python.exe -m pytest tests/test_headless_browser_manager.py tests/test_tencent_docs_sheet_db.py tests/test_runtime_self_healing.py -q`：**48 passed in 10.36s**。

---

## 5. 续修记录：腾讯文档进入会话与只读求值期导航重定向导致上下文销毁修复

1. **现场问题与根因**（[tencent_docs_sheet_db.py](../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[tests/test_tencent_docs_sheet_db.py](../../tests/test_tencent_docs_sheet_db.py)）：
   - **现象**：腾讯文档企业版进页及读取表元信息阶段在部分鉴权/SSO 重定向完成前（URL 含 `auth` 等中间跳转参数或页面发生二次跳转），触发 `Page.evaluate: Execution context was destroyed, most likely because of a navigation`。
   - **根因**：此前 `wait_for_function` 将 `href.includes('auth')` 视作登录页提前放行，使程序在跳转过程中继续调用 `page.evaluate`；且 `wait_for_function` 与只读 `page.evaluate` 均未捕获并等待导航重建新执行上下文。
2. **修复方案**：
   - 新增 `_is_navigation_context_error()`、`TencentDocsSheetDBSession._wait_page_dom_quietly()`、`_wait_spreadsheet_app_ready_on_enter()`（移除 `auth` 误早退，遇导航销毁自动等待新页面 DOM 稳定并延续剩余超时重试）与 `_eval_readonly()`（为只读 `page.evaluate` 提供最多 4 次导航上下文重建恢复重试）。
   - 将 `list_sheets_live`、`_query_sheet_init_state`、`_is_sheet_ready`、`_probe_sheet_row_signature`、`read_cell_live`、`read_cells_batch_live`、`read_sheet_live` 统一切换为 `_eval_readonly()`；写操作 `_run_mutation` 保持单次执行红线不盲目重试。
3. **验证结果**：
   - `ruff check` 与 `ruff check --select C901 --config "lint.mccabe.max-complexity=25"`：全部通过。
   - `npx pyright`：0 errors, 0 warnings, 0 informations。
   - `.\.venv\Scripts\python.exe -m pytest tests/test_tencent_docs_sheet_db.py tests/test_biobank_preservation_workflow.py -q`：**52 passed in 12.45s**。

---

## 6. 续修记录：写前 `behaviorApi` 就绪守卫与导航后应用等待加固

1. **现场问题与根因**（[tencent_docs_sheet_db.py](../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[tests/test_tencent_docs_sheet_db.py](../../tests/test_tencent_docs_sheet_db.py)）：
   - **现象**：日志连续触发 7 次只读导航重连（`Execution context was destroyed`）后，写回阶段直接报 `Page.evaluate: TypeError: Cannot read properties of undefined (reading 'setRangeValue')`。
   - **根因**：一是 `_eval_readonly()` 重试导航仅等待了 `domcontentloaded` 与 `0.5s` 而未重新等待新版页面 `SpreadsheetApp` 挂载完成；二是 `_run_mutation` 执行写入 JS 时直接访问 `window.SpreadsheetApp?.behaviorApi?.cellApi.setRangeValue(...)`，当遇到企业版二次刷新尚未加载完 `behaviorApi` 或当前扫码账号仅有只读查看权限时，未做就绪校验和权限区分即直接抛出 `undefined.setRangeValue` `TypeError`。
2. **修复方案**：
   - 强化 `_eval_readonly()`：捕获导航上下文销毁时记录 `url`，并在真实页面上自动调用 `_wait_spreadsheet_app_ready_on_enter(..., 15000)` 确保新页面 `SpreadsheetApp` 挂载后继续求值；在 `_wait_spreadsheet_app_ready_on_enter()` 中兼容只读态检测（避免只读账号进页死等）。
   - 新增 `_ensure_behavior_api_ready(page, required_api, timeout_sec=12.0)`：在 `_run_mutation(..., required_api=...)` 及 `undo`/`redo` 前轮询确认目标写 API（`cellApi` / `sheetApi` / `dimensionApi` / `mergeApi` / `undoRedoApi`）已挂载并耐受中途导航；若持续缺失，按现场快照区分抛出登录失效或只读编辑权限不足的明确 `PermissionError` 并记录 `behavior_keys` 与 `url` 现场日志。
3. **验证结果**：
   - `ruff check` 与 `ruff check --select C901 --config "lint.mccabe.max-complexity=25"`：全部通过。
   - `npx pyright`：0 errors, 0 warnings, 0 informations。
   - `.\.venv\Scripts\python.exe -m pytest tests/test_tencent_docs_sheet_db.py tests/test_biobank_preservation_workflow.py -q`：**54 passed in 20.89s**。
