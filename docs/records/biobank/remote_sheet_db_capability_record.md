# 远程共享表格读写全链路复核与“在线数据库”能力实测记录

- **日期**：2026-12-02
- **涉及模块**：
  - [tencent_docs_sheet_db.py](../../../src/backend/services/biobank/tencent_docs_sheet_db.py)
  - [tencent_docs_browser.py](../../../src/backend/services/biobank/connectors/tencent_docs_browser.py)
  - [strain_sheet_normalizer.py](../../../src/backend/services/biobank/strain_sheet_normalizer.py)
  - [preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py)
  - [remote_sheet_writer.py](../../../src/backend/services/biobank/remote_sheet_writer.py)
  - [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)
  - [biobank_preservation.py](../../../src/backend/routes/biobank_preservation.py)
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

## 4. 远程真源优先（Remote-First）菌株保藏架构与真实副本沙盒实测（8/8 通过）

### 4.1 “远程为准、本地为辅”架构与规范校验机制
1. **职责边界划分**：
   - **远程共享表格（唯一业务真源）**：承载标准 20 列菌株业务字段（`编号`、`标识`、`种名`、`保存位置`、`入库时间`、`菌株来源`、`宿主样本`、`毒力基因`、`最适培养温度`、`选择性平板1/2`、`氧化酶实验`、`触媒实验`、`是否验证`、`是否测序`、`是否为扩增宿主`、`原编号`、`能否被裂解`、`裂解phage编号`、`市面产品裂解测试`）。
   - **本地 SQLite（辅助缓存与物理扩展库）**：存储高频检索镜像、16S 测序原始序列（`sequences.db`）、物理冰箱实体定位坐标（`freezer_id`、`shelf_id`、`cabinet_id`、`drawer_id`、`box_id`、`physicalBoxId`、`tubeSlots`）及保藏审计单（`preservation_batches`）。
2. **结构化 `remote_first` 写入流水线**：
   - **20 列格式强校验**：`validate_preservation_row_format` / `validate_preservation_items_format` 在写入前强制检查 `<4位属码/ZJ><4位数字>` 编号格式、来源标识（`-/B/G/P/T`）、非空非示例种名、一株三管制连续 3 孔坐标（`01~03`..`97~99`）、`YYYY-MM-DD` 日期与中文布尔枚举，并将 `metadata` 驼峰键回退映射至 20 列行数据；
   - **实时网格对齐与并发防覆写**：`TencentDocsBrowserWriter` 通过 `TencentDocsSheetDBSession` 直接读取远端实时表格，在 `plan_live_sheet_write_targets` 中校验全表无重号后优先命中预铺空行（或末尾顺延行），写入瞬间二次调用 `read_cell_live` 判空防并发覆写，经 `SpreadsheetApp.behaviorApi` 批量写入并 `wait_until_saved` 等待云端持久保存；
   - **跨会话回读与原子保障**：写入后通过 `TencentDocsBrowserConnector` 独立重导出 `.xlsx` 逐字段校验（`verified=True`）。在 `PreservationService.commit_preservation(..., write_mode="remote_first")` 中，若远端写入或校验失败则立即中止，**本地 Zero-Write 零落盘**；仅当远端核验通过后才落盘本地 `records`（回填 `remoteExcelRow`）并关联 16S 序列与物理冰箱坐标。
3. **沙盒复制与防污染保护**：
   - 发现腾讯文档前端执行 `api.copySheet` 前若源工作表未激活懒加载初始化会复制出 0 单元格空壳，已在 `TencentDocsSheetDBSession.copy_sheet` 内置 `ensure_sheet_loaded(source_name, activate=True)` 预热源表；
   - 在 `strain_sheet_normalizer.py` 将 `_TEST_OR_AUX_SHEET_PREFIXES` 扩展为 `("biostation_", "test_", "测试")`，确保复制自真实表的 `BioStation_HJBV_Sandbox` 不会混入 `__all_strain_sheets__` 合并及统计，且远端所有写操作均受 `allowed_sheet_names` 白名单硬护栏限制。

