# 桌面端数据目录与存储诊断留档

## 背景

用户反馈「点提交读数后重启数据丢失」。代码侧验证：在数据库副本上调用 `submit_readings` 会写入 `plate_id/well_label`，重开连接仍能读到，说明持久化逻辑正常。

问题出在**路径**：开发运行 cwd 是仓库根，数据库落在 `database/strain.db`；而安装包把后端放在 `resources/`，便携版每次启动还会解压到临时目录。数据库用相对路径时就会写进安装目录或临时解压目录——便携版一退出即被清理，表现为「重启后读数丢失」。

## 实现

### 1. Electron 传入稳定数据目录（`electron-shell/main.js`）

- 打包运行：`BIOSTATION_DATA_DIR = <app.getPath('userData')>/data`，启动前创建目录；
- 开发运行：不设置该变量，继续使用仓库 `database/strain.db`，不影响现有开发数据；
- 环境变量已存在时优先使用用户显式指定的路径。

### 2. 后端路径解析（`src/backend/db_paths.py`）

- `resolve_default_db_path()`：优先 `BIOSTATION_DATA_DIR` / `NCBI_DATA_DIR`，否则回退仓库 `database/strain.db`；
- 首次切到用户数据目录时，若用户库不存在而安装目录存在旧库，自动复制 `strain.db`（含 `-wal`/`-shm`）过去，保证升级后能看到历史数据；
- `StrainDBManager` 与 `MatchingStore` 的默认路径都改走该函数，避免任何入口再依赖 cwd。

### 3. 系统设置「本地数据存储」诊断卡

- 新增 `GET /api/settings/storage-info`：返回当前进程实际使用的数据库绝对路径、文件大小、面板/实验板数量、测定总数、**带板溯源测定数**、最后更新时间；
- 「设置 → 系统参数」展示上述信息，并提供「刷新存储信息」按钮；
- 使用方式：提交整板读数后刷新该卡片，「带板溯源测定」应增加；重启后仍保留，说明落库成功。若始终为 0，说明应用写入的是另一个数据库/进程，可据此定位。

## 验证

- `tests/test_storage_info.py`（4 例）：默认路径为绝对路径、环境变量优先并迁移旧库、已有用户库不被覆盖、诊断接口与计数；
- 数据库副本实测：`submit_readings` 3 个点位 → `plate_id/well_label` 落库、板状态 `read`，重开连接仍可查；
- `node --check electron-shell/main.js` 通过；`ruff` / `pyright` 通过。

## 注意

- 便携版此前写进临时目录的数据无法在重启后找回；升级到本版本后新数据会落到 `%APPDATA%/<产品名>/data/database/strain.db`。
- 安装版旧库会在首次启动时自动迁移到用户数据目录；迁移前建议先备份安装目录下的 `database/`。
- 排查「改了代码但界面不变」：`设置 → 系统参数` 顶部会显示「当前页面加载」——`/src/main.ts` 表示跑的是 Vite 开发源（热更新），`assets/index-*.js` 表示跑的是静态构建（需重新构建/重启）；对照 `src/web-next/dist/index.html` 的入口即可判断窗口/浏览器是否加载了同一份代码。
- 仓库内提供 `scripts/check_runtime.py`：输出仓库提交、dist 入口、运行中的 Electron/Python/8765 端口、所有候选 `strain.db` 的读数计数，便于在出问题的机器上一次性收集信息。
