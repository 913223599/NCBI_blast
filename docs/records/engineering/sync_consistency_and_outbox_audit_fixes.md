# 菌毒种库在线同步与 TiDB Outbox 一致性异常修复留档（v2.7.72 – v2.7.84）

## 1. 现象与根因定位

在日常核查在线文档同步历史与云端数据库 Outbox 队列状态时，暴露出 4 项真实数据同步隐患：

1. **菌株/噬菌体入库表在线同步漏接 TiDB Outbox 写钩子**：
   - `BiobankSyncPipeline._apply_strain_records()`、`_apply_missing_remote_actions_with_conn()` 与 `_prune_empty_remote_shell_records_with_conn()` 写完本地 `records` 后未调用 `write_hooks.record_samples_upsert_in_tx()` / `record_samples_delete_in_tx()`，且 `commit_sync()` 提交后仅对非 `strain_records` 目标广播 `emit_after_commit()`。
   - 结果：通过在线文档同步新增/更新的 38 条噬菌体记录进入本地 SQLite，但 0 条进入 `sync_outbox`，云端 `viral_samples` 缺失同步。
2. **云端推送 `limit=5000` 单轮静默截断**：
   - `push_outbox_to_cloud()` 单次只折叠拉取前 5000 条 `pending` 事件；推送超过 5000 条时，推完首轮 5000 条即返回 `status="success"`，将剩余待推记录静默滞留在队列中。
3. **配型谱多日期测定记录互相覆盖导致反复无意义更新**：
   - `_normalize_assay_long_rows()` 构造 `external_row_key` 仅含 `scope::phage::host[::rep]`，未区分不同 `assay_date` 与同日复测行；且 `_classify_assay_diff_detailed()` 兜底索引无日期隔离与本轮已认领 ID 保护，导致同一 `(噬菌体, 宿主菌)` 在远端存在不同日期测定时反复覆盖同一本地行并重复生成 244 条 `pending` Outbox。
4. **旧面板遗留孤儿实验板/孔污染 Outbox 与云端**：
   - 早期未级联删板/孔的面板删除在本地留下 11 个已删面板的 149 块孤儿板与 4247 个孤儿孔；`row_mapper.extract_local_rows_for_target()` 未过滤缺失父面板的孤儿行，导致快照扫描将孤儿全量入队并部分误推上云端。

---

## 2. 分批修复内容

### 2.1 `v2.7.72` — 补齐入库表在线同步 Outbox 写钩子与删除墓碑广播
- `src/backend/services/biobank/sync_pipeline.py`：
  - 新增 `_fetch_full_records_by_ids()` 分片读取受影响记录全量字段；
  - `_apply_strain_records()` 在 `UPDATE`/`INSERT` 同事务内调用 `write_hooks.record_samples_upsert_in_tx()`（自动处理移盒/改孔旧孔位软删）；
  - `_apply_missing_remote_actions_with_conn()` 与 `_prune_empty_remote_shell_records_with_conn()` 在删行/标失联同事务内补齐 `record_samples_delete_in_tx()` / `record_samples_upsert_in_tx()`；
  - `_apply_matching_assays()` 删除远端缺失配型记录时补齐 `record_assay_delete_in_tx()`；
  - `commit_sync()` 事务提交后按实际触及的 `bacterial` / `viral` 目标统一调用 `write_hooks.emit_after_commit()`。
- 单测：`tests/test_cloud_db_write_hooks_and_allocation.py` 新增 `test_online_strain_sync_enqueues_outbox_and_emits_after_commit`。

### 2.2 `v2.7.73` — 修复云端推送 5000 条单轮静默截断，改为循环排空
- `src/backend/services/cloud_db/outbox_store.py`：新增 `count_pending_outbox()` 统计目标库剩余 `pending` 唯一实体数。
- `src/backend/services/cloud_db/push_engine.py`：
  - `push_outbox_to_cloud()` 新增 `round_limit=5000` 与 `max_rounds=20`，复用同一连接管理器循环分轮排空待推送队列，内置“未满单轮上限即止 / 零推进退出 / 同签名防死循环”保护；
  - 累加跨轮进度、`totals` 与 `table_breakdown`，结果与 `cloud_sync_runs` 摘要新增 `rounds_executed` 与 `remaining_pending_count`；
  - 若退出后 `remaining_pending_count > 0`，`status` 强制标为 `"partial"`，杜绝未排空却误报 `"success"`。
