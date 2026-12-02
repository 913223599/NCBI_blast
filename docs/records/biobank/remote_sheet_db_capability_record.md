# 远程共享表格读写全链路复核与“在线数据库”能力实测记录

- **日期**：2026-12-02
- **涉及模块**：
  - [tencent_docs_sheet_db.py](../../../src/backend/services/biobank/tencent_docs_sheet_db.py)
  - [tencent_docs_browser.py](../../../src/backend/services/biobank/connectors/tencent_docs_browser.py)
  - [strain_sheet_normalizer.py](../../../src/backend/services/biobank/strain_sheet_normalizer.py)
  - [test_tencent_docs_sheet_db.py](../../../tests/test_tencent_docs_sheet_db.py)

## 1. 读取/拉取链路复核与重大隐患修复

### 1.1 读取/拉取全链路实测（8/8 通过）
- **连通性与登录态检查**（`test_connector`）：`2.89 ms`，本地扫码会话有效且就绪。
- **强制刷新与缓存拉取**（`list_connector_sheets`）：`force_refresh=True` 耗时 `9.06 s` 完成全工作簿 `.xlsx` 导出；120s 短缓存命中耗时 `70.55 ms`。
- **单表与多表合并归一化**（`fetch_sheet` + `preview_sync`）：`编码汇总`、`HJBV` 等单表解析正常；多表合并跳过 `编码汇总` 与测试表后稳定产出 `469` 条有效菌株（0 warnings）。
- **XML 真实行号保真与公式结果读取**：在 `tencent_docs_browser.py` 新增 `parse_xlsx_workbook_sheets_indexed`（保留 1-based Excel 行号映射，兼容 `openpyxl` 与纯标准库 XML 双路径）并补齐 `t="str"` 公式文本节点解析。
- **按需页签激活与实时直读**：发现腾讯文档前端打开工作簿时非首 Tab 默认未初始化（`getIsInitialized() === false`），在 `TencentDocsSheetDBSession.ensure_sheet_loaded` 自动滚动并点击页签触发按需加载后，实时直读 `HJBV` 与 `.xlsx` 导出结果 100% 一致（`899.60 ms`）。

### 1.2 实测发现并修复的合表污染缺陷 (`strain_sheet_normalizer.py`)
- **问题现象**：当同一远程工作簿内存在含 `code` / `species` 列的新建测试表（如 `BioStation_DB_Test`）时，`merge_strain_workbook_sheets` 将其列名并入总表头，且 `_STRAIN_CORE_ALIASES` 原将泛英文别名 `"code"` / `"species"` 排在 `"编号"` / `"种名"` 之前，导致 19 张正式菌株分表的 `469` 条记录被错列跳过。
- **修复措施**：
  1. 将 `_STRAIN_CORE_ALIASES` 调整为中文正式列名（`菌株编号`、`编号`、`种名`、`物种`）优先；
  2. 新增 `is_strain_inventory_sheet(title, headers)`，要求工作表非汇总/测试页且同时包含编号类列与菌株业务列才纳入 `__all_strain_sheets__` 合并及聚合枚举统计；
  3. 补齐离线回归单测 `test_merge_strain_sheets_ignores_non_strain_and_test_tabs`。

## 2. 远程新建空表读写与 DDL 端到端实测（16/16 通过）

为隔离保护既有 20 张正式业务表，本次实测全程通过 `allowed_sheet_names` 写保护白名单限制在独立测试页（`BioStation_DB_Test` / `BioStation_DB_Test_Copy`），结束后跨会话重新导出与冷启动直读核验原有 20 张正式工作表结构、ID、行列数均 100% 零变动。

