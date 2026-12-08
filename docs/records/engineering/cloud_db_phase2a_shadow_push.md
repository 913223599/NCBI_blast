# TiDB Cloud 单集群双库 Phase 2A 影子推送与巡检缺表修复研发记录

## 1. 任务目标与阶段边界

基于 [cloud_database_schema_and_indexes.md](../../specs/cloud_database_schema_and_indexes.md)（v2.1）第 5.2 节与第 7 节要求，本轮在已初始化的 TiDB Cloud `biobank` 单集群双库（`biobank_bacterial` / `biobank_viral`）之上完成两项工作：

1. **修复双库一致性巡检未初始化报错（1146）**：在执行 8 项跨库只读检查前先核验 `information_schema.TABLES`，缺表时返回 `error_code="schema_not_initialized"`、`missing_tables` 与中文引导，并在前端设置页展示温和的未初始化提示。
2. **完成 Phase 2A（本地 -> 云单向影子推送 / Shadow Push）**：建立本地持久化 Outbox 队列、本地 SQLite 到 v2.1 云库物理表行映射、4 MiB / 2 MiB 字节闸门、分段连接复用与原子乐观锁推送引擎、设置页灰度控制台与 Phase 2A 门禁测试（T01/T02/T05/T06/T07/T10）。

本阶段严格守住边界，未提前开发 Phase 2B（云端拉取）与 Phase 2C（全量哈希对账），未改动 `version.json`，未修改真实云库或本地业务库记录。

---

## 2. 核心设计与交付清单

### 2.1 一致性巡检前置缺表校验

- [backup_and_audit.py](../../../src/backend/services/cloud_db/backup_and_audit.py)：新增 `_AUDIT_REQUIRED_TABLES`（5 张核心表：`bacterial_samples`、`sample_slot_occupancies` 与病毒库 `viral_samples`、`sample_slot_occupancies`、`phage_host_assays`）与 `_check_audit_required_tables`。当云库未初始化时阻断执行后续 SQL，直接返回 `schema_not_initialized` 与缺失表清单。
- [test_cloud_db_backup_and_audit.py](../../../tests/test_cloud_db_backup_and_audit.py)：更新既有 `FakeCursor` 兼容前置查询，新增 `test_run_consistency_audit_missing_tables_returns_friendly_error`。

### 2.2 本地行映射与字节闸门（`row_mapper.py`）

- [row_mapper.py](../../../src/backend/services/cloud_db/row_mapper.py)：
  - **确定性 UUIDv5 生成器**：
    - `make_slot_occupancy_id(sample_id, box_id, slot_number)` 按三元组计算 UUIDv5，消除同一孔位释放后被新菌株复用时的主键碰撞（T06/T07）；
    - `make_assay_id(external_row_key)` 与 `make_analysis_link_id(sample_id, module, task_id)` 保证配型明细与分析关联跨设备幂等。
  - **数据清洗与硬性闸门**：
    - `validate_and_normalize_row` 对照 `schema_registry` 剔除 4 个虚拟生成列及冗余字段；
    - 拦截 `TMP-` 前缀离线临时编号（`temp_sample_code_blocked`）；
    - 细菌 WGS 及 `> 2 MiB` 序列正文自动置空 `sequence_text = None`，并补算 `seq_sha256` 与 `seq_len`；
    - `sanitize_storage_uri` 仅放行 `r2://`/`s3://`/`oss://`/`cos://`/`https://`/`http://`/`smb://`/`nas://`/`biobank://` 等共享存储 URI，过滤本机盘符与 `file://` 路径；
    - 整行 UTF-8 实际字节总和达到 `4 MiB` 时直接阻断并输出 `row_payload_too_large`（T10）。
  - **只读存量映射**：`extract_local_rows_for_target` 以 SQLite `?mode=ro` 只读映射细菌 10 张同步表与病毒 13 张同步表（含一株三管孔位展开与 `phage_assay_curves` 曲线拆分）。

### 2.3 本地持久化 Outbox 与冲突台账（`outbox_store.py`）

- [outbox_store.py](../../../src/backend/services/cloud_db/outbox_store.py)：
  - 幂等创建 `sync_outbox`、`cloud_sync_state`、`cloud_sync_conflicts` 三张本地表及索引；
  - 全局同步总开关 `get_sync_enabled` 默认返回 `False`，所有自动/正式推送必须显式开启后执行；
  - 支持 `enqueue_outbox_event` 与外部 `sqlite3.Connection` 同事务写入，支持 `enqueue_sample_move_or_delete_with_slots` 同事务级联记录样本软删/移盒与旧孔位软删（T06）；
  - `fold_pending_outbox` 按 `(db_target, table_name, entity_id)` 折叠多条 `pending` 变更，保留最早的 `base_sync_version` 与最新的 `operation`/`payload`；
  - `enqueue_local_snapshot` 基于 `payload_hash` 与最新 `pending`/`pushed` 状态实现增量扫描去重入队。

