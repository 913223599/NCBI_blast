# TiDB Cloud 单集群双库 Phase 2B 云->本地只读拉取研发记录

## 1. 任务目标与阶段边界

依据 [cloud_database_schema_and_indexes.md](../../specs/cloud_database_schema_and_indexes.md)（v2.1）第 5.2 节契约 3 与第 7 节 Phase 2B 验收要求，本阶段完成云端 TiDB 双库（`biobank_bacterial` / `biobank_viral`）向本地 SQLite 的只读增量拉取、无损反向落盘与影子库实测核验：

- **只读原则**：拉取引擎仅向云端发送只读 `SELECT` 查询，绝不向云端写入任何变更；
- **影子优先**：未显式指定目标且 `target_mode="shadow"` 时强制落入隔离目录 `storage/cloud_db/shadow_pull/`，不触碰本地生产 `database/strain.db` 与 `database/sequences.db`；
- **0 乒乓回推**：拉取落盘过程绝不写入 `sync_outbox`，并按本地提取口径回填 `cloud_sync_entity_versions` 镜像哈希与远端 `sync_version`；
- **边界约束**：按用户指示本阶段暂不动前端设置页 UI，暂不开启 Phase 2C（每日哈希对账与冲突处置）或修改 `version.json`。

---

## 2. 核心设计与交付清单

### 2.1 游标、断点与版本基线持久化（`outbox_store.py`）

- [outbox_store.py](../../../src/backend/services/cloud_db/outbox_store.py)：
  - 幂等建表 `cloud_sync_cursors(device_id, db_target, table_name, last_cursor_ts, last_cursor_pk, in_flight_upper_bound_ts, in_flight_page_ts, in_flight_page_pk, last_pulled_rows, updated_at)` 与 `cloud_sync_entity_versions(db_target, table_name, entity_id, remote_sync_version, remote_updated_at, payload_hash, is_deleted, updated_at)`；
  - 导出游标管理 API：`get_table_cursor`、`clear_table_cursors`、`begin_table_pull_in_tx`、`save_pull_checkpoint_in_tx`、`commit_table_cursor_in_tx`、`upsert_entity_versions_in_tx`、`update_entity_hashes_in_tx`、`list_pull_cursors`、`save_last_pull_summary`、`get_pull_status`；
  - 升级 `_load_latest_active_hashes` 先加载 `cloud_sync_entity_versions` 中的 `is_deleted = 0` 拉取镜像哈希，再叠加本地未推/已推 Outbox 哈希，确保拉回后立即扫描本地存量时 `enqueued_count == 0`；
  - 新增 `_load_entity_versions_map`，使本地后续修改已拉回记录并入队时自动继承云端最新 `remote_sync_version` 作为 `base_sync_version`。

### 2.2 23 张同步表无损反向落库与影子对比（`local_applier.py`）

- [local_applier.py](../../../src/backend/services/cloud_db/local_applier.py)：
  - 导出路径规范：`DEFAULT_SHADOW_DIR`、`DEFAULT_SHADOW_STRAIN_DB`、`DEFAULT_SHADOW_SEQUENCES_DB` 与 `resolve_target_db_paths`；
  - `ensure_local_biobank_schema`：幂等创建全部业务表（`freezers`、`records`、`biobank_genus_rules`、`phage_host_assays`、`matching_panels`、`sample_analysis_links`、`sample_batches`、`biobank_attachments`、`preservation_batches`、`preservation_batch_items`、`sequences`），以及辅助镜像表 `cloud_slot_occupancies_mirror`、`cloud_assay_curves_mirror` 与 `outbox_store` 队列元表；不预插内置属码种子行，保证影子库完全反映云端内容；
  - `apply_pulled_page_in_tx`：统一映射并支持细菌 10 表 + 病毒 13 表（含 `bacterial_genus_rules.genus_code`、`viral_genus_rules.genus_code`、`phage_assay_curves.assay_id` 三张非 `id` 主键表）；
    - `freezers` 调用 `row_mapper.expand_freezer_structure_json` 将 `positions_sparse` 无损还原为完整 `rows * cols` 孔位拓扑；
    - `bacterial_sequences` / `viral_sequences` 当云端因超过 `2 MiB` 或 `WGS` 而 `sequence_text=None` 时保留本地已有正文，并在 `_apply_sequence_row` 避免无谓写回冗余 `seq_sha256`；
    - `_sync_sample_meta` 保留 `extra_meta_json` 原貌，仅当 `remote_sheet` 异于 `source_sheet`、或病毒 `host_strain_code` 异于由 `optimalHostCode` 自动推导的结果时才写回扩展字段；
    - `sample_analysis_links` 插入前清理同 `(sample_id, module, task_id)` 异 `id` 旧行防唯一约束冲突；`phage_assay_curves` 同步回填并级联清理 `phage_host_assays.od_curve_json`；
    - 全表支持 `deleted_at` 墓碑传播，且全过程零写入 `sync_outbox`；
  - `refresh_pulled_entity_hashes`：全库拉取完成后通过 `row_mapper.extract_local_rows_for_target` 重算本地镜像 `payload_hash` 并回填 `cloud_sync_entity_versions`；
  - `compare_shadow_with_local`：只读对比影子库与本地生产库全部同步表的行数、主键差集、展开后冰箱拓扑及业务字段语义等价性。

### 2.3 只读游标拉取引擎与薄路由（`pull_engine.py` / `settings.py`）

