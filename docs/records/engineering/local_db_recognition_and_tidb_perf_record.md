# 本地数据库识别异常修复与 TiDB 云数据库读写提速留档（v2.7.68 – v2.7.71）

## 1. 问题诊断摘要

### 1.1 本地数据库识别异常（CheckV DB / ICTV VMR 及受影响目录）
1. **CheckV DB（以及 Pharokka / Phold / PhageScope 顺带受影响）**：
   - 磁盘内存在 WSL 遗留的 Linux 符号链接（如 `database/checkv_db/checkv-db-v1.5/checkv-db-v1.5`），Windows Python 访问该链接抛出 `OSError: [WinError 1920]`。
   - `BioDatabase._get_dir_info()` 原先将 `try ... except` 写在 `rglob("*")` 循环外层，导致遇到首个不可访问链接即中断整库统计，CheckV DB 直接显示 `0 MB` / `未知`（实际 6518.06 MB），Phold、PhageScope、Pharokka 也被中途截断。
2. **ICTV VMR (国际病毒分类标准表)**：
   - 此前配置为 `local_script_only` 无有效下载直链，且 `_find_vmr_file()` 仅扫根目录且未过滤 `~$*` 临时文件；同时 `_download_remote_payload()` 遇无后缀重定向路径（`/vmr/current`）会丢失 `.xlsx` 扩展名。

### 1.2 TiDB Cloud 拉取与推送缓慢根因（基于本机只读基准实测）
- **实测网络基线**：公网单次 TCP+TLS+鉴权+`USE` 建连耗时 **3.15–3.33 秒**，单条 SQL 网络 RTT 为 **211–233 ms**。
- **五大叠加瓶颈**：
  1. 每次操作都从头建连、重读解析 `certifi` CA 证书并额外发 1 次 `USE db`；且 `max_batches_per_conn=15` 过小，连 15 张表空拉也会触发强制断链重连。
  2. 推送引擎对已存在行 `UPDATE` 与软删 `DELETE` 走纯逐行循环 `cursor.execute()`，100 行更新消耗 100 次串行 RTT（约 23 秒/批）；预检用 `pk IN (...) OR sec IN (...)` 易致跨索引退化；云端缺新增同步表（如 `matching_plates` / `matching_plate_wells`）直接报 `1146` 中断。
  3. 拉取引擎每次串行查完全部 10–15 张表（含空表与未变动表），页大小受限过严（`200` / 大表 `20` / `freezers=1`），且拉取结束后哪怕 0 变动仍全库重算所有行 SHA-256。
  4. 迁移器 `apply_migrations()` 重复执行两轮 `information_schema` 查询。

---

## 2. 分批改造内容

### 2.1 `v2.7.68` — 修复本地数据库识别与 ICTV VMR 官方直链部署
- `src/backend/utils/bio_db/providers.py`、`src/core/bio_db_markers.py`：
  - `BioDatabase._get_dir_info()` 改用 `os.walk(..., followlinks=False)` 并对单文件独立捕获 `OSError` / 跳过符号链接，确保 CheckV DB（6518.06 MB）、Phold（13289.70 MB）、PhageScope（973.43 MB）、Pharokka（1808.56 MB）准确统计体积与更新时间；
  - `CheckVDatabase.get_status()` 按实际定位目录统计并解析子目录版本号；
  - `IctvVmrDatabase` 接入官方永久直链 `https://ictv.global/vmr/current`（兼容旧 `local_script_only` 配置自动回退），`_download_remote_payload()` 对无后缀 URL 路径使用 `default_filename` 保留 `.xlsx`，`_find_vmr_file()` 兼容一级子目录与 `.xlsx/.xls/.tsv/.csv` 并过滤 `._*`/`~$*`。

### 2.2 `v2.7.69` — 引入三槽位共享连接池与 TLS 上下文缓存
- 新增 `src/backend/services/cloud_db/conn_pool.py`：进程内缓存 `ssl.SSLContext`；按 `(profile_id, host, port, username, pwd_tag, database, ssl_mode, ca_path, autocommit)` 严格分槽隔离复用空闲连接（TTL 90s）；建连握手直传 `database=` 消除额外 `USE` RTT。
- `push_engine.py`、`pull_engine.py`、`reconciler.py`、`migrator.py`：接入共享连接池与 TLS 缓存，`max_batches_per_conn` 从 `15` 放宽至 `200`（保留 180s 轮换与断线重连）；`migrator.py` 复用首轮 `information_schema` 列映射消除重复查询。