### 2.4 增量推送引擎与门禁用例（`push_engine.py`）

- [push_engine.py](../../../src/backend/services/cloud_db/push_engine.py)：
  - **安全与预演**：`dry_run=True` 绝对只读，不连接、不写入云端及本地队列/冲突表；`dry_run=False` 严格校验 `sync_enabled`，连接强制使用 `ssl.create_default_context(cafile=certifi.where())` 与 `SET time_zone = '+00:00'`；
  - **分段连接与独立短事务**：遵循拓扑依赖顺序推送；序列/曲线/保藏大表批大小限 `30`、普通表限 `100`；通过 `_SegmentedConnectionManager` 在达到批数上限或秒数阈值后主动重连；每批独立 `commit()`，失败单批 `rollback()` 不影响前序已提交批次；
  - **原子乐观锁与冲突甄别**：批前轻量预检主键与二级唯一键（`active_sample_code` / `active_slot_key` / `active_external_row_key` / `active_link_key`）；更新必须执行 `UPDATE ... SET ..., sync_version = sync_version + 1, updated_at = CURRENT_TIMESTAMP(3) WHERE <pk> = %s AND sync_version = %s` 并严查 `cursor.rowcount == 1`；对 `phage_host_assays`、`sample_analysis_links` 支持软删原 `id` 复活更新；新增遇 `1062` 冲突自动回查云端区分同指纹幂等重试与异端撞号/撞孔；全面支持 3 张非 `id` 主键同步表（`bacterial_genus_rules.genus_code`、`viral_genus_rules.genus_code`、`phage_assay_curves.assay_id`）；推送结束向云端 `cloud_sync_runs` 写入审计记录。
- [test_cloud_db_outbox_and_mapper.py](../../../tests/test_cloud_db_outbox_and_mapper.py) 与 [test_cloud_db_push_engine.py](../../../tests/test_cloud_db_push_engine.py)：完整覆盖 T01、T02、T05、T06、T07、T10、总开关保护、只读 `dry_run`、分段重连与 3 张非 `id` 主键表。

### 2.5 Phase 2A 薄路由与设置页灰度控制台

- [settings.py](../../../src/backend/routes/settings.py) 与 [test_cloud_db_routes_phase2a.py](../../../tests/test_cloud_db_routes_phase2a.py)：新增 `GET /api/settings/cloud_databases/sync/status`、`POST /api/settings/cloud_databases/sync/toggle`、`POST /api/settings/cloud_databases/{profile_id}/push` 三条薄路由，函数内延迟导入并经 `run_in_threadpool` 执行，状态变更通过 `broadcaster.broadcast` 通知前端。
- 前端文件：[cloudDb.ts](../../../src/web-next/src/bridge/domains/cloudDb.ts)、[useCloudDbPanel.ts](../../../src/web-next/src/components/settings/useCloudDbPanel.ts)、[CloudDbPanel.vue](../../../src/web-next/src/components/settings/CloudDbPanel.vue)、[cloudDbPanel.css](../../../src/web-next/src/components/settings/cloudDbPanel.css)、[zh_CN/shell.json](../../../src/resources/locales/zh_CN/shell.json)、[en_US/shell.json](../../../src/resources/locales/en_US/shell.json)、[CloudDbPanel.test.ts](../../../src/web-next/src/components/settings/__tests__/CloudDbPanel.test.ts)：
  - 增加「Phase 2A · 本地->云单向影子推送（灰度）」控制台：全局总开关、Outbox 四态统计、双库 Dry-Run 影子预演与需 `useConfirmDialog` 二次确认的正式推送、分表明细、冲突与阻断审阅表；
  - 前后端字段兼容：`normalizePushBreakdown` 与 `syncReviewRows` 兼容推送引擎返回的短键名（`planned`/`pushed`/`conflict`/`blocked`）与 `blocked_previews` 明细；
  - 一致性巡检优化：`schema_not_initialized` 返回温和的缺失表引导横幅。

---

## 3. 联调与真实只读库映射预览

基于只读方式读取本地生产库 `database/strain.db` 与 `database/sequences.db` 执行内存影子预演（`dry_run=True, bootstrap_snapshot=True`，未修改业务库与云库）：
- **细菌库 (`bacterial`)**：计划 `1973` 行、校验通过 `1973` 行、阻断 `0` 行（`bacterial_genus_rules` 21、`freezers` 3、`bacterial_samples` 484、`sample_slot_occupancies` 1452、`bacterial_sequences` 1、`preservation_batches` 4、`preservation_batch_items` 8）。
- **病毒库 (`viral`)**：计划 `178` 行、校验通过 `178` 行、阻断 `0` 行（`viral_genus_rules` 20、`freezers` 3、`viral_samples` 64、`sample_slot_occupancies` 12、`phage_host_assays` 76、`preservation_batches` 1、`preservation_batch_items` 2）。

