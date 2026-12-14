# 菌毒种库在线同步与 TiDB Outbox 一致性异常修复留档（v2.7.72 – v2.7.75）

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

---

## 3. 验证记录

- 定向离线测试：`pytest tests/test_cloud_db_*.py tests/test_biobank_online_sync_and_scheduler.py tests/test_biobank_matching_online_sync.py tests/test_biobank_matching_online_plate_sync.py tests/test_biobank_matching_plates.py tests/test_repo_hygiene.py -m offline -q` 全绿通过。
- 静态检查：`ruff check` 与 `pyright` 全部 0 错误 0 警告。