### 4.2 真实 `HJBV` 副本沙盒全流程实测（`BioStation_HJBV_Sandbox`，8/8 通过）

| 步骤 | 验证场景 | 实测结果 | 耗时 | 关键观测指标 |
| --- | --- | --- | --- | --- |
| S01 | 复制真实表 `HJBV` 建立沙盒副本 | PASS | 17.10 s | 20 列表头与 126 条记录完整拷贝，未混入 `__all_strain_sheets__` |
| S02 | 沙盒本地库初始化与测试冰箱建立 | PASS | 9.97 s | `status=completed`，隔离临时库同步 126 条，建立 `F-SBX` 物理冰箱 |
| S03 | 新入库 2 株 `HJBV` 算号与格式审计 | PASS | 5.22 s | 自动算号 `HJBV0127`（`HJBV-AD-82~84`）与 `HJBV0128`（`HJBV-AD-85~87`），20 列 0 错误 |
| S04 | `remote_first` 远端撞号拦截零污染 | PASS | 4.71 s | 提交已存在编号 `HJBV0126` 被远端拦截，本地 `records=0`、`preservation_batches=0` |
| S05 | `remote_first` 写入远端与本地落盘 | PASS | 14.36 s | 精准写入 Excel 第 129/130 行，`verified=True`，本地回填行号并关联 2 条 16S 序列 |
| S06 | 跨会话 `.xlsx` 导出逐列核对 | PASS | 8.50 s | 新导出 20 列全字段命中，日期列经 `normalize_excel_date` 稳定还原 `2026-12-02` |
| S07 | 远端修订反向覆盖与本地辅助保留 | PASS | 13.00 s | 远端修改 `毒力基因` 同步覆盖本地（128 条更新），`F-SBX`/`BOX-SBX-01`/`tubeSlots` 与 16S 序列 100% 保留 |
| S08 | 正式表零破坏与隔离复核 | PASS | 8.53 s | 20 张正式工作表行数零变化，原 `HJBV` 仍为 126 条（末条 `HJBV0126`）；沙盒页保留远端供复查 |

## 5. 两期稳态加固：Profile 进程互斥锁、缺失属同步建表、单字段回写与前端 `remote_first` 闭环