- 单测：`tests/test_cloud_db_push_engine.py` 新增多轮排空与达轮次上限上报 `partial` 测试。

### 2.3 `v2.7.74` — 配型谱在线同步按测定日期与同日复测独立建档
- `src/backend/services/biobank/sync_pipeline.py`：
  - 新增 `_normalize_assay_date_key()` 与幂等的 `_assign_dated_external_row_keys()`：单日期组合沿用原兼容键（既有单日期记录 0 冗余更新）；多日期或同日多条组合按 `(标准化日期, 行序)` 排序，首条沿用兼容键，后续不同日期附加 `::date=YYYY-MM-DD`，同日多条依次追加 `#2`/`#3`；
  - 拆分 `_build_assay_match_indexes()` 与 `_resolve_matched_assay_row()`，引入本轮 `claimed_local_ids` 防重复认领，多日期衍生键仅按同日期精确索引认领，杜绝跨日期覆盖。
- `src/backend/services/biobank/matching_sheet_sync.py`：`_assay_sort_key()` 纳入 `assay_date` 稳定排序；多明细表合并后复用 `_assign_dated_external_row_keys()` 保证跨表消歧对称。
- 单测：`tests/test_biobank_matching_online_sync.py` 新增多日期/同日复测独立建档与二次/四次同步零更新测试。

### 2.4 `v2.7.75` — 孤儿板/孔源头防呆与清理机制 + 本机残留清理及漏同步补录
- `src/backend/services/cloud_db/row_mapper.py`：提取 `matching_plates` / `matching_plate_wells` 时自动过滤所属 `panel_id` 不存在于 `matching_panels` 的孤儿行。
- `src/backend/services/biobank/matching_store.py`：新增 `purge_orphan_plates_and_wells()`，同事务解除悬空测定引用、物理清理孤儿板/孔、撤单未推 `pending`/`failed` Outbox，并仅为曾推送成功上云端的孤儿产出 `delete` 软删墓碑。
- 单测：`tests/test_cloud_db_outbox_and_mapper.py` 新增孤儿过滤与精准清理测试。
- 本机一次性数据治理执行结果：
  - 清理孤儿板 `149` 块、孤儿孔 `4247` 个（本地 `matching_plates` / `matching_plate_wells` 归零）；
  - 撤单未曾推送的废弃孔 `pending` `3195` 条；
  - 为已误推上云端的 `149` 块板 + `1052` 个孔写入云端软删墓碑；
  - 将当日漏入队列的 `38` 条噬菌体变更精准补入 `viral_samples`（`38` 条）与 `sample_slot_occupancies`（`114` 条）。

### 2.5 `v2.7.76` — 推送成功后回写本地 `cloud_sync_entity_versions` 消除自冲突 + 自动裁剪过期已推流水
- **根因**：此前仅 `pull_engine` 回写 `cloud_sync_entity_versions`，`push_engine` 推完未回写；导致单机连续修改并推送 2 次后云端 `sync_version=2`，第 3 次本地写钩子查不到版本基线仍填 `1`，从而在单机自撞 `76` 条 `version_conflict`；同时 `sync_outbox` 的 `pushed` 行只增不删，累计膨胀至 `13988` 条；且 `get_entity_remote_version()` 对非 `sqlite3.Row` 连接下标访问抛 `TypeError` 被静默回退为 `1`。
- `src/backend/services/cloud_db/outbox_store.py`：新增 `upsert_entity_versions_batch()` 与 `prune_pushed_outbox(retain_days=7, max_keep=2000)`，修复 `get_entity_remote_version()` 改用 `row[0]` 兼容所有 SQLite 连接。
- `src/backend/services/cloud_db/push_engine.py`：`_run_batch_sql_phase()` 收集推送成功/幂等后的最新 `remote_sync_version` 与 `is_deleted`，在 `_persist_batch_results()` 批量回写 `cloud_sync_entity_versions`；推送成功收尾自动调用 `prune_pushed_outbox()` 控制已推流水上限。