### 2.3 `v2.7.70` — 推送引擎批量 `UPDATE` / 批量软删、`UNION` 预检与缺表自愈
- `src/backend/services/cloud_db/push_engine.py`：
  - 同批常规更新按列集合分组、每块最多 50 行合并为单条 `CASE WHEN` 批量 `UPDATE`（`SAVEPOINT` 保护，遇并发 `rowcount` 不符或 1062 自动回滚并无缝回退逐行精准隔离冲突）；
  - 同批软删每块最多 80 行合并为单条批量 `UPDATE`（云端不存在项 0 SQL 直接判 `idempotent`）；
  - 批前预检双条件改用 `UNION` 分别走主键与二级唯一索引，避免 `OR` 退化；
  - 遇 `1146`（缺表）或 `1054`（缺列）自动按 `schema_registry` 执行幂等 `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ADD COLUMN`（严禁 `DROP`）后重试；放宽普通表批大小上限至 `250` 并返回 `elapsed_sec`。

### 2.4 `v2.7.71` — 拉取整页跨行压缩、上行压缩、缺列兼容、聚合跳表与局部哈希回填
- `src/backend/services/cloud_db/pull_engine.py`、`local_applier.py`、`reconciler.py`、`push_engine.py`：
  - **整页跨行压缩拉取**：针对跨境公网单 TCP 流明文带宽受限（~25 KB/s）根因，在真实拉取单页时采用 `SELECT COMPRESS(JSON_ARRAYAGG(JSON_OBJECT(...)))` 将整页 500 行跨行 zlib 压缩为单个 BLOB（实测 `bacterial_samples` 500 行 1273 KB → 47.4 KB，压缩比 26.9:1；`freezers` 3 台 272 KB → 15.1 KB，压缩比 18:1），客户端解压后按 `(updated_at, pk)` 严格排序，遇异常自动静默回退常规分页；
  - **上行大载荷透明压缩**：`push_engine.py` 对 `>= 2 KB` 且压缩收益显著的文本/JSON 列透明使用 `CAST(UNCOMPRESS(%s) AS CHAR CHARACTER SET utf8mb4)`（JSON 列额外转 `JSON`），上行流量缩减 10–18 倍；
  - **缺表缺列优雅兼容与游标推进修复**：单次 `information_schema.COLUMNS` + 单条 `UNION ALL` 聚合摘要 SQL 一次性识别缺表（`missing_tables`）、缺列（`missing_columns`，仅投影云端已有列杜绝 `1054` 中断）以及空表/未变动表（0 RTT 跳过）；同步修复单表拉取完成后游标推进至 `max(upper_bound, page_ts)`，消除无新数据时重复拉取末尾窗口记录；
  - 分页上限放宽至常规表 `500`、大负载表 `50`、`freezers` `10`；`local_applier.refresh_pulled_entity_hashes()` 新增 `only_tables` 局部刷新参数，0 变动时跳过全库 SHA-256 重算；返回 `elapsed_sec`、`missing_tables`、`missing_columns`、`skipped_tables`。

---

## 3. 验证记录

- 离线单测：`pytest tests/test_bio_db_update.py tests/test_cloud_db_*.py tests/test_repo_hygiene.py -m offline -q` 全绿通过。
- 静态检查：`ruff check` 与 `pyright` 全部 0 错 0 警告。
- 本机实测：
  - CheckV DB 准确识别为 `6518.06 MB` / `2026-04-26 01:21:20`（同步修复 Phold `13289.70 MB`、PhageScope `973.43 MB`、Pharokka `1808.56 MB`）；
  - 云端只读影子实测：`bacterial` 首次全量 2177 行由 `74.62 s` 降至 `8.89 s`（提速 8.4x），二次增量无变动 `1.20 s`；`viral` 在缺 2 表 12 列的旧云库结构下由 `1054/1146` 报错恢复为 `ok=True` 全量 `8.38 s` / 二次增量 `1.53 s`。