---

## 4. 真机首次推送超时排错与批量自愈加固

在真实 TiDB Cloud（`alicloud-ap-southeast-1`）首轮全量上云测试中，暴露并根治了 4 个传输层与分批问题：
1. **冰箱大 JSON 单批超时（`2006 Write Timeout`）**：本地 3 台冰箱 `structure` 原始 JSON 每行约 1.82~1.87 MB，同批 3 行合计超 5.5 MB 导致跨境写入超时。改为在 `row_mapper._extract_freezers` 紧凑序列化（降至约 1.56~1.61 MB）、`push_engine` 对 `freezers` 强制单行分批（`_SINGLE_ROW_TABLES` + `_BATCH_MAX_BYTES = 1_500_000` 动态字节分批）并将 `read_timeout`/`write_timeout` 下限抬升至 `60s`。
2. **断连未弃用触发 `(0, '')` 连环雪崩**：批事务抛 `2006`/`TimeoutError` 后原逻辑未丢弃坏死连接，导致后续批次复用已断 socket 连续触发 `InterfaceError: (0, '')`。新增 `_SegmentedConnectionManager.reset_broken()` 与 `_is_connection_error()`，遇到连接错误立即销毁重连并在单批首次尝试透明重试 1 次。
3. **纯新增逐行 `INSERT` 引发前端 90s 超时**：千级新增记录逐行往返耗时长。新增 `_execute_bulk_insert_rows` 对同批无冲突纯新增行合并为单条多行 `INSERT`（遇 `1062` 自动回退逐行甄别，保留 T01/T05/T07 语义），并将 [cloudDb.ts](../../../src/web-next/src/bridge/domains/cloudDb.ts) 的 `push_cloud_db_outbox` 超时放宽至 `180000ms`。
4. **失败队列自动断点续传**：在 [outbox_store.py](../../../src/backend/services/cloud_db/outbox_store.py) 新增 `requeue_failed_outbox`，`push_outbox_to_cloud` 默认 `retry_failed=True` 在推送前仅将上次 `failed` 状态复位为 `pending`（不触碰 `conflict`/`pushed`）。

---

## 5. 首轮真机推送后的三项体验与一致性优化

针对首次真实推上云后反馈的「`freezers` 载荷过大拖慢吞吐」「双库巡检报告 30 条噬菌体正式宿主孤儿引用」「推送过程缺少前端实时进度条」三项问题，在不改变数据库表结构契约的前提下完成以下优化：

1. **`freezers.structure_json` 无损可逆稀疏化瘦身（`row_mapper.py`）**：
   - 新增 `compact_freezer_structure_json` 与 `expand_freezer_structure_json` 并在 `_extract_freezers` 中启用紧凑稀疏化：对未占用且仅含 `row/col/label/occupied` 基础键的纯空孔位占位符做剔除，在所属冻存盒节点打标 `positions_sparse: true`；保留已占用孔位及附带额外元数据的孔位，后续 Phase 2B 拉回时可无损还原完整 `rows * cols` 孔位矩阵。
   - **只读本地生产库实测**：3 台冰箱总 JSON 体积从约 `5,586.8 KB` 压缩至 `249,956 B`（`244.1 KB`，瘦身 `95.6%`）；其中 `freezer_1796192583588`（`A1`）单台从 `1,869,174 B` 降至 `143,095 B`，且实测 `json.loads(orig_raw) == json.loads(expand_freezer_structure_json(compacted))` 往返完全一致。
2. **校准 `viral_samples.host_strain_code` 跨库关联口径（`row_mapper.py`）**：
   - 在 `_extract_samples_and_slots` 预构建细菌库全量 `bacterial_code_to_id` 与 `bacterial_id_to_code` 映射索引，新增 `_resolve_viral_host_fields`：仅当命中细菌主表正式 `sample_code` 或 `id` 时才写入 `host_strain_code` / `host_strain_id`；对历史外部或非标准原编号（如 `QB27`、`QB278`、`QB499透`）不再误写入正式跨库关联字段，而是归入 `initial_host_code`。
   - **只读本地生产库实测**：跨库正式宿主孤儿引用数量从 `30` 条降为 `0` 条，且变更后的 `payload_hash` 可在下一次推送中通过乐观锁自动刷新云端存量记录。