| 用例编号 | 测试能力 | 核心 API / 路径 | 实测结果 | 耗时 | 关键校验点 |
| --- | --- | --- | --- | --- | --- |
| T00 | 正式表写保护白名单拦截 | `allowed_sheet_names` 护栏 | PASS | 0.01 ms | 写 `HJBV` 立即抛 `PermissionError`，零进入页面 |
| T01 | 新建独立空工作表 | `sheetApi.insertSheet` | PASS | 7.40 ms | 创建后实时直读 `non_empty_rows === 0` |
| T02 | 重命名工作表 | `sheetApi.renameSheet` | PASS | 4.82 ms | `BioStation_DB_Test_Init` -> `BioStation_DB_Test` |
| T03 | 写表头 + 冻结首行 + 页签色 | `setRangeValue` + `setFreeze` + `setSheetTabColor` | PASS | 15.03 ms | 表头 6 列写入，`frozen_rows === 1` |
| T04 | 单格写入与前导零保真 | `setSingleValue` + `set_cell_via_editor` | PASS | 1357.99 ms | 带撇号前导零展示值 `"0001"`，导出为纯文本 `"0001"` |
| T05 | 批量追加多行记录 | `append_rows` (`setRangeValue`) | PASS | 7.58 ms | 一次性追加 4 行，累计 5 条记录 |
| T06 | 公式写入与云端实时重算 | `set_cell_via_editor` + `wait_cell_formula_value` | PASS | 2374.59 ms | `=COUNTA(B2:B6)`=`"5"`，`=SUM(D2:D6)`=`"150"` |
| T07 | 条件查询 + 主键更新联动 | `query_rows` + `update_row_by_key` | PASS | 4.74 ms | 更新 `TEST0003` 后汇总公式自动重算为 `"155"` |
| T08 | 选定区域清空（防溢出） | `cellApi.clearContent` (`GridRange`) | PASS | 8.52 ms | 目标 2 格清空，相邻格 `"KEEP_ADJACENT"` 不受影响 |
| T09 | 插入列 / 写入 / 右移校验 / 删列 | `dimensionApi.insertCols` / `deleteCols` | PASS | 93.77 ms | 第 3 列插 `genus_code` 原列右移，删列精准复位 |
| T10 | 插入行 / 写入 / 下移 / 主键删行 | `dimensionApi.insertRows` / `delete_row_by_key` | PASS | 85.12 ms | 插队行 `TEMP_INSERT` 插入与主键物理删除后行数精确还原 |
| T11 | 合并与取消合并单元格 | `mergeApi.mergeCells` / `unmergeCells` | PASS | 15.35 ms | 基于页面原生 `GridRange` 完成合并与拆分 |
| T12 | 操作撤销与重做栈验证 | `undoRedoApi.undo` / `redo` | PASS | 72.27 ms | `"UNDO_PROBE"` -> `""` -> `"UNDO_PROBE"` |
| T13 | 复制与删除副本工作表 | `sheetApi.copySheet` / `deleteSheet` | PASS | 18.00 ms | 生成 `BioStation_DB_Test_Copy`（7 行）并校验删除彻底 |
| T14A | 跨会话重新 `.xlsx` 导出校验 | `TencentDocsBrowserConnector` | PASS | 8597.51 ms | 新会话导出含测试页、更新行与公式 `"5"`/`"155"` |
| T14B | 冷启动直读 & 20 正式表零破坏 | `TencentDocsSheetDBSession` | PASS | 4334.46 ms | 重开直读 7 行/`"155"`；20 张正式工作表 `baseline_intact=True` |

## 3. 将远程共享表格用作“免费在线数据库”的技术评估与落地建议

1. **吞吐与延迟特征**：
   - 在持久化已登录浏览器上下文常驻的情况下，通过 `SpreadsheetApp.behaviorApi` 进行格/行/列读写与 DDL 延迟仅为 **4 ms ~ 95 ms**；相比剪贴板模拟或全表重导拥有数量级优势；
   - 通过官方编辑器输入触发公式与前导零（`set_cell_via_editor` + `formulaCalcService` 异步回算）约 **1.0 s ~ 2.4 s**；冷启动重新打开或 `.xlsx` 全工作簿导出约为 **4 s ~ 9 s**。
2. **关键约束与边界**：
   - **公式编译差异**：纯结构化写入 API 适合常规数字/文本记录与大批量写表；若需写入动态公式，必须走富文本编辑器或生成编译后的 `formulaModel`；
   - **数字前导零保留**：直接传 `"0002"` 给底层数值格会被标准化为数字 `2`；若 ID/编号含前导零，应加前缀撇号走编辑器写入、或预先将整列设为文本格式（`@`）、或采用带字母前缀编码（如 `HJBV0001`）；
   - **无 SQL 事务锁与会话有效期**：多人协同写入场景可能触发行号偏移；本地扫码持久化档案仍存在会话过期周期，需在失效时优雅提示用户扫码续期。
3. **推荐架构（Local-First + Remote Sync）**：
   - 继续以本地 **SQLite (`database/strain.db`) 作为读写主库与并发事务中心**，保障桌面端 UI 毫秒响应、WAL 事务与离线可用；
   - 将 `TencentDocsSheetDBSession` 封装在常驻队列单工作线程/连接池内异步运行，通过 **主表分片 + `_row_version` / 主键行匹配 + 写保护白名单**，实现低频率增量写回与定时拉取对账。