### 5.1 工程加固与全栈闭环模块
- **Profile 级浏览器进程互斥锁与调度让路**（[tencent_docs_browser.py](../../../src/backend/services/biobank/connectors/tencent_docs_browser.py)、[tencent_docs_sheet_db.py](../../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[sync_scheduler.py](../../../src/backend/services/biobank/sync_scheduler.py)）：
  - 基于 `threading.RLock` 按规范化 `profile_dir` 提供 `tencent_docs_profile_lock` 与 `is_tencent_docs_profile_busy`，覆盖交互扫码、`TencentDocsSheetDBSession` 及 `.xlsx` 导出全路径；
  - 同线程可重入执行“写入后跨会话导出核验”；跨线程时后台定时调度器 `check_connector_now(..., skip_if_busy=True)` 遇锁自动让路返回 `skipped_busy`，避免并发独占目录引发 Playwright 报错。
- **跨会话幂等复核、新建 20 列属表与单字段回写**（[remote_sheet_writer.py](../../../src/backend/services/biobank/remote_sheet_writer.py)、[preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)、[biobank_preservation.py](../../../src/backend/routes/biobank_preservation.py)）：
  - `write_strain_items` 区分 `format_invalid`、`login_required`、`missing_sheets`、`code_conflict` 错误码；若等待云端保存提示超时但已发送单元格写指令，自动以跨会话导出逐字段校验执行幂等复核；
  - 新增 `ensure_genus_sheet` 与 `POST /api/biobank/preservation/genus-rules/create-remote-sheet`，支持按标准 20 列表头 + 首行冻结 + `示例：<属码>0000` 模板行自动创建远端新属表并刷新缓存；
  - 新增 `update_strain_fields_remote` 与 `POST /api/biobank/preservation/remote-update-fields`，禁止修改主键 `编号` 列，若 `expected_excel_row` 漂移则按主键重新扫描定位并仅差量写入变更列。
- **前端 `remote_first` 默认策略与缺表/恢复闭环**（[httpClient.ts](../../../src/web-next/src/bridge/httpClient.ts)、[biobankPreservation.ts](../../../src/web-next/src/bridge/domains/biobankPreservation.ts)、[usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)）：
  - `apiPost` 接入 `AbortController` 超时保护（保藏提交与建表设为 `90 s`）；
  - 保藏工作台默认按 `write_mode: 'remote_first'` 提交，并在 `/plan` 阶段检出未匹配属或远端缺失属分表时显示醒目横幅与一键「立即在远程新建属表」按钮；
  - 新增属码表单支持勾选同步建远程属表（默认开启），远端返回撞号或登录失效时保留当前表单并提供原地「刷新远端并重算编号」或「重新扫码登录腾讯文档」按钮。

### 5.2 二期真实沙盒实测（`BioStation_NEWG_Sandbox`，4/4 通过）

| 步骤 | 测试能力 | 实测结果 | 耗时 | 关键观测指标 |
| --- | --- | --- | --- | --- |
| P01 | 远端新建标准 20 列属分表与幂等校验 | PASS | 42.87 s | `created=True`，20 列完整、第 2 行含 `示例：NEWG0000`；二次调用返回 `already_exists=True` |
| P02 | 向新建属分表写入 `NEWG0001` 并校验 | PASS | 14.91 s | `ok=True`，`verified=True`，精准落入 Excel 第 3 行 |
| P03 | 行号纠偏单字段精准回写与防改主键 | PASS | 22.60 s | 故意传入漂移 `expected_excel_row=2` 自动纠正至第 3 行；忽略修改 `编号`，跨会话导出字段全匹配 |
| P04 | 清理新建沙盒表并核验正式表零变动 | PASS | 12.99 s | `delete_sheet` 已保存并消除沙盒页；原有 20 张正式工作表行数 100% 零改动 |

## 6. 全链路深度审计与 10 项边界缺陷加固记录

针对日常实验室并发写入、大工作簿折叠页签及多入口一致性审计出的 10 项隐患已完成协同修复，核心改动如下：

1. **防重号漏检与截断/扩行保护**：
   - 修复 [remote_sheet_writer.py](../../../src/backend/services/biobank/remote_sheet_writer.py) 中 `_scan_live_sheet_for_item` 命中空预铺行提前 `break` 绕过表尾重复编号的问题；
   - 在 [tencent_docs_sheet_db.py](../../../src/backend/services/biobank/tencent_docs_sheet_db.py) 解除 `read_sheet_live` 500 行默认截断（扫描上限放宽至 5000 行并返回 `truncated` 标志），`batch_set_cells` 写超表尾自动 `insert_rows` 扩行，并在写前显式拒绝 `truncated=True`。
2. **折叠页签安全激活与禁止空读覆写**：
   - `ensure_sheet_loaded` 新增 `SpreadsheetApp` API 与底栏目录菜单多路切表回退，`read_sheet_live` / `read_cell_live` 若未加载成功直接抛 `RuntimeError`，杜绝把折叠未加载分表误判为空表覆写。
3. **跨分表部分落盘与提交原子性强化**：
   - `_dispatch_plan_updates` 改为跨表两阶段判空后再写入，失败时精准识别并分离 `synced_codes` / `failed_codes`；
   - [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py) 新增进程锁 `_LOCAL_COMMIT_LOCK`、16S 跨库写入告警容错（`sequence_warnings`）与 `remote_first` 部分成功局部落盘（`partial_committed=True` / `partial_synced`），并补齐 `retry_remote_sync` 行号回填及写后连接器指纹刷新。
4. **新建属表汇总登记、单字段校验与前端闭环**：
   - `ensure_genus_sheet` 支持仅写 `编码汇总` 第 0/1 列（保留第 2+ 列冰箱示意草图与白名单隔离）；新增 `validate_preservation_field_updates` 校验单字段回写合法性；
   - 前端 [usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue) 与 [GenusRulesPanel.vue](../../../src/web-next/src/views/Strain/modules/taxonomy/components/GenusRulesPanel.vue) 补齐 `missing_sheets` / `timeout` 原地恢复按钮、行内编辑实时格式解锁、连接器联动及属码看板同步建远程属表。

## 7. 快照清理与删除样本联动远端表格清理能力实测

1. **同步快照历史可控清理与路径穿越防护**：
   - 后端 [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 与 [biobank_connectors.py](../../../src/backend/routes/biobank_connectors.py) 新增 `delete_sync_run`（`DELETE /api/biobank/sync/runs/{run_id}`）与 `prune_sync_runs`（`POST /api/biobank/sync/runs/cleanup`），通过 `.resolve().is_relative_to(self.snapshots_dir.resolve())` 强制拦截快照目录外任意越界路径操作；
   - 前端 [ConnectorsModule.vue](../../../src/web-next/src/views/Strain/modules/connectors/ConnectorsModule.vue) 与 [useConnectorsWorkspace.ts](../../../src/web-next/src/views/Strain/modules/connectors/composables/useConnectorsWorkspace.ts) 在「同步历史与本地快照」面板补齐单行「清理」、顶部「保留最近 5 条」与「清空全部快照」（二次确认并自动关闭失效预览弹窗）。
2. **样本删除联动清空远端业务列（留位不删行）与一致性护栏**：
   - [remote_sheet_writer.py](../../../src/backend/services/biobank/remote_sheet_writer.py) 新增 `clear_strain_rows_remote`：严禁物理 `delete_rows`（防止下方预铺编号与孔位行号漂移），跳过表头与示例行，按主键重定位目标行后分段 `clear_range` 清空除 `保存位置` 外的全部业务列并跨会话导出复核；
   - [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py) 新增 `delete_strain_records_with_remote` 与 [strains.py](../../../src/backend/routes/strains.py) 删除路由联动：远端清理失败则本地记录与关联 16S 序列零删除，杜绝下次同步“幽灵复活”；远端清理确认或部分确认后级联清理本地台账与 16S 序列并刷新连接器指纹；
   - 前端 [settingsAndStrain.ts](../../../src/web-next/src/bridge/domains/settingsAndStrain.ts)、[actions-records.ts](../../../src/web-next/src/stores/strain/actions-records.ts)、[useSampleDetail.ts](../../../src/web-next/src/components/strain/detail/useSampleDetail.ts) 与 [StrainListContainer.vue](../../../src/web-next/src/components/strain/list/StrainListContainer.vue) 取消乐观预删，待后端确认后再移除列表项并提示保留孔位说明。
3. **沙盒实网联调实测（`BioStation_DEL_Sandbox`，全项通过）**：
   - **隔离快照清理与防穿越验证**：验证越界路径 `../outside_guard.txt` 被拦截（`traversal_blocked=True` 且外部文件完好），单条清理删除 `1` 条/文件 `1` 个，`keep_latest=1` 保留最新 `1` 条并清理 `2` 条旧快照；
   - **远端留位清行真实联调（总耗时 `57.44 s`，删除联调段 `13.85 s`）**：在白名单沙盒页写入示例行及 `DELS0001`、`DELS0002`（第 4 行 `DELS-AA-04~06`）后执行 `delete_strain_records_with_remote(["rec_dels_0002"])`；跨会话导出回读确认 `DELS0002` 已清空而第 4 行 `保存位置` 仍保留 `DELS-AA-04~06`，第 3 行 `DELS0001` 与第 2 行示例行完好无损，本地沙盒记录与 16S 序列已归零；
   - **测试页回收与零污染核验**：已删除 `BioStation_DEL_Sandbox`（`deleted=True, saved=True`），最终跨会话导出核对 `20` 张正式工作表行数 `100%` 零改动。

