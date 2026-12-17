# 腾讯文档配型谱推送核验、拉取截断与双机差异诊断修复记录

## 1. 现场问题现象与根因定位

1. **推送经常不完整且随后误判“完全一致”**：
   - 配型矩阵主要包含 `+`、`++`、`+++`、`-` 等以公式符号开头的文本；远端批量写入遭腾讯文档引擎拒绝时，`TencentDocsSheetDBSession._write_cell_chunk_adaptive()` 仅在二分至单格时才加前导 `'` 回退，造成单批 200 格递归裂变为海量单格 RPC 并触发超时或部分漏写。
   - `_ensure_wide_columns_loaded()` 与 `_ensure_tall_rows_loaded()` 仅探测首二行/列，且长表一旦遇到局部空白块（如行 256）即过早 `break` 放弃后续分片拉取；同时 `read_sheet_live()` 与 `_cell_display_values_equal()` 未统一剥离公式转义前导单引号。
   - `matching_sheet_sync.py` 忽略 `wait_until_saved()` 状态回报，`_verify_pushed_groups()` 仅核验第 1 行表头与非空行列数而不比对数据格与 `truncated` 标志，且即便 `verified=False` 仍向连接器写入最新 `last_fingerprint` 并返回成功状态，导致残缺结果被锁死且后续推送跳过全部单元格。
   - 推送与回读边界采用本地估算 `max_rows` / `max_cols`，未参考远端表真实 `row_count` / `col_count`，导致超过 40 列的旧宿主尾列既未读取也未被清理。
2. **拉取数据存在截断、杂列污染与作用域残留**：
   - 腾讯文档导出的 `.xlsx` 工作表 XML 中 `<dimension>` 标签范围常小于实际有值列/行，`openpyxl.load_workbook(..., read_only=True)` 在 `parse_xlsx_workbook_sheets_indexed()` 中未调用 `ws.reset_dimensions()`，静默截断第 10 列等右侧列。
   - `_extract_single_matrix_rows()` 未过滤空白列合成表头 `Col_\d+`，`parse_compact_grade()` 未兼容全角 `＋`/`－`/`—`，`_resolve_matrix_consensus_target()` 在命中已绑定 ID 映射后未合并仅存在于 `by_pair_names` 中尚无 `host_strain_id` 的历史测定，且全局推送未清理残留的 `mapping_profile["panel_id"]`。
3. **远程主机 `6817`、腾讯文档 `6495`、本地主机 `6607` 口径差异说明**：
   - 本地 `6607` 条记录（93 株噬菌体 × 153 株宿主）经配对折叠后为 `6495` 对唯一组合（多出 `112` 条为多日期复测）；远程 `6817` 条推入默认 `compact_matrix` 模式后同样只写入 `6495` 个矩阵配对单元（共 `24945` 个单元格），且矩阵回拉会跳过 `-汇总` 表与历史复测明细；此外本地 `CloudDbSyncScheduler` 处于 `auto_sync_enabled=False` / `target_mode='shadow'`（`sync_outbox` 尚余 `4214` 条待同步）。

---

## 2. 修复与改造清单

1. **驱动与导出解析层**（`src/backend/services/biobank/connectors/tencent_docs_browser.py`、`src/backend/services/biobank/tencent_docs_sheet_db.py`）：
   - 在 `parse_xlsx_workbook_sheets_indexed()` 中对每张表执行 `ws.reset_dimensions()`；
   - `_write_cell_chunk_adaptive()` 提取 `_build_formula_prefixed_text_chunk()`，批次拒绝时先整批加前导 `'` 重试，消灭二分拆批雪崩；
   - 拓宽 `_probe_unloaded_wide_cols()` / `_probe_unloaded_tall_rows()` 探测采样点，调整 `_ensure_wide_columns_loaded()` 与 `_ensure_tall_rows_loaded()` 容忍局部空段（连续 3 个 256 行块全空再停止）；
   - `read_sheet_live()` 新增 `_strip_display_formula_quote()` 对齐展示文本，`wait_until_saved()` 延长静默落盘等待上限。
2. **配型远端推送闭环与回拉容错**（`src/backend/services/biobank/matching_sheet_sync.py`、`src/backend/services/biobank/sync_pipeline.py`、`src/backend/services/biobank/matching_analytics.py`）：
   - 新增 `_compute_live_read_bounds()` 与 `_read_sheet_live_complete()`，结合远端 `row_count`/`col_count` 与 `truncated` 标志读取全量区域，彻底清理越界旧尾列/尾行；`_cell_display_values_equal()` 兼容前导公式单引号等价比较；
   - 新增 `_verify_single_sheet_content()` 实现表头、截断状态、行列边界及全量网格逐格内容校验；`wait_until_saved()` 报异常或回读校验失败时，`push_matching_to_remote()` 返回 `ok=False, verified=False`，经 `_record_push_failure_audit()` 写入 `failed` 审计与 `last_error`，禁止更新 `last_fingerprint`；全局推送完成后移除残留 `panel_id`；
   - `_extract_single_matrix_rows()` 跳过 `Col_\d+`，`parse_compact_grade()` 归一化全角加减括号，` _resolve_matrix_consensus_target()` 去重合并同配对历史行。