### 2.6 `v2.7.77` — 修复已入物理冰箱菌株同步 `box_id` 比对不对称导致反复误更新
- **根因**：`_apply_strain_records` 的 `UPDATE` SQL 对已入物理冰箱（`freezer_id` 非空）菌株保护本地物理 `box_id` 不被表格逻辑盒号覆盖，但 `is_strain_record_changed()` 与 `_classify_strain_diff_detailed()` 未同步该条件，导致 469 条已入冰箱细菌每次同步都误判变更并生成 `1884` 条无效 `bacterial` Outbox。
- `src/backend/services/biobank/sync_pipeline.py`：`_classify_strain_diff_detailed` 补查 `freezer_id`。
- `src/backend/services/biobank/strain_sheet_normalizer.py`：`is_strain_record_changed()` 在 `freezer_id` 非空时跳过 `box_id` 差异比对。实测修复后该 469 条假更新降为 `0`。

### 2.7 `v2.7.78` — 云数据库「队列与冲突」分库展示与已推流水口径澄清
- `src/web-next/src/components/settings/cloud_db/CloudDbConflictsTab.vue`、`cloudDbPanel.css`、`src/resources/locales/{zh_CN,en_US}/shell.json`：四个队列统计卡下方展示 `细菌 X · 病毒 Y` 分库明细，并将 `pushed` 文案明确为「近期已推流水（保留近 7 天，自动裁剪，非云端记录总数）」。

### 2.8 `v2.7.79` — 历史重复无日期配型键自动升级与云端双库干净重推验证
- `src/backend/services/biobank/sync_pipeline.py`：`_is_assay_row_changed()` 在新行含 `::date=`/`::row=` 且与旧行 `external_row_key` 不同时返回 `True`，确保历史遗留同键多日期记录自动升级为唯一键。
- 云端双业务库（`bacterial` 与 `viral`，未触碰 `auth`）执行幂等迁移、清空业务表、清理本地旧 Outbox/冲突/基线并全量重推后核验：
  - `bacterial`：全量推送 `2185` 行（`24.58s`），7 张有效业务表 `local == cloud == ver_base` 全部 100% 一致（含 `bacterial_samples=537`、`sample_slot_occupancies=1611`）。
  - `viral`：全量推送 `3990` 行（`24.89s`）+ 补齐 5 条老键升级，全部 7 张有效业务表 `local == cloud == ver_base` 100% 一致（含 `viral_samples=108`、`phage_host_assays=3717`、`matching_plates=0`、`matching_plate_wells=0`）。
  - 最终队列状态：`pending=0`、`conflict=0`、`failed=0`、`open_conflicts=0`，近期已推流水自动裁剪至每库 `2000` 条。

### 2.9 `v2.7.80` — 队列四态统计全面切换为去重实际业务实体口径（已推送绝不大于实际数据）
- `src/backend/services/cloud_db/outbox_store.py`：`get_sync_status()` 改为按 `(db_target, table_name, entity_id)` 去重统计实际业务实体：
  - `pending` / `conflict` / `failed` 按去重待同步实体计数，同一记录多次修改不再重复累加；
  - `pushed` 以 `cloud_sync_entity_versions (is_deleted = 0)` 为基准（并兼容未落版本基线的非删除 `pushed` 实体），排除已软删记录，不受 `prune_pushed_outbox` 裁剪流水影响，且永远不大于实际在库数据条目数（本机实测：细菌 `2185`、病毒 `3995`、合计 `6180`）。
- `src/resources/locales/{zh_CN,en_US}/shell.json`：更新统计口径说明为「已推送条目 (pushed)」。

### 2.10 `v2.7.81` — 云端数据库「连接与表结构」页面紧凑重构与信息密度升级
- `src/web-next/src/components/settings/CloudDbPanel.vue`、`CloudDbConnectionsTab.vue`、`cloudDbPanel.css`：
  - 合并冗长顶栏并移除过时的 Phase 1 提示横幅，将标题、驱动状态徽章与密钥隔离路径收敛为单行紧凑顶栏；
  - 连接配置表单改用 12 栅格紧凑 3 行排布（引擎/TLS/库名、主机/端口/用户名、密码内联），缩小控件高度与留白，并支持单卡一键收起/展开；
  - 逐表对比列表升级为响应式多列紧凑网格。

