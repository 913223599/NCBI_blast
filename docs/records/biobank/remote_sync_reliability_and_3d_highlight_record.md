# 冻存管 3D 橙色定位高亮、远程共享表格读写可靠性优化与远端删改同步修复记录

## 1. 背景与待解问题

针对菌毒种库与在线文档直连场景中的四项实际痛点进行全链路排查与修复：
1. **3D 冻存盒定位标记不够显眼**：台账定位到冻存盒内冻存管时，脉冲环颜色 `#06b6d4` 与冷蓝色管盖/盒盖融为一体。
2. **远程共享表格读写耗时过长且“远端已改好但本地仍在等待返回”**：单次写回后强制冷启动第 2 个 Chromium 导出整本 `.xlsx`、重复执行浏览器环境自检与 `icacls`、硬编码固定等待及 `N+1` 实时单元格往返。
3. **网络中断或卡顿引发远端“写了一半残留”**：跨表写回/清理/建表缺少回滚补偿、`wait_until_saved` 读到写前旧 `"已保存"` 提前杀浏览器、单行两段 `clear_range` 行内撕裂以及断点重试触发撞号死锁。
4. **远端手动删除/修改后本地点击同步静默失效不报错**：存在多处静默吞并变更环节，返回 HTTP 200 但本地列表未更新。

---

## 2. 核心排查根因与改造方案

### 2.1 台账定位 3D 冻存管高亮改橙色
- **几何与材质分离**（`src/web-next/src/components/strain/freezer3d/geometryBuilders.ts`、`boxDetailBuilder.ts`）：新增独立加宽定位脉冲环几何 `locateHighlightRingGeo`（内径 `0.38`、外径 `0.60`，不影响空孔悬停占位环 `hoverGhostTubeGroup`），将 `highlightRingMat` 颜色改为暖橙色 `#ff6b00` 并设 `toneMapped: false` 防止色调映射压暗。
- **浮动呼吸动效**（`src/web-next/src/components/strain/freezer3d/Freezer3DSceneController.ts`）：在保持 `HIGHLIGHT_PULSE_HZ = 1.0`（`<= 1.2 Hz`）的前提下，为脉冲环增加轻微上下浮动 `floatY` 与 `0.72~1.0` 透明度呼吸范围。

### 2.2 远程表格读写提速与阻塞消除
- **浏览器环境自检与子进程优化**（`src/utils/headless_browser_manager.py`）：`icacls` 与安装子进程补齐 Windows `CREATE_NO_WINDOW` 隐藏窗口标志；`get_cached_browser_report` 引入 `300s` TTL 缓存，`get_launch_options` 与 `TencentDocsBrowserConnector._ensure_browser_ready` 复用缓存报告，消除重复扫描与子进程启动。
- **导出菜单动态短轮询与真实错误透出**（`src/backend/services/biobank/connectors/tencent_docs_browser.py`）：移除导出菜单入口固定 `time.sleep(1.5)` 与 `0.8s` 固定等待，改为 `0.15s` 短轮询探测菜单与子菜单；Wait 仅对超时容错，透出下载异常真实根因；后续（`v2.7.8`）补齐 `_wait_spreadsheet_app_ready` 等待慢载大表 `SpreadsheetApp.workbook.worksheetManager` 就绪、`page.wait_for_function` 超时智能降级与 `_ensure_submenu_visible` 防延迟弹出后重复点击误关（含 `_last_export_stage` 失败阶段诊断字段）。
- **页内读取与写入防卡死**（`src/backend/services/biobank/tencent_docs_sheet_db.py`）：
  - `__enter__` 设置 `page.set_default_timeout(20000)` 并合并检测 `worksheetManager.getSheetList().length > 0`，缩短固定等待；
  - `read_sheet_live` 默认扫描上限放宽至 `10000`，新增连续 `150` 空行早停，修复空网格超 `5000` 行误判 `truncated=True` 永久拒写；
  - 新增 `read_cells_batch_live` 消除 `_stage_plan_updates` 中每行多次 `read_cell_live` 的 `N+1` CDP 往返；
  - `_run_mutation` 对真实 Playwright 页面脚本封装 `25000ms` `Promise.race` 超时守卫，防止云端 ACK 丢包造成永久挂起；
  - `close()` 使用嵌套 `try ... finally` 确保 Playwright 驱动与 `profile_lock` 必定释放。
- **写后同会话实时回读校验免二次冷启动**（`src/backend/services/biobank/remote_sheet_writer.py`）：`write_strain_items`、`update_strain_fields_remote`、`clear_strain_rows_remote` 在 `wait_until_saved` 确认落盘后直接在同会话内执行 `_verify_live_written_rows` / `_verify_live_cleared_rows` 核对并立即失效本地缓存；仅在保存提示超时或同会话核对异常时自动降级跨会话导出复核。

