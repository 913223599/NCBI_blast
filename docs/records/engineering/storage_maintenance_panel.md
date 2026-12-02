# 设置页存储空间管理维护功能研发记录

## 1. 背景与目标

工作站长期运行后，`results/`（拼接、系统发育、泛基因组、注释、绘图、基准测评、缓存等）、`scratch/`、`archive/` 与 `data/` 等目录会持续累积大量中间文件与历史产物。本次在设置页新增 **存储空间** 维护面板，参考微信、QQ、iOS、Android 存储空间清理交互模式，提供空间可视化、一键清理安全缓存、按分类下钻批量删除以及核心数据库保护能力。

## 2. 架构设计与模块清单

### 2.1 后端服务与薄路由

- **服务层**：[storage_maintenance.py](../../../src/backend/services/storage_maintenance.py)
  - 分 7 大视觉分组（参考生物库与模型、基因组拼接结果、系统发育与泛基因组、注释/比对/噬菌体、绘图/基准/归档、缓存与临时文件、核心数据与程序环境）与 26 个分类，做到工作站根目录全部文件 100% 互斥覆盖、0 字节遗漏或重复统计。
  - 将大型参考生物库与模型权重（`database/` 子目录、`.msh` 分片、`models/`）开放为可按需明细查看与卸载重装（保留 `strain.db`、`registry.json` 等核心业务库及元数据的绝对保护），同时自动联动 `bio_db_manager` 更新活跃锁防止下载过程中被误删。
  - 扫描采用 `os.scandir` 非递归显式栈与 `ThreadPoolExecutor` 留核并发，避免递归栈溢出及内存囤积，并跳过符号链接防止环形引用。
  - 删除执行 6 重安全防线：禁止空路径/绝对路径/`..` 跳转；校验解析后路径处于工作区根目录之内且非 symlink；阻断受保护顶层目录（`storage/`、`tools/`、`.venv/`、`.git/`、`src/` 等）与 `.db`/`.sqlite`/`.db-wal`/`.db-shm` 后缀及生物库元数据；校验严格落入可清理分类子项白名单（禁止直接删除根目录）；自动检测拼接/注释/泛基因组/噬菌体/系统发育树/BLAST 与生物库下载等活跃任务锁并跳过保护。
- **路由层**：[storage.py](../../../src/backend/routes/storage.py)（已在 [api_server.py](../../../src/backend/api_server.py) 挂载）
  - `GET /api/settings/storage/overview`
  - `GET /api/settings/storage/category/{category_id}/items`
  - `POST /api/settings/storage/delete`
  - `POST /api/settings/storage/clean_cache`
  - `POST /api/settings/storage/open_dir`

### 2.2 前端设置面板与桥接

- **桥接域**：[storage.ts](../../../src/web-next/src/bridge/domains/storage.ts)，已聚合至 [electron-bridge.ts](../../../src/web-next/src/bridge/electron-bridge.ts)。
- **状态与逻辑**：[useStoragePanel.ts](../../../src/web-next/src/components/settings/useStoragePanel.ts)
- **界面组件**：
  - [StoragePanel.vue](../../../src/web-next/src/components/settings/StoragePanel.vue)：顶部总览卡（「业务与结果」/「含参考生物库」双视图切换 + 多色分段占比条 + 可交互图例）、快捷缓存一键清理卡、可清理分类列表、受保护核心数据区（可直达「本地数据库」面板）。
  - [StorageCategoryDetail.vue](../../../src/web-next/src/components/settings/StorageCategoryDetail.vue)：二级下钻列表，支持时间/体积筛选芯片、排序、防 IME 误触发搜索、运行中任务锁保护标识、打开目录与吸底批量清理栏（经 `useConfirmDialog` 二次危险确认）。
  - [storagePanel.css](../../../src/web-next/src/components/settings/storagePanel.css)
  - 集成入口：[SettingsView.vue](../../../src/web-next/src/views/SettingsView.vue)
- **双语词典**：同步补齐 [zh_CN/shell.json](../../../src/resources/locales/zh_CN/shell.json) 与 [en_US/shell.json](../../../src/resources/locales/en_US/shell.json) 键名。

## 3. 清理与多模块 SQLite 数据库及内存缓存同步联动机制

- **同步器**：[storage_db_sync.py](../../../src/backend/services/storage_db_sync.py)
- 物理删除成功之后执行数据库联动（若磁盘因权限或占用删除失败，则**绝不**删除对应数据库记录，保证原子一致性）：
  - `results/assembly/<id>` -> `database/assembly.db` (`assembly_tasks.id`) + `persistent_queue` 等待队列移除
  - `results/annotations/<id>` -> `database/annotation.db` (`annotation_tasks.task_id`) + `annotation_queue` 等待队列移除
  - `results/pan_genomics/<id>` -> `database/pan_genomics.db` (`pan_genomics_tasks.task_id`) + `PanGenomicsManager` 缓存与等待队列移除
  - `results/phage_discovery/<id>` -> `database/phage_discovery.db` (`phage_scan_tasks.task_id`) + `PhageDiscoveryManager` 等待队列移除
  - `results/phage_structure/<id>` -> `database/phage_structure.db` (`phage_structure_tasks.task_id`) + `PhageStructureManager` 等待队列移除
  - `results/phylo/jobs/<id>` -> `results/phylo/phylo.db` (`phylo_jobs.job_id`)
  - `results/blast/<id>` -> `results/blast/blast_meta.db` (`results.task_id` 与 `tasks.task_id`) + `BlastManager.tasks` 缓存移除
  - 菌毒种库样本关联：`database/strain.db` (`sample_analysis_links`) 按 `(module, task_id)` 及 `result_path` 匹配清理
- 路由层在删除成功后额外向 `db_sync.synced_modules` 及 `strain` 广播 `data_updated`，确保前端其他工作台同步刷新。
- 活跃任务锁探测同步补齐对 `results/blast/blast_meta.db` 及 `BlastManager.tasks` 运行中任务的锁定检查。

## 4. 测试覆盖

- **后端离线单测**：[test_storage_maintenance.py](../../../tests/test_storage_maintenance.py)（9 项测试覆盖分类汇总、`results_misc` 动态归类、核心库与生物库保护、筛选排序、活跃任务锁含 BLAST 锁、路径穿越/白名单根目录拦截、一键清缓存、7 大模块 DB 与 `strain.db` 同步清理、物理删除失败不误删库以及路由集成）。
- **前端单元测试**：[StoragePanel.test.ts](../../../src/web-next/src/components/settings/__tests__/StoragePanel.test.ts)（4 项测试覆盖概览视图切换、一键缓存清理确认流、下钻明细锁定保护与批量删除及同步数据库记录提示、`navigate-panel` 跳转及 `<button type="button">` 守卫）。