- [pull_engine.py](../../../src/backend/services/cloud_db/pull_engine.py)：
  - 复用 `push_engine` 的 `SSLContext` + `UTC` 参数解析、`_SegmentedConnectionManager` 分段连接复用与断连自动重试 1 次逻辑；
  - 每轮拉取前先执行 `SELECT CURRENT_TIMESTAMP(3)` 冻结 `upper_bound_ts`：
    - 首次全量：`WHERE updated_at <= %s ORDER BY updated_at ASC, <pk> ASC LIMIT %s`；
    - 增量第 1 页：`WHERE updated_at >= DATE_SUB(%s, INTERVAL 60 SECOND) AND updated_at <= %s ORDER BY updated_at ASC, <pk> ASC LIMIT %s`；
    - 第 2..N 页与断点恢复：`WHERE (updated_at, <pk>) > (%s, %s) AND updated_at <= %s ORDER BY updated_at ASC, <pk> ASC LIMIT %s`；
  - 对 `freezers` 按 1 行/页、大字段表限 20 行/页、普通表限 200 行/页分页；每页提交本地库并同事务推进 `in_flight_upper_bound_ts` / `in_flight_page_ts` / `in_flight_page_pk`，支持断网/强杀后从第 2 页精确续传（T04），整表完结后再清断点推进 `last_cursor_ts`；
  - 导出 `pull_cloud_to_local` 并支持 `scanning -> pulling -> done / error` 进度回调（异常隔离）。
- [__init__.py](../../../src/backend/services/cloud_db/__init__.py) 与 [settings.py](../../../src/backend/routes/settings.py)：
  - 新增 `GET /api/settings/cloud_databases/pull/status` 与 `POST /api/settings/cloud_databases/{profile_id}/pull`（默认 `target_mode="shadow"`，支持 `compare_with_local=True` 附加影子对比，且通过 `broadcaster.broadcast_sync("cloud_db_pull_progress", payload)` 广播进度；仅 `production` 模式成功时广播 `data_updated`）。

### 2.4 离线单元测试覆盖

- [test_cloud_db_pull_engine.py](../../../tests/test_cloud_db_pull_engine.py)（7 个离线核心用例）：覆盖首次全量/复合键翻页与 3 张非 `id` 主键表、增量 60s 回溯与上界屏蔽并发页漂移、T04 断连崩溃断点续传、软删墓碑传播与曲线置空、0 乒乓 + 稀疏冰箱还原 + WGS 正文保护 + `base_sync_version` 继承、shadow 隔离对比与进度回调/分段重连。
- [test_cloud_db_routes_phase2b.py](../../../tests/test_cloud_db_routes_phase2b.py)（2 个路由用例）：覆盖拉取状态查询、默认 `shadow` 拉取与 `compare_with_local`、`production` 广播、`cloud_db_pull_progress` 事件推送与异常兜底。

---

## 3. 真实 TiDB Cloud 只读影子库实测验证

基于真实 TiDB Cloud `biobank` 集群（`biobank_bacterial` / `biobank_viral`）执行只读全量拉取至 `storage/cloud_db/shadow_pull/`（零云端写 SQL、零触碰生产 `database/strain.db`）：

1. **首轮影子对比发现并修正元数据冗余键**：首次 `compare_shadow_with_local` 检出 `bacterial_samples`（484 行多出 `remoteSheet`）、`viral_samples`（64 行多出 `remoteSheet` 及 4 行 `hostStrainCode`/`hostStrainId`）与 `bacterial_sequences`（1 行多出 `seq_sha256`）微小差异；经完善 `_sync_sample_meta` 与 `_apply_sequence_row` 保真逻辑后重拉复测归零。
2. **二轮只读全量影子库复测结果**：
   - **`bacterial`**：拉取 **`1973`** 行、`0` 删除、`1` 次分段重连、耗时 **`19.20s`**；`compare_shadow_with_local` 全 10 张表 **`matched=True`**；影子库 `enqueue_local_snapshot` 扫描 `1973` 行、入队 **`0`**、跳过 `1973`（0 乒乓达成）。
   - **`viral`**：拉取 **`178`** 行、`0` 删除、`1` 次分段重连、耗时 **`11.52s`**；`compare_shadow_with_local` 全 13 张表 **`matched=True`**；影子库 `enqueue_local_snapshot` 扫描 `178` 行、入队 **`0`**、跳过 `178`（0 乒乓达成）。
   - **影子库 SQLite 总览**：`sync_outbox = 0`、`cloud_sync_cursors = 23`、`cloud_sync_entity_versions = 2151`。

---

## 4. 后端全栈质量门禁实测结果

| 门禁检查项 | 执行命令 / 范围 | 实测结果 |
| :--- | :--- | :--- |
| 后端 Lint | `ruff check src/backend/services/cloud_db src/backend/routes/settings.py tests/test_cloud_db_pull_engine.py tests/test_cloud_db_routes_phase2b.py tests/test_cloud_db_outbox_and_mapper.py` | `All checks passed!` |
| 后端圈复杂度 | `ruff check --select C901 --config "lint.mccabe.max-complexity=25" src/backend/services/cloud_db src/backend/routes/settings.py` | `All checks passed!` |
| 后端类型检查 | `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` | `0 errors, 0 warnings, 0 informations` |
| 后端定向单测与守卫 | `.\.venv\Scripts\python.exe -m pytest tests/test_cloud_db_config.py tests/test_cloud_db_migrator.py tests/test_cloud_db_backup_and_audit.py tests/test_cloud_db_routes_phase1.py tests/test_cloud_db_outbox_and_mapper.py tests/test_cloud_db_push_engine.py tests/test_cloud_db_routes_phase2a.py tests/test_cloud_db_pull_engine.py tests/test_cloud_db_routes_phase2b.py tests/test_repo_hygiene.py tests/test_static_safety_guards.py -q` | `96 passed in 21.41s` |
