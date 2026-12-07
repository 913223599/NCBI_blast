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
