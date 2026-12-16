# 配型谱数据存储与在线文档同步重构计划（方案 1：矩阵主导 + 紧凑汇总）

## 1. 背景与现状诊断

通过对本地配型谱核心存储与在线同步链路的核查，现行实现存在以下结构性问题：

1. **原始观测与静态元数据、共识表型、时序曲线混杂**：`phage_host_assays` 同时承载实验明细、`phage_name`/`host_species` 与 Excel 原始编号文本快照、覆盖率/表型相似度所依赖的“当前有效宿主谱”结论，以及体量较大的 `od_curve_json` 时序数组。
2. **多口径共识冲突**：配型谱展示与导出在三处采用不同聚合口径：
   - `matching_sheet_sync._build_matrix_sheet_grid` 取 `lysis_score` 最大值（历史最高分）；
   - `matching_store._group_lysis_rows` 按 `updated_at DESC` 取最新条；
   - `matching_analytics._aggregate_cell_metrics` 按单元格复孔均值汇总。
3. **重复数据与日期格式脏数据**：重复导入与行键拼接规则变化会生成相同 `(phage, host, assay_date, spot_grade, ...)` 的重复明细；部分 Excel 导入日期保留 `YYYY-MM-DD 00:00:00` 尾缀。
4. **在线文档写放大与主次倒置**：
   - 当前先写 19 列的 `<属>-明细`、再写 `<属>-矩阵`，且明细包含大量无扩展指标的纯阴性（`- / 0`）历史明细，导致在线表格膨胀到数万单元格，在腾讯文档浏览器坐标逐格差异更新（`batch_set_cells`）和公式前缀转义（`+++` / `-`）下容易出现慢写与残余重复行。
   - `<属>-矩阵` 对科研人员最直观、体积最小，但当前仅单向导出，在线修改矩阵后无法直接拉回本地；同时本地面板/孔位模型中的 `replace_well_bindings` 采用整表先删后插与全量复制 `layout_json` 的方式，产生冗余写入与云端同步墓碑。
5. **局部同步缺陷**：
   - `matching_sheet_sync._ensure_local_workbook_matching_columns` 读取 `config.get("file_path")`，而 `local_file_sync` 实际配置键为 `path`；
   - `matching_store.list_assays` 默认 `limit=5000`，当规模增长后存在静默截断风险；
   - `build_matching_matrix` 为空白未测格也序列化完整空对象到 `cell_meta` 二维矩阵中，造成传输与序列化膨胀；
   - 按 `panel_id` 推送在线表时仍会覆盖连接器全局 `auto_sync_sheet_id` 与 `last_fingerprint`，并可能误删其他属的远端工作表。

---

## 2. 总体目标与实施路线

采用 **方案 1（矩阵主导 + 紧凑汇总 + 分层物化存储）**，分三个阶段按“测试先行（TDD）-> 实现 -> 门禁验证”的顺序推进：

### 阶段 A：历史重复清理、日期归一化与共识聚合收口
1. **日期归一化与确定性指纹**：
   - 统一配型日期格式化为纯 `YYYY-MM-DD`（剥离 ` 00:00:00` / `T00:00:00`）。
   - 确定性幂等写入守卫：对于缺少显式 `external_row_key` 或来自批量导入且完全等价的记录（同一噬菌体、同一宿主、同方法、同日期、同复孔、同等级/评分/板孔与扩展参数），命中既有活跃记录时执行更新复用而非不断生成随机 UUID 重复插入。
2. **安全去重维护方法**：
   - 在 `MatchingStore` 提供显式、事务安全的 `deduplicate_exact_assays(dry_run=False)` 维护工具，识别完全等价的重复行（优先保留有 `plate_id`、有 `od_curve_json`、有扩展指标或更新时间最新的主记录），删除冗余副本并触发 `cloud_db.write_hooks.record_assay_delete_in_tx` 写入云端软删墓碑，同时刷新实体画像。
3. **单一权威共识函数 (`resolve_pair_consensus`)**：
   - 统一口径：**以最新已核验测定（按 `assay_date DESC, is_verified DESC, updated_at DESC, id DESC`）作为 `(phage, host)` 当前有效共识**，同时保留 `assay_count`（测定次数）、`has_conflict`（同一配对历史存在正负/多等级差异标记）、`has_halo` / `is_turbid` 与最高/均值参考字段，供矩阵导出、双向裂解关联摘要与分析界面共享，消除三套口径打架。

