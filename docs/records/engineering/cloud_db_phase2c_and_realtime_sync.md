# TiDB Cloud Phase 2C 双向自愈闭环、业务实时写钩子与 Phase 3A/3B 对账研发记录

## 1. 任务目标与多智能体并行架构

在 Phase 2A（单向影子推送）与 Phase 2B（只读游标拉取）基础上，针对此前识别的「业务写/删未入 Outbox」「缺少后台准实时调度」「缺哈希对账与冲突处置」「缺外置存储校验」「缺并发选号保护与腾讯文档锚定对账」五大缺口，采用 **共享底座前置 -> 4 个排他子智能体并行构建 -> 主控统一回收集成与全套门禁核查** 方式，补齐云端协同全部核心后端闭环。

严守边界：暂不改造前端设置页 UI、不修改 `version.json`、不写真实 TiDB 云库及本地生产 `database/strain.db`、不执行 `git commit`/`git push`。

---

## 2. 模块设计与交付清单

### 2.1 共享状态与策略底座（`outbox_store.py`）

- [outbox_store.py](../../../src/backend/services/cloud_db/outbox_store.py)：
  - 扩展 `cloud_sync_state` 策略/审计存取：`get_operator_name`/`set_operator_name`（操作员姓名）、`get_read_only_mode`/`set_read_only_mode`（一键只读保护开关）、`get_auto_sync_policy`/`set_auto_sync_policy`（防抖推送与退避拉取策略，默认关闭）；
  - 扩展冲突处置与基线查询：`get_conflict_by_id`、`mark_conflict_resolved`、`clear_entity_outbox_conflicts`、`save_last_reconcile_summary`、`get_reconcile_status`、`get_entity_remote_version`。

### 2.2 Worker 1：本地业务写/删 Outbox 同事务钩子与并发选号守卫

- [write_hooks.py](../../../src/backend/services/cloud_db/write_hooks.py)：
  - 提供线程安全监听器注册表（`register_local_write_listener`、`unregister_local_write_listener`、`emit_after_commit`）；
  - 提供样本（含挪盒旧孔软删与物理删转软删墓碑、`updated_by` 注入、`base_sync_version` 继承）、冰箱（含级联删样本）、配型明细及曲线、配型面板、生信关联、传代批次及跨库序列的防御性 Outbox 同事务写入钩子，任何钩子异常均记录日志而不阻断本地保存。
- [strain_db.py](../../../src/backend/strain_db.py)、[sequence_db.py](../../../src/backend/sequence_db.py)、[matching_store.py](../../../src/backend/services/biobank/matching_store.py)：在核心增删改方法事务提交前轻量挂载 `write_hooks`，提交后广播防抖通知；`sequence_db.py` 仅在同级 `strain.db` 已存在或显式传入 `strain_db_path` 时写入队列，保证独立单测零污染。
- [allocation_guard.py](../../../src/backend/services/cloud_db/allocation_guard.py)：实现只读云端已占流水号与空闲孔位探测 `probe_cloud_occupied_codes_and_slots`（断网优雅降级）、离线 `TMP-` 生成 `generate_offline_temp_code` 与同事务转正入队 `promote_temp_sample_codes`。

### 2.3 Worker 2：全量哈希对账、冲突处置与首次合库预检

- [reconciler.py](../../../src/backend/services/cloud_db/reconciler.py)：实现低频轻量全量扫描（`SELECT <pk>, sync_version, updated_at, deleted_at`）生成表级 SHA-256 摘要，对比本地 `cloud_sync_entity_versions` 识别漏数、版本滞后与未传播软删，在 `auto_heal=True` 时定点补拉并无回声落盘（T03）。
- [conflict_resolver.py](../../../src/backend/services/cloud_db/conflict_resolver.py)：
  - `resolve_conflict` 支持 `adopt_cloud`（云端拉回覆盖）、`force_local`（严格禁止对 `unique_key_conflict` 强覆，仅允许 `version_conflict` 更新 `base_sync_version` 后重排）、`dismiss`（归档忽略）；
  - `preflight_production_merge` 执行首次切换生产合库前重号与存量只读预检，给出推荐合并策略。

### 2.4 Worker 3：准实时防抖/退避调度器与外置存储客户端

- [sync_scheduler.py](../../../src/backend/services/cloud_db/sync_scheduler.py)：实现 `CloudDbSyncScheduler` 与进程级单例，结合 `threading.Event.wait`、写触发防抖合并（默认 3s）、空闲指数退避拉取（60s -> 120s -> 300s，省 RU 休眠友好）、只读保护拦截推送及暂停/恢复/即时触发控制。
- [external_storage.py](../../../src/backend/services/cloud_db/external_storage.py)：支持 `nas://`/`smb://`/`biobank://`（`is_relative_to` 防路径穿越）与延迟导入 `boto3`（同步声明于 `requirements-optional.txt` 与 [dependency_manifest.py](../../../src/utils/dependency_manifest.py)）的 `s3://`/`r2://`/`oss://`/`cos://`；采用分块流式 SHA-256 计算与 `.part` 强校验原子替换，校验失配自动删坏文件拒落盘（T09）。