### 2.11 `v2.7.82` — 拉取对比升级为 L1/L2/L3 分层哈希对比与分块按需拉取
- 新增 `src/backend/services/cloud_db/hash_diff_engine.py`：
  - **L1 表级聚合哈希**：单条 `UNION ALL` SQL 在 TiDB 侧计算全部同步表的 `(active_cnt, deleted_cnt, active_ver_sum, active_xor_crc, deleted_xor_crc)`（`BIT_XOR(CRC32(CONCAT(pk, '|', sync_version)))` 实测与 Python `zlib.crc32` 逐位 100% 一致），一致表 0 行拉取直接跳过；
  - **L2 分块哈希定位**：仅对不一致大表按 `MOD(CRC32(pk), N)`（~200 行/桶，上限 64 桶）单 SQL 分块聚合定位差异分块；
  - **L3 按需分块拉取**：仅拉取差异分块轻量元数据并按差异主键 `IN (...)` 拉回真正不一致的完整行。
- 接入 `reconciler.py`（哈希对账自愈同步接入 L1/L2 剪枝）、`routes/settings.py`（`compare_mode="hash_chunked"`）及 `CloudDbSyncTab.vue`（按钮升级为「哈希对比拉取」，展示跳过一致行、差异分块、耗时与差异置顶紧凑表）。
- 实机验证：双库一致时 `bacterial`（2185 行）拉取 `0` 行耗时 `4.44s`，`viral`（3995 行）拉取 `0` 行耗时 `3.18s`，大幅节省 TiDB Serverless RU 与下行流量。

### 2.12 `v2.7.83` — 升级三级索引驱动对比引擎（L0 单 RTT 水位快筛 + L1 增量窗口 + L2/L3 主键 Range Scan）
- 背景：消除 `v2.7.82` 的两项瓶颈——每次对比无论是否变化仍做全表 `BIT_XOR` 扫描，以及 `MOD(CRC32(pk), N)` 无法命中主键索引且受 64 桶硬上限约束。
- `src/backend/services/cloud_db/outbox_store.py`：新增 `load_hash_watermarks()` / `save_hash_watermarks()`，在 `cloud_sync_state` 持久化各表已核验水位 `(max_updated_at, total_cnt)` 与五元组指纹。
- `src/backend/services/cloud_db/hash_diff_engine.py`：重构为全索引驱动三级引擎：
  - **L0 索引水位快筛（单 RTT）**：单条 `UNION ALL` 查询每表 `(SELECT updated_at FROM tbl ORDER BY updated_at DESC LIMIT 1)`（TiDB `EXPLAIN` 实测走 `idx_sync_cursor` `Limit(1)` `estRows=1.00`）、`(SELECT COUNT(*) FROM tbl)` 与 `UTC_TIMESTAMP(6)`；仅在表结构变更或无历史水位时回退 `SHOW TABLES`，仅存在差异行需要回拉完整列时按需查询差异表 `information_schema.COLUMNS`。命中 4 重核验（本地生产主键集一致、总行数一致、最大 `updated_at` 一致、基线五元组指纹一致）时直接跳过，0 次全表扫描。
  - **L1 时间索引增量窗口**：水位推进且云端总行数非减时，走 `WHERE updated_at >= since ORDER BY updated_at ASC LIMIT 1001` 仅拉取近期变更行元数据，并以 `saved_total + new_pks == cloud_total_cnt` 闭环校验，不满足时自动退回 L2 兜底。
  - **L2/L3 有序主键区间 Range Scan**：按排序本地主键分位递归切分连续区间 `[low_pk, high_pk)`（最多 3 层 × 32 扇出 × 400 行叶区间，无 64 桶硬上限、覆盖千万级数据），子层聚合与 L3-a 元数据读取均严格命中主键 `TableRangeScan`，L3-b 按精确差异主键 `IN (...)` 拉取完整行。
