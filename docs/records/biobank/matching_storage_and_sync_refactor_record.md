# 配型谱分层物化存储与在线文档矩阵主导同步重构留档

## 1. 背景与重构目标

对照 [配型谱数据存储与在线文档同步重构计划（方案 1）](../../plans/matching_storage_and_sync_refactor_plan.md)，针对原有 `phage_host_assays` 大宽表混杂多态数据、三处共识聚合口径不一致、在线表格默认优先推送 19 列历史全量明细（含大量纯阴性行）以及云同步主键随 `external_row_key` 漂移等问题，按 **阶段 A（清洗与共识收口） -> 阶段 B（矩阵主导与双向拉取） -> 阶段 C（分层物化与主键锚定）** 完成全栈落地。

---

## 2. 核心改造内容

### 2.1 阶段 A：重复清理、日期归一化与统一共识口径

- **统一配型共识引擎**：在 [matching_analytics.py](../../../src/backend/services/biobank/matching_analytics.py) 新增 `SCORE_TO_SPOT_GRADE`、`normalize_assay_date`、`extract_assay_flags`、`format_compact_grade`、`resolve_pair_consensus` 等纯函数；以最新批次已核验测定（按 `assay_date DESC, is_verified DESC, updated_at DESC, id DESC`）作为 `(phage, host)` 当前有效共识，统一矩阵渲染、在线矩阵导出、`matching_store._group_lysis_rows` / `get_lysis_link_summary` 及覆盖率/最小集合覆盖计算口径。
- **确定性入库查重与安全去重工具**：在 [matching_store.py](../../../src/backend/services/biobank/matching_store.py) 引入 `_normalize_json_text`、`_find_exact_duplicate_assay` 与 `deduplicate_exact_assays(dry_run=False)`，写库前剥离 `00:00:00` 午夜后缀为 `YYYY-MM-DD`，去重删除等价冗余记录时联动 `cloud_db.write_hooks.record_assay_delete_in_tx` 推送云端 Outbox 删除墓碑；同时为 `list_lysis_links` 与 `get_lysis_link_summary` 统一接入 `_ACTIVE_ASSAY_SQL` 过滤作废板数据。

### 2.2 阶段 B：在线工作簿矩阵主导（`compact_matrix`）、双向矩阵拉取与通道修复

- **矩阵主导默认同步架构**：
  - [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py) 默认以 `<属>-矩阵`（排在首位，支持 `CL`/`+++`/`++`/`+`/`±`/`-` 与可选表型微标记 `(H)`/`(T)`）为主表，辅以 10 列去重聚合的 `<属>-汇总`（过滤无扩展指标的纯阴性 `- / 0` 行）；
  - 保留 `export_mode="archive_full"`（[biobank_connectors.py](../../../src/backend/routes/biobank_connectors.py) `/matching/online-template/download` 与 `/connectors/{connector_id}/push-matching`，前端在 [MatchingOnlineSyncBar.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue) 提供全量历史明细 `.xlsx` 导出入口）。