### 2.5 Worker 4：腾讯文档稳定身份对账与配型矩阵实时聚合（Phase 3A/3B）

- [tencent_reconciler.py](../../../src/backend/services/cloud_db/tencent_reconciler.py)：
  - `normalize_sheet_row` 与 `reconcile_sheet_rows_with_db`：支持别名列调换，严禁依赖 `remote_excel_row`，依次按 `remote_record_id` 与规范 `sample_code` 锚定匹配，识别 `row_drifted`、`only_in_sheet`、`only_in_db` 与 `duplicate_anchors`（T08）；
  - `validate_writeback_plan`：受控回写前置门禁，对人工改行占用/失联/同位冲突拦截标记 `drift_blocked`；
  - `aggregate_phage_host_matrix`：基于 `phage_host_assays` 实时聚合并过滤软删除的双向裂解矩阵。

### 2.6 主控回收集成：API 薄路由与服务器生命周期

- [settings.py](../../../src/backend/routes/settings.py)：新增 12 条薄路由（策略读写、调度器状态与控制、哈希对账、冲突处置、首次合库预检、并发选号探测与临时号转正、腾讯对账/回写门禁/矩阵聚合；静态前缀置于通配 `{profile_id}` 之前）。
- [api_server.py](../../../src/backend/api_server.py)：在 `lifespan` 启动时注册 `write_hooks` 本地写监听器与 `broadcaster.broadcast_sync` 通知回调并启动 `CloudDbSyncScheduler`（默认策略 `auto_sync_enabled=False` 零外网空转），退出时注销监听器并安全停止。
- [__init__.py](../../../src/backend/services/cloud_db/__init__.py)：补充主要公开入口导出。

---

## 3. T01–T12 验收门禁与离线测试覆盖

| 规范门禁 | 覆盖测试文件与核心断言 |
| :--- | :--- |
| **T01 / T02 / T05 / T06 / T07 / T10** | [test_cloud_db_outbox_and_mapper.py](../../../tests/test_cloud_db_outbox_and_mapper.py)、[test_cloud_db_push_engine.py](../../../tests/test_cloud_db_push_engine.py)、[test_cloud_db_write_hooks_and_allocation.py](../../../tests/test_cloud_db_write_hooks_and_allocation.py) |
| **T03（延迟提交漏数找回）** | [test_cloud_db_reconciler_and_conflicts.py](../../../tests/test_cloud_db_reconciler_and_conflicts.py) |
| **T04（断连续传 / 0 乒乓）** | [test_cloud_db_pull_engine.py](../../../tests/test_cloud_db_pull_engine.py) |
| **T08（抗插行/删行/排序/改表头）** | [test_cloud_db_tencent_reconciler.py](../../../tests/test_cloud_db_tencent_reconciler.py) |
| **T09（外置存储 SHA-256 强校验）** | [test_cloud_db_scheduler_and_storage.py](../../../tests/test_cloud_db_scheduler_and_storage.py) |
| **T11 / T12（巡检与幂等迁库）** | [test_cloud_db_backup_and_audit.py](../../../tests/test_cloud_db_backup_and_audit.py)、[test_cloud_db_migrator.py](../../../tests/test_cloud_db_migrator.py) |
| **路由、调度与全栈守卫** | [test_cloud_db_routes_phase1.py](../../../tests/test_cloud_db_routes_phase1.py)、[test_cloud_db_routes_phase2a.py](../../../tests/test_cloud_db_routes_phase2a.py)、[test_cloud_db_routes_phase2b.py](../../../tests/test_cloud_db_routes_phase2b.py)、[test_cloud_db_routes_phase2c.py](../../../tests/test_cloud_db_routes_phase2c.py) |

---

## 4. 全套质量门禁实测结果

| 门禁检查项 | 执行命令 / 范围 | 实测结果 |
| :--- | :--- | :--- |
| 后端 Lint | `ruff check src/backend/services/cloud_db src/backend/routes/settings.py src/backend/strain_db.py src/backend/sequence_db.py src/backend/services/biobank/matching_store.py src/backend/api_server.py src/utils/dependency_manifest.py tests/test_cloud_db_*.py` | `All checks passed!` |
| 后端圈复杂度 | `ruff check --select C901 --config "lint.mccabe.max-complexity=25"` | `All checks passed!` |
| 后端类型检查 | `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` | `0 errors, 0 warnings, 0 informations` |
| 启动依赖清单预检 | `.\.venv\Scripts\python.exe src\utils\verify_and_install_deps.py --preflight-json` | `ok: true`, `missing_core: []`, `missing_feature: []` |
| 全套定向与回归单测 | `pytest`（14 份云库/路由单测 + 8 份 biobank/assets 原生回归单测 + 仓库卫生与安全守卫，共 24 个测试文件） | `216 passed in 41.60s` |
