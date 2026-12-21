# 统一本地数据库导出备份与恢复功能实现记录

## 1. 目标与范围
在「设置 → 备份与恢复」提供面向普通用户的可视化工具，支持对工作站内任意单个或多个数据库进行一致性导出、校验预览与安全恢复，覆盖三类共 12 个 SQLite 数据库与全部生信参考库（`registry.json` 注册项及内置标准目录）：

- **核心业务库**：`strain.db`（可选伴随备份 `storage/biobank/{attachments,snapshots}`）、`sequences.db`、`translations.db`
- **分析任务库**：`annotation.db`、`assembly.db`、`pan_genomics.db`、`phage_discovery.db`、`phage_structure.db`、`analysis.db`、`blast_meta.db`、`annotations_v2.db`、`phylo.db`
- **生信参考库**：`database/registry.json` 中的全部注册参考库，以及 `taxonomy`、`kraken_genus_db`、`phage_structure_ref`、`rrndb`

## 2. 架构与关键文件
- **后端服务层** (`src/backend/services/db_backup/`)
  - `catalog.py`：枚举三组数据库、缓存目录体积统计、探测运行中任务锁与参考库更新锁。
  - `manifest.py`：定义 `ncbi-bio-station-db-backup` v1 清单格式、安全相对路径校验、全文件 SHA-256 / 大文件头中尾快速指纹、`inspect_backup_source()` 预览检验（目录包与 `.biobak.zip`）。
  - `sqlite_ops.py`：通过 SQLite Online Backup API 一致性导出（安全兼容 WAL）、跨机绝对路径重写（`annotation.db`、`phage_structure.db`）、连接热释放与重载、清理残留 `-wal`/`-shm`、恢复前自动留底与失败回滚。
  - `reference_ops.py`：多线程流式导出与暂存恢复、排除 `__pycache__`/`*.tmp`、校验文件清单与抽样指纹、原子目录切换与失败回滚、`registry.json` 合并及热加载。
  - `manager.py`：`DbBackupManager` 单作业互斥锁、进度推送（`db_backup_event`）、取消清理、历史备份与 `pre_restore_*` 留底列表管理、上传压缩包流式落盘（上限 2 GiB）。
- **底层连接支撑**
  - `src/utils/translation/translation_data_manager.py`：新增 `reopen_after_external_replace()` 与 `get_loaded_translation_data_manager()`。
  - `src/backend/utils/bio_db_manager.py`：新增 `reload_registry()`。
- **薄路由与退出钩子**
  - `src/backend/routes/db_backup.py`（`/api/db-backup/*`）：所有涉及宿主机本地路径读写的接口均通过 `ensure_loopback_request()` 拦截局域网远端访问；ZIP 解压复用 `src/utils/archive_guard.py` 的 `safe_extract_zip()`。
  - `src/backend/api_server.py`：挂载路由并在退出流程中中止进行中的备份/恢复任务。
- **前端桥接与界面**
  - `src/web-next/src/bridge/domains/dbBackup.ts` 与 `electron-bridge.ts`。
  - `src/web-next/src/components/settings/DbBackupPanel.vue` 及 `db_backup/{useDbBackupPanel.ts,DbBackupExportTab.vue,DbBackupRestoreTab.vue,dbBackupPanel.css}`。
  - `src/web-next/src/views/SettingsView.vue`、`DatabasePanel.vue`（快捷跳转）及 `zh_CN`/`en_US` 的 `shell.json` 对称词条。

## 3. 安全与可靠性约束
1. **双导出模式**：默认「文件夹包」（适合移动硬盘与大型参考库），轻量数据（≤ 2 GiB）可选 `.biobak.zip` 单文件压缩包；超过 2 GiB 自动切回文件夹包。
2. **凭据隔离**：不导出 `.biobank_secrets.json`、`.cloud_db_secrets.json`、`.mail_auth` 与 `browser_profiles/`。
3. **自动留底与回滚**：SQLite 恢复前在默认备份目录生成标准格式的 `pre_restore_<时间戳>` 快照（可在界面再次一键回滚）；替换失败自动回滚目标文件与伴随目录；参考库恢复先写入同分区暂存目录校验后再原子切换。

## 4. 验证记录
- `ruff check src/backend/services/db_backup src/backend/routes/db_backup.py src/backend/api_server.py src/backend/utils/bio_db_manager.py src/utils/translation/translation_data_manager.py tests/test_db_backup_and_restore.py`：0 errors（全部通过）。
- `pyright -p pyrightconfig.ci.json`：0 errors, 0 warnings, 0 informations。
- `pytest tests/test_db_backup_and_restore.py tests/test_static_safety_guards.py tests/test_core_layer_and_task_db.py tests/test_repo_hygiene.py -m offline -q`：44 passed in 16.81s。
- 前端定向验证（`src/web-next`）：
  - `npx vitest run src/components/settings/__tests__/DbBackupPanel.test.ts src/components/settings/__tests__/DatabasePanel.test.ts`：2 passed (7 tests)。
  - `npm run lint`：0 errors。
  - `npm run build`（`vue-tsc -b && vite build`）：构建成功。
- 仓库基线核查：`git ls-files config.json mail_config.json .idea` 无输出；`node scripts/sync_version.mjs --check` 通过。

## 5. v2.7.120 提交后巡检修复（5 项）
1. `src/backend/routes/db_backup.py`：`/api/db-backup/open-dir` 对空/纯空白 `target_path` 直接返回 HTTP `400`。
2. `src/backend/services/db_backup/catalog.py`：参考库目录仅在 `is_dir()` 且 `file_count > 0` 时标记 `exists=True`，避免空目录（如 `ictv_vmr`、`inphared`、`rdp`）误报就绪。
3. `src/backend/services/db_backup/manager.py`：`pre_restore_*` 目录同秒碰撞时追加短随机后缀；多库恢复中途失败或取消时回写 `pre_restore_path` 与已恢复模块的 `broadcast_modules` 并提示已完成库数量。
4. `src/web-next/src/components/settings/db_backup/useDbBackupPanel.ts`：新增 `applyStartedJob()` 防止 WS 终态先于 HTTP 响应返回时被滞后的 `running` 快照覆盖。
5. `src/backend/services/db_backup/manifest.py` 与 `manager.py`：补充 ZIP 参考库 `markers` 必检标记文件校验，并限制读取 `manifest.json` 上限为 `MAX_MANIFEST_JSON_BYTES`（8 MiB）。
- 回归验证：`tests/test_db_backup_and_restore.py` 13/13 passed；`DbBackupPanel.test.ts` + `DatabasePanel.test.ts` 8/8 passed；`npm run lint` 与 `npm run build` 通过；`ruff check` 0 errors；`pyrightconfig.ci.json` 0 errors。