- **在线矩阵双向拉取（Online Matrix -> Local DB）**：
  - [strain_sheet_normalizer.py](../../../src/backend/services/biobank/strain_sheet_normalizer.py) 新增 `is_matching_summary_sheet_title`、`is_matching_matrix_grid`、`detect_matching_workbook_mode`、`merge_matching_matrix_workbook_sheets`、`extract_matching_workbook_dataset`；
  - [local_file_sync.py](../../../src/backend/services/biobank/connectors/local_file_sync.py) 与 [tencent_docs_browser.py](../../../src/backend/services/biobank/connectors/tencent_docs_browser.py) 支持在目录与拉取阶段识别工作簿中的全部 `*-矩阵` 工作表；
  - [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 支持解析 `grade(H,T)` 并安全写回本地 `phage_host_assays`，严格跳过空白未测单元格、不误触发 `mark_missing_for_connector`，且保留原有 `plate_id`、`well_label`、`assay_date` 与备注信息。
- **同期通道缺陷修复**：修复 `_ensure_local_workbook_matching_columns` 同时兼容 `config.get("path")` 与 `config.get("file_path")`；`_collect_remote_snapshots` 与 `_sync_remote_groups_and_verify` 复用单次预读缓存 `prefetched`；隔离按 `panel_id` 推送与全局作用域的 `auto_sync_sheet_id` / `panel_fingerprints` / `last_pushed_panel_name` 状态且不误删其他属远端表；移除 `matching_store.list_assays` 默认 5000 条静默截断（`limit: Optional[int] = None`）。

### 2.3 阶段 C：本地分层物化、稀疏传输、曲线拆表与云端主键锚定

- **本地 Schema 与索引加固**：在 [schema.py](../../../src/backend/services/biobank/schema.py) 为 `phage_host_assays` 补充 `cloud_sync_id` 列及索引 `idx_pha_cloud_sync_id`、整理冲突后建立部分唯一索引 `ux_pha_plate_well_nonnull`（`UNIQUE(plate_id, well_label) WHERE plate_id IS NOT NULL AND well_label IS NOT NULL`），并新建 `phage_assay_curves`（`assay_id PK`）与 `phage_host_profiles`（`(phage_key, host_key) PK`）两张物理表。
- **物化画像与增量刷新**：在 [matching_store.py](../../../src/backend/services/biobank/matching_store.py) 新增 `_refresh_profiles_for_pairs_in_tx`、`rebuild_profiles`、`list_host_profiles`，并在 `upsert_assays_batch`、`save_od_curve`、`deduplicate_exact_assays`、`resolve_entities`、`auto_create_missing_records`、`save_lysis_links`、`delete_lysis_link`、`delete_panel`、`set_plate_status` 以及 [sync_pipeline.py](../../../src/backend/services/biobank/sync_pipeline.py) 的 `_apply_matching_assays` 同事务内增量维护物化共识。
- **稀疏 `cell_meta` 序列化与前端兼容**：[matching_analytics.py](../../../src/backend/services/biobank/matching_analytics.py) `_build_cell_meta` 对空白未测格返回 `None` 并在非空格附带 `has_conflict` 与 `latest_assay_date`；前端 [biobankMatching.ts](../../../src/web-next/src/bridge/domains/biobankMatching.ts) 与 [MatchingMatrixGrid.vue](../../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue) 同步收敛 `MatchingMatrixCellMeta | null` 空安全处理并展示复孔分歧提示。
- **OD600 生长曲线分表与透明联读**：`MatchingStore` 引入 `_assay_curve_select_sql()`（`LEFT JOIN phage_assay_curves`）与 `_upsert_assay_row_with_split_curve()`；新写或通过 `save_od_curve` 更新曲线时正文落入 `phage_assay_curves`、主表 `od_curve_json` 置 `NULL`，读取与去重接口透明兼容；云端同步 [row_mapper.py](../../../src/backend/services/cloud_db/row_mapper.py)、[write_hooks.py](../../../src/backend/services/cloud_db/write_hooks.py) 与 [local_applier.py](../../../src/backend/services/cloud_db/local_applier.py) 同步完成分表读写与云端拉取回放。
- **布局去重、孔位原位更新与不可变 `cloud_sync_id` 锚定**：`matching_plates` 创建时若与父面板布局签名一致则存储 `layout_json = NULL` 并在读取时回退面板布局；`replace_well_bindings` 按 `well_label` 原位 `UPDATE`/`INSERT` 保留 `well.id`，仅对实际增删改孔位发送 Outbox 事件；`row_mapper.resolve_assay_cloud_id` 与 `write_hooks._anchor_assay_cloud_sync_id_in_tx` 锚定 `cloud_sync_id`，避免后续修改 `external_row_key` 时发生 TiDB 主键漂移。

---

## 3. 新增测试与验证记录

- 新增离线单元测试文件（均标记 `pytest.mark.offline`）：
  - [test_biobank_matching_storage_and_consensus.py](../../../tests/test_biobank_matching_storage_and_consensus.py)
  - [test_biobank_matching_option1_sync.py](../../../tests/test_biobank_matching_option1_sync.py)
  - [test_biobank_matching_phase_c_storage.py](../../../tests/test_biobank_matching_phase_c_storage.py)
- 同步更新契约断言与前端单元测试：
  - [test_biobank_matching_online_sync.py](../../../tests/test_biobank_matching_online_sync.py)
  - [matchingModule.test.ts](../../../src/web-next/src/views/Strain/__tests__/matchingModule.test.ts)
  - [matchingMatrixGrid.test.ts](../../../src/web-next/src/views/Strain/__tests__/matchingMatrixGrid.test.ts)
- 全栈门禁结果：
  - Python `ruff check` 与 `C901 <= 25`：全部修改文件通过；
  - `pyright -p pyrightconfig.ci.json`：0 errors, 0 warnings；
  - 配型谱与 Cloud DB 离线测试集（26 文件）：`204 passed, 4 deselected`（4 条非 offline 标记的 Playwright 用例未在此轮包含）；
  - 前端 `eslint src`、`vue-tsc -b && vite build` 及配型/连接器 `vitest`（3 文件 30 tests）全部通过。

---

## 4. 存量数据维护与问题排查补丁

- **维护过程中发现并修复的问题**：
  1. [backup_and_audit.py](../../../src/backend/services/cloud_db/backup_and_audit.py) 中 `_stream_verify_gzip_utf8` 按 64 KiB 分块直接 `chunk.decode("utf-8")`，当多字节汉字跨越块边界时会误报 `UnicodeDecodeError`；已改用 `codecs.getincrementaldecoder("utf-8")("strict")` 并补充单元测试 `test_verify_backup_archive_handles_split_utf8_across_chunk_boundary`（[test_cloud_db_backup_and_audit.py](../../../tests/test_cloud_db_backup_and_audit.py)）。
  2. [matching_store.py](../../../src/backend/services/biobank/matching_store.py) 中 `deduplicate_exact_assays` 补充 `_anchor_missing_assay_cloud_sync_ids_in_tx`，确保即使日期原本已是合规 `YYYY-MM-DD` 的老行也能原地补齐 `cloud_sync_id`。
  3. [tencent_docs_sheet_db.py](../../../src/backend/services/biobank/tencent_docs_sheet_db.py) 与 [matching_sheet_sync.py](../../../src/backend/services/biobank/matching_sheet_sync.py) 修复腾讯文档宽表与长表推送四项同步隐患：
     - 腾讯文档对 `>32` 列及 `>256` 行采用视口分片懒加载（未加载单元格 JS 返回 `undefined` / `null`），新增 `_ensure_wide_columns_loaded`（按 32 列步长探测并跳转名称框唤醒）与 `_ensure_tall_rows_loaded`（按 256 行步长唤醒）；
     - 新增 `used_cols` 识别仅保留样式的残留空尾列并联动 `delete_cols` 物理移除，彻底清除 `HJBV-矩阵` 末尾重复 3 列；
     - 引入 `_cell_display_values_equal` 兼容腾讯文档自动日期格式化（`YYYY-MM-DD` 与 `YYYY/MM/DD`），消除汇总表日期列反复误判 diff；
     - 推送前补齐 `mark_pre_mutation_state()`，并在 `wait_until_saved` 无文本状态条时等待网络静默落盘，同时扩展 `_verify_pushed_groups` 共同核验 `<属>-汇总` 与已删旧表真实移除状态。
- **真实库维护实测结果**：
  - 安全备份：完成 `database/strain.db` SQLite 在线热备份（`integrity=ok`）及 TiDB `biobank_viral` 逻辑快照归档（`biobank_snapshot_20261216T065202Z.sql.gz`，`uncompressed_bytes=2151582`，校验 `ok=True`）；
  - 本地清理与物化：扫描 `3717` 条测定，安全去除 `110` 组等价冗余（含 `#2` 副本），归一化剩余 `3607` 条日期至纯 `YYYY-MM-DD` 并全部锚定 `cloud_sync_id`，重建物化画像 `3495` 条；
  - 云端推送与对账：通过 `push_outbox_to_cloud("viral", dry_run=False)` 单轮成功推送 `3717` 条变更（110 条删除墓碑 + 3607 条更新，耗时 `136.81s`，`failed_count=0`），直查 TiDB 为 `active=3607, deleted=110, dirty_dates=0`；全表哈希对账（`drift_count=0`）与双库一致性巡检（`passed=True, total_issues=0`）全部通过。
  - 腾讯文档线上修复与双向复核：清理 `HJBV-矩阵` 尾部 3 列后完成全库对账，4 个在线页签（`SMBS-矩阵` `24x20`、`HJBV-矩阵` `26x124`、`SMBS-汇总` `139x10`、`HJBV-汇总` `430x10`）二次推送实现零变更（`updated_cells=0, skipped_unchanged_cells=9394, cleared_ranges=0, verified=True`），双向矩阵拉取预检 `3495` 条唯一配对全部未变更（`new=0, field_changed=0`）。
