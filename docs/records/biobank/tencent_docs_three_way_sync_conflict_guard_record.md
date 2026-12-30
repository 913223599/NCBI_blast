# 腾讯文档双向同步三方冲突守卫与防异常覆盖留档（v2.7.187）

## 1. 背景与问题根因

多人协作编辑同一份腾讯文档（菌株入库表、噬菌体入库表、配型谱）时，原有双向同步链路存在四类异常覆盖风险：

1. **台账推送无版本校验**：`push_strain_records_to_remote` 与 `update_strain_fields_batch_remote` 仅比较“本地当前值 != 远端当前值”即覆盖写入，当同事在在线表格修改了某列后，本地推送可能将他人修改回滚为旧值。
2. **台账拉取默认远端覆盖本地**：`check_connector_now`、定时自动同步与「向导同步」默认策略均为 `overwrite_remote`，本地尚未推送的编辑会在拉取时直接被覆盖。
3. **配型推送冲突缺乏字段级差异明细**：远端内容指纹变化时只返回整表/分表行数差异，缺少具体配对读数差异样本，且推送成功后未刷新 `phage_host_assays.synced_at`，导致后续拉取无法区分本地未推送修改。
4. **远端删行误清未推送记录**：若本地已编辑记录在远端被误删或移动，缺少基于三方基线的未推送变更保护。

## 2. 架构设计与核心改动

遵循不修改既有 SQLite 表结构的约束，在 `records.metadata["remoteSync"]["baselineFields"]` 中持久化每个字段上次同步基线，并兼容无基线的历史记录（支持从最近一次成功同步快照兜底恢复基线）。

### 2.1 后端实现
- **三方比对核心** (`src/backend/services/biobank/sync_conflict_guard.py`)：
  - `extract_strain_baseline_fields` / `read_baseline_fields_from_meta`：统一按腾讯文档表头语义提取和读取基线快照。
  - `evaluate_three_way_strain_push`：逐列执行三方比对：仅本地变更 -> 安全推送；仅远端变更 -> 自动跳过保留（`remote_newer`）；双向修改或无基线且远端已有不同值 -> 标记冲突（`both_modified` / `no_baseline_mismatch`）。
  - `merge_three_way_strain_pull`：拉取时实现 `safe_merge`（智能合并），仅吸收远端新改动、保留本地未推送字段，遇同列双向冲突保留本地值并返回冲突明细。
  - `has_unsynced_local_strain_changes` / `is_local_assay_dirty` / `build_matching_conflict_samples`：支持未推送记录保护与配型代表性差异样本提取。
- **常规本地编辑保护** (`src/backend/strain_db.py`、`src/backend/services/biobank/strain_sheet_normalizer.py`)：
  - `save_records_batch` 保存本地修改时自动保留 `metadata.remoteSync` 与 `baselineFields`，避免基线丢失。
  - `merge_strain_metadata` 支持写入或保留 `baselineFields`。
- **台账推送拦截与精细处置** (`src/backend/services/biobank/remote_sheet_writer.py`、`src/backend/services/biobank/preservation_service.py`、`src/backend/routes/biobank_connectors.py`)：
  - `update_strain_fields_batch_remote` 新增 `force_overwrite` / `skip_conflicts` 参数；默认遇到冲突执行零写入拦截，返回 `error_code: "remote_conflict"`、`conflicts`、`remote_newer_skipped` 与 `safe_push_count`。
  - 写入并回读核验通过后，按本次实际写入的字段局部刷新本地 `baselineFields`。
- **拉取智能合并与冲突态保持** (`src/backend/services/biobank/sync_pipeline.py`、`src/backend/services/biobank/sync_scheduler.py`)：
  - `commit_sync` 与 `check_connector_now` 新增并默认采用 `safe_merge` 策略。
  - 台账拉取按列三方合并；配型拉取保护本地脏读数（`synced_at IS NULL` 或 `updated_at > synced_at`）。
  - 远端删行检查时对存在本地未推送修改的台账记录归入 `protected` 不误删。
  - 发生冲突时不推进连接器 `last_fingerprint`，并将 `last_change_status` 标为 `conflict`，透出 `conflict_details` 与 `preserved_local_count`。
- **配型推送差异明细与基线刷新** (`src/backend/services/biobank/matching_sheet_sync.py`)：
  - `_check_remote_conflict_multi` 冲突时返回 `value_diff_count`、`remote_only_count`、`local_only_count` 与前 20 条 `conflict_samples`。
  - 推送核验通过后更新对应范围 `phage_host_assays.synced_at`。

### 2.2 前端实现
- **桥接契约** (`src/web-next/src/bridge/domains/biobankConnectors.ts`)：补齐 `StrainPushConflictItem`、`MatchingConflictSample`、`SyncConflictDetailItem` 与 `safe_merge` / `force_overwrite` / `skip_conflicts` 类型定义。
- **冲突对比弹窗** (`src/web-next/src/views/Strain/modules/connectors/components/SyncConflictDialog.vue`)：复用 BioUI `BioDialog`、`BioAlertBanner`、`BioStatusBadge` 与 `tokens.css` 语义令牌，表格容器配置 `tabindex="0" role="region"` 与 `th[scope="col"]`。支持：
  - 台账推送冲突：展示「上次同步值 / 本地当前值 / 远端在线值」三方对比及自动保留的远端他人修改列表，提供「取消先拉取」「仅推送无冲突项」「仍以本地覆盖冲突项」。
  - 拉取冲突：展示被保护的本地未推送冲突明细，提供「保持本地现状」与「打开向导同步处理」。
- **工作台与向导联动** (`useConnectorsWorkspace.ts`、`ConnectorsModule.vue`、`SyncPreviewDrawer.vue`、`MatchingOnlineSyncBar.vue`)：
  - 连接器状态徽章支持 `conflict`（存在同步冲突）。
  - 向导同步默认策略调整为 `safe_merge`（智能合并）。
  - 配型推送冲突确认弹窗附带具体差异配对明细，拉取结果提示受保护的本地未推送读数。

## 3. 验证记录

1. **后端静态检查与定向测试**：
   - `ruff check`（涉及 9 个后端源码文件与新增单测）：`All checks passed!`
   - `pyright -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
   - `pytest`（`test_biobank_sync_conflict_guard.py` 等 8 个测试文件）：`92 passed in 47.17s`
2. **前端定向单测、Lint 与构建**：
   - `vitest run`（`connectorsModule.test.ts`、`matchingModule.test.ts`、`preservationWorkbench.test.ts`、`bioUiLibrary.test.ts`、`phase3UiAndA11y.test.ts`）：`5 passed (74 tests)`
   - `npm run lint`：通过（0 errors）
   - `npm run build`：通过（21.63s）