- `src/backend/services/cloud_db/reconciler.py`：`run_hash_reconciliation()` 统一接入 `evaluate_tables_with_three_tier_diff()`，自愈完成后自动回写最新核验水位，并兼容老测试桩自动回退。
- `tests/test_cloud_db_hash_diff_engine.py`：新增 5 项索引感知测试，覆盖 L0 单 SQL 零扫描、L1 仅扫 2 行增量窗口、L2/L3 千行大表局部区间 Range Scan（`<=400` 行）、本地未推记录打破 L0 及 `reconciler` 自愈后二次零扫描。
- TiDB Cloud 实机基准对比（双库一致状态，拉取 0 行）：
  - `bacterial`（10 表、2185 行）：`v2.7.82` 全表哈希 `4.44s` → `v2.7.83` 热连接 L0 单 RTT **`0.45s`**（冷建连首轮 `2.92s`）；
  - `viral`（15 表、3995 行）：`v2.7.82` 全表哈希 `3.18s` → `v2.7.83` 热连接 L0 单 RTT **`0.49s`**（冷建连首轮 `2.35s`）。

### 2.13 `v2.7.84` — 移除已替代的旧影子拉取对比与全表扫描路径，清洁云库前后端模块
- 后端清理：
  - `src/backend/services/cloud_db/local_applier.py`：移除已被替代的全量影子库逐行对比函数 `compare_shadow_with_local()`、`_semantic_normalize_row()`、`_safe_extract_rows()` 与 `_COMPARE_IGNORE_FIELDS`；
  - `src/backend/services/cloud_db/reconciler.py`：移除旧全表元数据分页扫描函数 `_scan_cloud_table_metadata()`、`_compute_table_digest()`、`_compare_cloud_and_local_table()` 及对 `pull_engine._probe_cloud_table_summaries()` 的依赖，统一只走 `hash_diff_engine.evaluate_tables_with_three_tier_diff()`；
  - `src/backend/services/cloud_db/hash_diff_engine.py`：移除 `eval_res is None` 时回退到旧全量影子拉取的危险兜底分支，避免异常时意外触发全表拉取消耗 RU；`compare_mode` 统一升级为 `"three_tier_indexed"`；
  - `src/backend/services/cloud_db/sync_scheduler.py`：`_default_pull_fn()` 在 `target_mode="shadow"` 下直接调用 `hash_diff_engine.compare_cloud_with_local_by_hash()`，仅 `target_mode="production"` 走生产库游标增量落盘；
  - `src/backend/routes/settings.py`：`CloudDbPullRequest` 移除废弃参数 `compare_with_local` / `compare_mode`，`/pull` 路由中 `target_mode="shadow"` 唯一派发至三级索引对比引擎。
- 前端与双语清理：
  - `src/web-next/src/bridge/domains/cloudDb.ts`、`useCloudDbSync.ts`、`CloudDbSyncTab.vue`：移除旧 `compare_mode` / `compare_with_local` 过渡参数及 `only_in_shadow` / `only_in_prod` / `mismatched_ids` 死字段；更新摘要与逐表对比面板展示，新增每表命中层级标签（`L0 水位` / `L1 增量` / `L2 哈希` / `L3 区间`）；
  - `src/resources/locales/{zh_CN,en_US}/shell.json`：移除旧“影子库对比 / 分层哈希分块”过时文案，保持中英双语键完全对称。
- 测试同步：更新 `test_cloud_db_routes_phase2b.py`、`test_cloud_db_pull_engine.py`、`test_cloud_db_reconciler_and_conflicts.py` 与 `CloudDbPanel.test.ts` 全部覆盖清理后的唯一新路径。

---

## 3. 验证记录

- 后端定向离线测试：`pytest tests/test_cloud_db_*.py tests/test_biobank_online_sync_and_scheduler.py tests/test_biobank_matching_online_sync.py tests/test_biobank_matching_online_plate_sync.py tests/test_biobank_matching_plates.py tests/test_repo_hygiene.py -m offline -q` 全绿通过。
- 前端定向验证：`vitest run CloudDbPanel.test.ts`（16 passed）、`vue-tsc --noEmit` 与 `npm run build` 0 错误通过。
- 静态检查：`ruff check` 与 `pyright` 全部 0 错误 0 警告。