### 阶段 B：在线文档同步重构（矩阵主导 + 紧凑汇总 + 双向矩阵拉取）
1. **Sheet 结构调整（默认在线同步模式 `compact_matrix`）**：
   - **主工作表 `<属>-矩阵`（排在首位）**：`(噬菌体 x 宿主菌)` 二维矩阵。单元格采用紧凑记法：空白=未测定；`-`=阴性；`CL`/`+++`/`++`/`+`/`±` 搭配可选微标记 `(H)` 晕环、`(T)` 浑浊（如 `++(H)`），使用同一共识聚合规则生成。
   - **辅工作表 `<属>-汇总`（默认替代全量 19 列历史 `<属>-明细`）**：按 `(噬菌体, 宿主)` 去重聚合，默认过滤无扩展指标（`eop`、`plaque_diameter_mm`、`halo_diameter_mm`、`moi`、`od_curve_json`、`notes` 全空）的纯阴性 `- / 0` 记录，仅保留核心列（`噬菌体编号`、`宿主菌编号`、`测定方法`、`点滴等级`、`裂解评分`、`表型标记`、`测定次数`、`冲突提示`、`最近测定日期`、`操作员/备注`），体量压缩约 85%-90%。
   - **完整历史归档导出（按需 `.xlsx`）**：保留全量 19 列历史明细与全部阴性记录的 `.xlsx` 离线归档下载入口（`include_negatives=True` / `export_mode="archive_full"`），兼顾长期可追溯性。
2. **矩阵双向拉取（Online Matrix -> Local DB）**：
   - 增强 `strain_sheet_normalizer` 与 `sync_pipeline`，支持从多表 `<属>-矩阵` 工作簿及单个 `*-矩阵` 工作表双向解析写回本地 `phage_host_assays`；
   - 解析 `grade(H,T)`（支持 `CL`、`+++(H)`、`+(T)`、`++(H,T)`、`-`、评分数字等），严格跳过空白未测单元格，不对未变更或空白格生成误删或空记录；
   - 写回时保留既有测定关联的 `plate_id` 与 `well_label` 实验板溯源信息，并记录稳定的锚定 `external_row_key`。
3. **修复同期发现的同步问题**：
   - 修复 `_ensure_local_workbook_matching_columns` 兼容 `config.get("path")` 与 `config.get("file_path")`；
   - `_sync_remote_groups_and_verify` 对所有目标工作表（包含矩阵与汇总）复用预读缓存 `prefetched`；
   - Scoped `panel_id` 推送不覆盖连接器全局 `auto_sync_sheet_id` / `last_fingerprint`，且不删除工作簿内其他无关/非本批次属的工作表；
   - 取消内部全表分析/导出链路的 5000 条静默截断（`list_assays` 提供合理安全页读/无上限开关）。

### 阶段 C：本地分层物化与云端主键/板孔写入优化
1. **物化共识层 `phage_host_profiles`**：
   - 新增本地表 `phage_host_profiles`（主键 `(phage_key, host_key)`），在 `upsert_assays_batch`、`delete_lysis_link`、`delete_panel`、`commit_sync`、`submit_readings` 与 `deduplicate_exact_assays` 事务中增量重算涉及的配对画像；
   - `build_matching_matrix` 改为仅返回非空单元格的稀疏 `cell_meta`（或兼容前端安全访问辅助），消除空白格导致的 MB 级 JSON 冗余。
2. **曲线剥离与点位唯一约束**：
   - 在本地 SQLite 同步拆分 `phage_assay_curves` 表（与 TiDB DDL 对齐）并兼容旧 `od_curve_json` 字段读写平滑迁移；
   - 为 `phage_host_assays` 增加部分唯一索引 `UNIQUE(plate_id, well_label) WHERE plate_id IS NOT NULL AND well_label IS NOT NULL`（创建前安全整理冲突点位）。
3. **实验板/孔位增量更新与布局去重**：
   - `matching_plates` 在面板布局未覆盖时不重复存储完整 `layout_json`（读取时回退至所属面板）；
   - `replace_well_bindings` 按 `(plate_id, well_label)` 原位 `UPDATE` / 补插 / 仅清理被移除孔位，避免每次编辑孔位都生成 `2 * N` 条云端 Outbox 删除与新建事件。
4. **云端主键稳态化（平滑兼容迁移）**：
   - 保持现有 `cloud_sync_entity_versions` 与既定 `test_cloud_db_*` 契约兼容的前提下，引入/锚定稳定不可变同步主键策略，避免后续编辑 `external_row_key` 时发生 `make_assay_id(external_row_key)` 主键漂移与云端残留幽灵行；确保同步路径与 Outbox 钩子在 `test_cloud_db_*` 下 100% 一致通过。

---

## 3. 验收与门禁标准

- **静态检查**：改动 Python 模块通过 `ruff check`、`C901 <= 25` 与 `pyright -p pyrightconfig.ci.json` 零报错；改动前端通过 `eslint` 与 `npm run build`。
- **定向测试**：`tests/test_biobank_matching*.py`、`tests/test_biobank_online_sync_and_scheduler.py`、`tests/test_cloud_db_*.py -m offline` 及前端 `matchingModule.test.ts` / `connectorsModule.test.ts` 全部通过。
- **生产库安全**：所有自动化测试均在临时目录（`tmp_path`）执行，不触碰工作区 `database/strain.db` 真实库存数据。