3. **前后端 WebSocket 实时推送进度条**：
   - 后端 [push_engine.py](../../../src/backend/services/cloud_db/push_engine.py)：`push_outbox_to_cloud` 新增可选参数 `progress_callback`，新增异常隔离辅助 `_emit_progress` 与外层循环拆分 `_execute_all_tables`（保持圈复杂度合规），在 `scanning`、按表逐批 `pushing`、`done` 与 `error` 阶段上报 `profile_id`、`dry_run`、`stage`、`current_table`、`processed_rows`、`total_rows`、`percent`、`pushed_count`、`conflict_count`、`failed_count`、`elapsed_sec`。
   - 路由层 [settings.py](../../../src/backend/routes/settings.py)：`push_cloud_db_outbox` 通过 `broadcaster.broadcast_sync("cloud_db_push_progress", payload)` 向前端实时推送事件。
   - 前端 [cloudDb.ts](../../../src/web-next/src/bridge/domains/cloudDb.ts)、[useCloudDbPanel.ts](../../../src/web-next/src/components/settings/useCloudDbPanel.ts)、[CloudDbPanel.vue](../../../src/web-next/src/components/settings/CloudDbPanel.vue)、[cloudDbPanel.css](../../../src/web-next/src/components/settings/cloudDbPanel.css) 及中英双语键（[zh_CN/shell.json](../../../src/resources/locales/zh_CN/shell.json)、[en_US/shell.json](../../../src/resources/locales/en_US/shell.json)）：新增 `CloudDbPushProgressEvent`、`pushProgress` 状态订阅与 `[data-testid="sync-push-progress"]` 实时进度条卡片，1:1 对称补齐 6 组 `cloud_db.sync_progress_*` 双语键。
4. **批前预检轻量列投影与前端本地实时计时器（根治「卡在 0.2s 并超时」问题）**：
   - **根因定位**：只读探针连接云端实测显示，`freezers` 第 3 台云端旧记录仍存有 `1,825,424 B` 完整 `structure_json`，`_prefetch_batch_remote_rows` 若投影全列在跨洋网络回拉 1 行大 JSON 即可阻塞超过 `90s` 甚至触发前端 `180s` 超时；而仅查主键/版本号等轻量列实测仅需 `0.25s`。此外前端此前完全依赖后端批末回调才刷新 `elapsed_sec`，导致单批等待期间界面数字停在 `0.2s` 呈假死观感。
   - **后端修复（[push_engine.py](../../../src/backend/services/cloud_db/push_engine.py)）**：新增 `_build_prefetch_columns`，令 `_prefetch_batch_remote_rows` 仅投影 `pk_col`、`sync_version`、`deleted_at` 与二级唯一键（`active_sample_code` / `active_slot_key` / `active_external_row_key` / `active_link_key`）；全列查询 `_build_select_columns` 仅保留给罕见 `1062` 碰撞后的 `_refetch_single_row` 指纹比对。
   - **前端修复（[useCloudDbPanel.ts](../../../src/web-next/src/components/settings/useCloudDbPanel.ts)、[CloudDbPanel.vue](../../../src/web-next/src/components/settings/CloudDbPanel.vue)、[cloudDbPanel.css](../../../src/web-next/src/components/settings/cloudDbPanel.css)）**：推送开始即启动 `250ms` 本地计时器 `startPushElapsedTimer` 平滑更新 `elapsed_sec`（收到后端事件时取最大值防倒退，结束/卸载时 `stopPushElapsedTimer` 清理），并为进行中的 `.cloud-sync-progress-track` / `.cloud-sync-progress-bar` 增加 `.is-active` 流光条纹动画。

---

## 6. 全栈质量门禁结果

| 门禁检查项 | 执行命令 / 范围 | 实测结果 |
| :--- | :--- | :--- |
| 后端 Lint | `ruff check src/backend/services/cloud_db tests/test_cloud_db_push_engine.py` | `All checks passed!` |
| 后端圈复杂度 | `ruff check --select C901 --config "lint.mccabe.max-complexity=25" src/backend/services/cloud_db` | `All checks passed!` |
| 后端类型检查 | `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` | `0 errors, 0 warnings, 0 informations` |
| 后端定向单测与守卫 | `.\.venv\Scripts\python.exe -m pytest tests/test_cloud_db_outbox_and_mapper.py tests/test_cloud_db_push_engine.py tests/test_cloud_db_routes_phase2a.py tests/test_repo_hygiene.py tests/test_static_safety_guards.py -q` | `61 passed in 10.14s` |
| 前端 Lint 与类型编译 | `npx eslint src/components/settings/useCloudDbPanel.ts src/components/settings/CloudDbPanel.vue src/components/settings/__tests__/CloudDbPanel.test.ts` 与 `npx vue-tsc --noEmit` | 全部零错误通过 |
| 前端组件单测 | `npx vitest run src/components/settings/__tests__/CloudDbPanel.test.ts` | `13 passed (13)` |
| 前端生产构建 | `npm run build` (`vue-tsc -b && vite build`) | `built in 17.63s`（1300 模块成功构建） |

