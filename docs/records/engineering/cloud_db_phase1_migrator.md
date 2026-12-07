# TiDB Cloud 单集群双库 Phase 1 幂等迁移器、逻辑备份与一致性巡检研发记录

## 1. 交付范围与架构对齐

遵循 [`cloud_database_schema_and_indexes.md`](../../specs/cloud_database_schema_and_indexes.md)（v2.1 单集群双库规范），本次完成云端数据库基础设施与 Phase 1 运维初始化闭环（不涉及 Phase 2 双向增量同步引擎，且严禁在代码或文档中写入任何真实集群密码与 API Key）。

## 2. 核心模块与交付清单

1. **DDL 元数据单一事实源与幂等迁移器**：
   - [`src/backend/services/cloud_db/schema_registry.py`](../../../src/backend/services/cloud_db/schema_registry.py)：固化 `SCHEMA_VERSION = "20261207_v2_1"`、确定性 SHA-256 `SCHEMA_CHECKSUM`、`BACTERIAL_TABLES`（12 张）、`VIRAL_TABLES`（15 张）与 `SYNC_TABLE_REGISTRY`（含 `bacterial_genus_rules.genus_code`、`viral_genus_rules.genus_code`、`phage_assay_curves.assay_id` 三张非 `id` 主键表）；完整包含 `viral_samples.host_strain_code`、`remote_record_id`、两库 `sample_slot_occupancies`（`LPAD` `VIRTUAL` `active_slot_key`）、两库 `sample_analysis_links`（`active_link_key` `VIRTUAL` 唯一键）、`cloud_sync_runs`（`cursor_before`/`cursor_after` `VARCHAR(128)` + `AUTO_RANDOM`）与序列表 `sequence_text NULL + storage_uri`。
   - [`src/backend/services/cloud_db/migrator.py`](../../../src/backend/services/cloud_db/migrator.py)：实现 `inspect_schema` 与 `apply_migrations`（支持 `dry_run` 只读预览、TiDB 版本门禁、标准库 `ssl.create_default_context` + UTC 会话时区、幂等 `CREATE TABLE IF NOT EXISTS`、记录 `schema_migrations`，以及对 `active_sample_code` 和 `active_slot_key` 执行只读 `EXPLAIN` 验证 `Point_Get` 命中）。
2. **纯 Python 逻辑备份与同集群双库联合一致性巡检**：
   - [`src/backend/services/cloud_db/backup_and_audit.py`](../../../src/backend/services/cloud_db/backup_and_audit.py)：提供 `export_databases_snapshot`（不依赖 `mysqldump`，流式导出 `.sql.gz` + `.sha256` + `manifest.json`，排除生成列以避免回放失败）、`verify_backup_archive`、`prune_expired_backups`（默认 30 天保留清理）与 `run_consistency_audit`（覆盖 v2.1 第 6.2 节全部 5 类 8 项双库一致性巡检 SQL）。
   - [`scripts/cloud_db_backup_and_audit.py`](../../../scripts/cloud_db_backup_and_audit.py)：独立 CLI 运维工具（已加入 [`.gitignore`](../../../.gitignore) 放行清单），支持 `backup` / `audit` / `verify` 三模式。
3. **设置页 Phase 1 路由与运维交互**：
   - [`src/backend/routes/settings.py`](../../../src/backend/routes/settings.py)：新增 `GET /api/settings/cloud_databases/{profile_id}/schema`、`POST /api/settings/cloud_databases/{profile_id}/migrate` 与 `POST /api/settings/cloud_databases/{profile_id}/audit`。
   - [`src/web-next/src/bridge/domains/cloudDb.ts`](../../../src/web-next/src/bridge/domains/cloudDb.ts)、[`useCloudDbPanel.ts`](../../../src/web-next/src/components/settings/useCloudDbPanel.ts)、[`CloudDbPanel.vue`](../../../src/web-next/src/components/settings/CloudDbPanel.vue)、[`cloudDbPanel.css`](../../../src/web-next/src/components/settings/cloudDbPanel.css) 及双语 [`zh_CN/shell.json`](../../../src/resources/locales/zh_CN/shell.json) / [`en_US/shell.json`](../../../src/resources/locales/en_US/shell.json)：新增单库「检查表结构」、「Dry-Run 预览」、二次确认「初始化表结构」、`EXPLAIN` 索引命中展示以及顶部「双库一致性巡检」报表。

## 3. 影响面全栈验证结果

- **版本一致性基线**：`node scripts/sync_version.mjs --check` 通过（保持当前版本 `2.7.15` 不变）。
- **后端静态与守卫单测**：
  - `ruff check` 与 `C901 <= 25`（全部云库模块、路由、`dependency_manifest.py`、运维脚本及 4 份测试文件）通过；
  - `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`；
  - `.\.venv\Scripts\python.exe -m pytest tests/test_cloud_db_config.py tests/test_cloud_db_migrator.py tests/test_cloud_db_backup_and_audit.py tests/test_cloud_db_routes_phase1.py tests/test_repo_hygiene.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py -q`：`58 passed in 22.09s`；
  - `.\.venv\Scripts\python.exe src\utils\verify_and_install_deps.py --preflight-json`：`ok: true, missing_core: [], missing_feature: [], declared_count: 35`。
- **Electron 与前端门禁**：
  - `node --check electron-shell/main.js`、`npm --prefix src/web-next run lint:electron`、`npx eslint` 通过；
  - `npx vitest run src/components/settings/__tests__/CloudDbPanel.test.ts src/components/settings/__tests__/DatabasePanel.test.ts`：`2 passed (2)`，共计 `6 passed (6)`；
  - `npm run build`（`vue-tsc -b && vite build`）：耗时 `17.72s` 构建成功。