3. **前端状态提示拦截**（`src/web-next/src/views/Strain/modules/connectors/composables/useConnectorsWorkspace.ts`、`src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue`）：
   - 当推送结果返回 `verified === false` 时统一弹出 `warning` 警告通知，禁止弹出绿色 `success` 提示。

---

## 3. 验证结果（2026-12-17）

- `ruff check src/backend/services/biobank/ src/backend/routes/biobank_connectors.py` 及所涉 5 份测试文件：`All checks passed!`
- `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
- 后端定向单元测试（`test_biobank_matching_online_sync.py`、`test_biobank_matching_option1_sync.py`、`test_tencent_docs_sheet_db.py`、`test_biobank_connectors_and_plugins.py`、`test_biobank_online_sync_and_scheduler.py`）：`97 passed in 30.22s`
- 前端 `eslint`、`npm run build`（`vue-tsc -b && vite build`）及定向 `vitest`（`connectorsModule.test.ts`、`matchingModule.test.ts` 共 27 条）全部通过。

---

## 4. 实机日志深度定位与二次加固（企业版保存静默 + 重载服务端核验）

1. **现场实机现象复盘**：
   - 在提交 25 块新实验板（新增千余条配型记录）后连续触发 3 次 `POST /push-matching`，均在 19-30 秒内返回 HTTP 200 且无任何错误日志，但腾讯文档在线表依然未完整落盘。
2. **根因确认**：
   - **企业版静默状态栏 + 伪内存校验**：企业版 `saas.docs.qq.com` 顶部无 `#status-tips-content` 文本；`wait_until_saved()` 等待 `networkidle`（忽略 WebSocket 长连接与前端防抖 OT 队列）后在 1.2 秒后提前退出；紧接着 `_verify_pushed_groups()` 读取同一浏览器标签未发出/未落盘的本地 `SpreadsheetApp` 内存模型误判为 `verified=True`，随即关闭浏览器强杀未完结 WebSocket 帧，且 `_collect_remote_snapshots` 跳过 `-汇总` 表导致多次连点均无冲突告警地重复丢包。
   - **后台非激活页签写盘与单一名称框跳转脆弱**：`batch_set_cells` / `clear_range` / 行列 DDL 操作未提前切激活目标页签（`activate=True`）；`clear_range` 后备路径未分片；`_jump_to_cell_for_lazy_load` 单靠 `input.bar-label` 失败时静默 `break` 且未标记 `truncated`。
3. **本轮加固实现**（[tencent_docs_sheet_db.py](../../src/backend/services/biobank/tencent_docs_sheet_db.py)、[matching_sheet_sync.py](../../src/backend/services/biobank/matching_sheet_sync.py)）：
   - **HTTP + WebSocket 帧静默追踪与 `beforeunload` 脏检查**：在 `page.goto` 前通过 `_attach_network_monitors()` 监听全量请求与 WebSocket 收发帧；扩展多选择器保存提示扫描；在无提示状态下强制确认 `beforeunload` 无未保存钩子、在途请求归零、WebSocket 静默 `>= 2.0s` 且最后写盘后至少等待 `2.5s`。
   - **写前激活目标页签与懒加载多路降级**：`batch_set_cells`、`clear_range` 及行列结构 DDL 执行前一律 `activate=True`；`clear_range` 大区域回退自动按 200 格分片清零；抽取 `_jump_to_cell_for_lazy_load()` 依次尝试多套名称框选择器及 JS 视图滚动/选区接口（`sh.scrollTo` / `view.scrollToCell` / `selectionApi.select`），彻底失败时标记 `_lazy_load_incomplete_sheets` 并置 `truncated=True` 拦截半读差异推写。
   - **服务端重载强校验**：新增 `reload_for_server_verification()`，当存在实际远端写入时在 `wait_until_saved()` 结束后触发浏览器整页重载（同步拦截 `beforeunload` 弹窗）并重新从服务端拉回全量工作表逐格比对，彻底消灭页内内存假阳校验。
   - **可观测日志增强**：`_sync_remote_groups_and_verify()` 输出目标表列表、写入/清理/跳过计数与保存确认态 `INFO` 摘要日志。