### 2.3 原子性保护与防半写入回滚
- **保存状态机防假阳性**（`tencent_docs_sheet_db.py`）：新增 `mark_pre_mutation_state()` 与毫秒级非阻塞 DOM 读取 `_read_status_tip_fast`（消除 `locator.inner_text()` 30s 卡死）；`wait_until_saved` 识别 `"保存失败"` / `"offline"` 立即中止返回 `network_error=True`，区分“由 `saving` 转为 `saved`”与“无变化旧提示需经 1.2s 静默观察”。
- **跨分表写回失败自动逆序回滚与重试幂等跳过**（`remote_sheet_writer.py`）：`_stage_plan_updates` 捕获写前单元格快照；`_dispatch_plan_updates` 在多表写回中途报错时逆序将前序分表还原；`write_strain_items` 新增 `allow_idempotent_existing`（`PreservationService.retry_remote_sync` 自动启用）以幂等跳过已完整落盘记录。
- **整表一次清理消行内撕裂 & 建表空壳自愈**（`remote_sheet_writer.py`）：`_clear_sheet_group` 将单行两段 `clear_range` 合并为分表级一次 `batch_set_cells`，支持多表失败回滚并在 `_is_cleared_grid_row_clean` 校验除保存位置外全列清空；`ensure_genus_sheet` 写表头失败自动 `delete_sheet` 回滚，遇到无表头空壳坏表自动补齐表头；修复 `update_strain_fields_remote` 中 `ds is None` 误判成功的漏洞。
- **按文档 URL 隔离缓存与并发锁补全**（`tencent_docs_browser.py`、`preservation_service.py`、路由）：导出缓存改为按 `doc_url` 哈希命名并通过 `os.replace` 原子写及 `tencent_docs_profile_lock` 加锁读；补齐 `create_remote_genus_sheet` / `retry_remote_sync` / `update_remote_strain_fields` 的 `_LOCAL_COMMIT_LOCK` 与 `sample_type` 路由；`ProfileBusyError` 在路由层映射为 HTTP `409 Conflict`。

### 2.4 远端手动删改同步静默失效修复（7 项根因全闭环）
1. **向导缓存穿透与默认范围**（`SyncPreviewDrawer.vue`）：`loadSheets`、`runPreview`、`commitSync` 均强制传 `force_refresh: true` 穿透 120 秒导出短缓存；`strain_records` 连接器默认选定 `__all_strain_sheets__` 防误读首表 `编码汇总`。
2. **指纹旁路覆盖清理与强对比**（`preservation_service.py`、`sync_scheduler.py`、`useConnectorsWorkspace.ts`）：移除 `_refresh_connector_fingerprint_after_write` 对 `last_fingerprint` 的旁路覆写（仅保留 `invalidate_cached_export`）；手动点击「立即检查并同步」传 `force_sync: true`；`keep_local` 遇冲突时不覆写 `last_fingerprint`。
3. **远端删除真实同步与强资产保护**（`sync_pipeline.py`）：新增 `delete_missing_mode="prune_unreferenced"`，支持全表与单分表精准作用域缺失清理；自动物理删除无序列/配型等强资产关联的远端缺失记录并调用 `reconcile_freezer_occupancy` 释放物理孔位；含 `0` 行防误清空熔断（`deletion_guard_triggered`）；受保护记录在台账列表中以 `远端已删` 橙色徽章显式提示（`StrainListTable.vue`）。
4. **字段清空与备注同步**（`strain_sheet_normalizer.py`、`sync_pipeline.py`）：`_EXTENDED_META_ALIASES` 新增 `notes` 备注列映射；`UPDATE records` 去掉对 `position`、`code_source`、`code_category`、`code_genus`、`code_serial` 及未绑物理冰箱时 `box_id` 的 `COALESCE` 吞值；主键匹配统一按 `sample_code.strip().upper()`。
5. **刷新节流穿透**（`src/backend/routes/strains.py`、`settingsAndStrain.ts`、`actions-sync.ts`）：`invalidate_cache()` 同步清零 `_last_load_time`，`GET /api/strain/load` 新增 `force=true` 参数；`initFromDatabase` 遇 `throttled` 自动延迟重试最多 2 次，支持 `isLoading` 期间 `pendingForceReload` 排队补拉，报错时不覆写已有内存数据；WS 广播回调触发 `initFromDatabase(true)`。

---

## 3. 验收结果

- **后端静态检查**：`ruff check` 与 `ruff check --select C901 --config "lint.mccabe.max-complexity=25"` 全部通过；`pyrightconfig.ci.json` `0 errors, 0 warnings, 0 informations`。
- **后端定向单测**：`pytest tests/test_headless_browser_manager.py tests/test_tencent_docs_sheet_db.py tests/test_biobank_online_sync_and_scheduler.py tests/test_biobank_preservation_workflow.py tests/test_biobank_connectors_and_plugins.py tests/test_freezer_occupancy_reconcile.py tests/test_repo_hygiene.py -q` 共 `94 passed`。
- **前端静态检查与构建**：定向 `eslint` 0 错误；`vitest run`（`freezer3d.test.ts`、`connectorsModule.test.ts`、`preservationWorkbench.test.ts`、`actionsSync.test.ts`、`components/strain/__tests__/`）共 `7 passed (96 tests)`；`npm run build`（`vue-tsc -b && vite build`）通过。
