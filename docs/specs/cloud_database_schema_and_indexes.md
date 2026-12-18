# TiDB Cloud 单集群双库（细菌 / 病毒）表结构、索引与同步规范 (v2.1)

## 1. 架构总览与单集群双库边界

本规范基于本地 SQLite（`database/strain.db`、`database/sequences.db`）、腾讯文档在线共享表格（细菌入库表 19/20 列、噬菌体入库表 18 列、配型谱 17 列明细与矩阵）以及 Phase 0 环境实测结果制定，面向 **TiDB Cloud Starter 单集群双库（集群名 `biobank`，内设 `biobank_bacterial` 与 `biobank_viral` 两套业务库）**。原初期验证用的独立集群保留不做改动。

### 1.1 三端数据流与单集群双库职责划分

```mermaid
flowchart LR
    LocalSQLite["本地 SQLite (strain.db + sequences.db + sync_outbox)"]
    TencentDocs["腾讯文档在线表格 (入库分表 + 配型谱)"]
    subgraph CloudBiobank["TiDB Cloud 集群: biobank (Starter)"]
        CloudBact["biobank_bacterial (12 表)"]
        CloudViral["biobank_viral (15 表)"]
    end

    LocalSQLite <-->|"Outbox 推送 + 服务端上界游标拉取"| CloudBact
    LocalSQLite <-->|"Outbox 推送 + 服务端上界游标拉取"| CloudViral
    TencentDocs <-->|"remote_record_id 对账与受控回写"| LocalSQLite
    CloudViral <-->|"同集群跨库关联 (host_strain_code / host_strain_id)"| CloudBact
```

- **单集群双库收益**：`biobank_bacterial` 与 `biobank_viral` 部署于同一 `biobank` 集群内，既维持细菌与噬菌体业务 Schema 边界清晰，又支持同集群跨库 `SELECT` / `JOIN` 巡检、共享统一时间线导出与联合恢复。
- **`biobank_bacterial`（12 张表）**：承载细菌属码规则、物理冰箱拓扑、细菌主台账、孔位唯一占用表（`sample_slot_occupancies`）、16S/Marker 序列（WGS 等大基因组外置仅存元数据与 `storage_uri`）、传代/效价批次、批量保藏审计流水、生信关联摘要与附件元数据索引。
- **`biobank_viral`（15 张表）**：承载噬菌体属码规则、物理冰箱拓扑、噬菌体主台账、孔位唯一占用表（`sample_slot_occupancies`）、噬菌体序列（超限大序列同样外置）、效价传代批次、配型面板与裂解明细（`matching_panels` + `phage_host_assays`）、液体动力学生长曲线（`phage_assay_curves`）、批量保藏审计流水、生信关联摘要与附件元数据索引。
- **不入云（保持本地独有）表清单**：
  1. `biobank_connectors`、`.biobank_secrets.json`、`.cloud_db_secrets.json` 与 `sync_outbox`：各终端本地连接器配置、隔离密钥与本地发件箱队列；
  2. `analysis_history`、`annotation_tasks`、`assembly_tasks`、`pan_genomics_tasks`、`phage_scan_tasks`、`phage_structure_tasks`、`sys_config`、`tree_history`：本地任务队列与设备本地路径不入云，仅同步摘要桥接表 `sample_analysis_links`。

### 1.2 TiDB Cloud Starter 实测基线与体积/索引设计原则

1. **Starter 官方资源基线与 Phase 0 实测核验**：
   - TiDB Cloud Starter 免费额度为单集群 **`5 GiB` 行存 + `5 GiB` 列存 + `50M RU / 月`**。
   - **Phase 0 实测核验结果（`biobank` 集群）**：
     - 服务端版本：`8.0.11-TiDB-v8.5.3-serverless`；
     - TLS 与会话时区：`TLSv1.3 / TLS_AES_128_GCM_SHA256`（`Ssl_verify_mode=5`），`@@session.time_zone = '+00:00'`；
     - 关键变量：`tidb_txn_entry_size_limit = 0`（遵循平台默认 `6 MiB` 单 KV Entry 上限），`max_allowed_packet = 67108864`（`64 MiB`），`wait_timeout = 28800`，`interactive_timeout = 28800`；
     - `AUTO_RANDOM` 冒烟建表与分布式主键生成通过；
     - `VIRTUAL` 生成列 `UNIQUE KEY` 实测：`1062 Duplicate entry` 拦截通过，软删复用流水号通过，`EXPLAIN WHERE active_sample_code = ?` 确认走 `Point_Get` 直接命中生成列索引。
2. **TiDB 专有语法边界声明**：`cloud_sync_runs` 使用 TiDB 专有 `BIGINT UNSIGNED AUTO_RANDOM` 主键打散写热点（标准 MySQL 8.0 不兼容，`cloud_db_migrator.py` 头部与执行前须明确校验目标引擎为 TiDB）。
3. **整行 UTF-8 实际字节数闸门（防 `Error 8025: entry too large`）**：
   - TiDB 单 KV Entry 默认上限为 `6 MiB`（`tidb_txn_entry_size_limit=0` 走平台默认 `6 MiB`），且单事务最大持续时间 `30 分钟`。
   - `bacterial_sequences` 与 `viral_sequences` **仅存储 `<= 2 MiB` 的 16S / Marker / 常规噬菌体基因组正文**；细菌 WGS（常达 `5~7+ MiB`）及所有超过 `2 MiB` 的大序列 `sequence_text` 置 `NULL`，仅同步 `seq_len`、`gc_content`、`seq_sha256` 与规范对象存储 `storage_uri`。
   - 写入层前置执行**整行 UTF-8 实际字节数检查**（汇总单行所有文本及 `extra_meta_json`、`summary_json`、`notes`、`od_curve_json`、`tsv_by_sheet_json` 编码字节）：任意单行总负载必须 **`< 4 MiB`**，超限立即拦截并告警。
4. **软删除墓碑、`VIRTUAL` 生成列与强制查询契约**：
   - 全部参与双向同步的表统一包含 `created_at`、`updated_at`、`deleted_at`（`DATETIME(3)`）与 `sync_version BIGINT NOT NULL DEFAULT 1`。
   - `bacterial_samples` / `viral_samples`（`active_sample_code`）、`phage_host_assays`（`active_external_row_key`）、`sample_analysis_links`（`active_link_key`）与 `sample_slot_occupancies`（`active_slot_key`）统一采用 **`VIRTUAL` 生成列 + `UNIQUE KEY`** 实现软删后编号/孔位/关联可回收复用，省去主表双倍存储冗余。
   - **SQL 命中硬约定**：查在库有效记录必须直接命中生成列（如 `WHERE active_sample_code = ?`、`WHERE active_slot_key = ?`、`WHERE active_external_row_key = ?`、`WHERE active_link_key = ?`），避免 `WHERE sample_code = ? AND deleted_at IS NULL` 退化为全表扫描。
5. **精简二级索引控 RU**：TiDB 每个二级索引都会放大写入 RU，万级以下体量不给低区分度列或暂未高频直查列建索引，仅保留核心唯一/业务/游标索引，后续按真实慢查询在线 `ADD INDEX`。

---

## 2. 本地 SQLite、腾讯文档与云端字段映射总表

### 2.1 细菌入库与台账字段映射（腾讯文档 19/20 列 + 云端扩展列）

| 腾讯文档列序 / 来源 | 腾讯文档表头 | 本地 `strain.db` (`records` / `metadata`) | `biobank_bacterial.bacterial_samples` 列 | 类型与约束 | 说明 |
|---|---|---|---|---|---|
| 1 | `编号` | `records.sample_code` | `sample_code` / `active_sample_code` | `VARCHAR(64) NOT NULL` | 格式 `<4位属码或ZJ><4位流水号>`；`active_sample_code` 为 `VIRTUAL` |
| 2 | `标识` | `records.code_source` / `meta.sourceFlag` | `code_source` | `VARCHAR(8) NOT NULL DEFAULT '-'` | 枚举 `-` / `B` / `G` / `P` / `T` |
| 3 | `种名` | `records.species` / `meta.speciesCn` / `meta.speciesLatin` | `species` / `species_cn` / `species_latin` | `VARCHAR(255)` | 兼容中文种名、拉丁学名与拼接显示名 |
| 4 | `保存位置` | `records.position` / `records.box_id` / `meta.tubeSlots` | `position` / `box_id` / `slot_start` / `slot_end` / `tube_count` / `tube_slots_json` | 字符 + 整型 + JSON | 一株三管同时拆行写入 `sample_slot_occupancies` 原子防撞孔 |
| 5 | `入库时间` | `records.collection_date` / `meta.storageDate` | `collection_date` / `storage_date` | `VARCHAR(32)` + `DATE` | `collection_date` 留存原始文本，`storage_date` 存 `YYYY-MM-DD` |
| 6 | `菌株来源` | `records.country` + `records.source` / `meta.rawOrigin` / `meta.sourceChannel` | `country` / `source` / `raw_origin` / `source_channel` | `VARCHAR(128)` / `VARCHAR(255)` | 严格分离采集地区与分离基质/渠道 |
| 7 | `宿主样本` | `records.host` / `meta.hostSample` | `host` / `host_sample` | `VARCHAR(128)` / `VARCHAR(255)` | 生物宿主入 `host`，非生物基质留痕于 `host_sample` |
| 8 | `毒力基因` | `meta.virulenceGenes` | `virulence_genes` | `VARCHAR(512)` | 保留逗号/分号分隔文本 |
| 9 | `最适培养温度` | `meta.growthTemp` | `growth_temp` | `VARCHAR(64)` | 如 `28℃` / `37℃` |
| 10 | `选择性平板1菌落特征` | `meta.selectivePlate1` | `selective_plate_1` | `VARCHAR(255)` | 平板形态文本 |
| 11 | `选择性平板2菌落特征` | `meta.selectivePlate2` | `selective_plate_2` | `VARCHAR(255)` | 平板形态文本 |
| 12 | `氧化酶实验` | `meta.oxidaseTest` | `oxidase_test` | `VARCHAR(64)` | 阴性 / 阳性等 |
| 13 | `触媒实验` | `meta.catalaseTest` | `catalase_test` | `VARCHAR(64)` | 阴性 / 阳性等 |
| 14 | `是否验证` | `meta.isVerified` | `is_verified_flag` | `VARCHAR(32)` | 兼容 `"" / 是 / 否 / -` |
| 15 | `是否测序` | `meta.isSequenced` | `is_sequenced_flag` | `VARCHAR(32)` | 含序列或 16S 测序标记 |
| 16 | `是否为扩增宿主` | `meta.isAmplificationHost` | `is_amplification_host` | `VARCHAR(32)` | 细菌作为噬菌体宿主标记 |
| 17 | `原编号（其他来源需填）` | `records.strain` / `meta.originalCode` | `original_code` | `VARCHAR(128)` | 对应台账原始株号 |
| 18 | `能否被裂解` | `meta.canBeLysed` | `can_be_lysed` | `VARCHAR(32)` | 与配型谱联动展示 |
| 19 | `裂解phage编号` | `meta.lyticPhageIds` | `lytic_phage_ids` | `VARCHAR(512)` | 冗余摘要列表，明细以 `biobank_viral.phage_host_assays` 为准 |
| 20（可选） | `市面产品裂解测试` | `meta.commercialProductLysisTest` | `commercial_product_lysis_test` | `VARCHAR(255)` | 按模糊表头匹配读入 |
| 本地/标签必填 | 传代代数 | `records.code_passage` / `meta.passageNumber` | `code_passage` / `passage_label` | `INT` + `VARCHAR(32)` | 如 `1` 与 `"P1"`，不写入腾讯文档 19 列 |
| 本地/物理 | 冰箱物理定位 | `records.freezer_id..box_id` / `meta.physicalBoxId` | `freezer_id` / `shelf_id` / `cabinet_id` / `drawer_id` / `physical_box_id` | `VARCHAR(64)` | 未手动绑定物理冰箱时保持 `NULL` |
| 远端稳定对账 | 共享表记录身份 | `meta.remoteRecordId` / `meta.sourceSheet` / `meta.remoteSheet` / `meta.remoteExcelRow` / `meta.remoteSync` | `remote_record_id` / `source_sheet` / `remote_sheet` / `remote_excel_row` / `remote_sync_json` | 字符 + 整型 + JSON | `remote_excel_row` 仅作位置缓存；写回以 `remote_record_id` 或 `sample_code` 为准 |
| 兜底扩展 | 未映射元数据 | `records.metadata` 其余字段 | `extra_meta_json` | `JSON` | 保留长尾键（须参与整行字节数检查） |
| 垂直拆表 | 16S/Marker/WGS | `records.sequence` + `sequences.db:sequences` | `bacterial_sequences` 表 | 独立子表 | `<= 2 MiB` 存正文；WGS 等超限大序列 `sequence_text=NULL` 仅存元数据与 `storage_uri` |

### 2.2 噬菌体入库与台账字段映射（腾讯文档 19 列 + 四宿主字段语义厘清）

- **四个宿主关联字段的明确语义边界**：
  1. `initial_host_code`：第 8 列「初始宿主菌编号」，分离纯化阶段使用的原始宿主标识（历史文本留痕）。
  2. `optimal_host_code`：第 9 列「最适宿主菌编号」，扩增制备表现最优的宿主编号。
  3. `host_strain_code`：**当前系统正式关联的宿主细菌标准入库编号**（如 `QDBA0153`，可直联 `biobank_bacterial.bacterial_samples.active_sample_code`）。
  4. `host_strain_id`：**当前正式关联的宿主细菌样本 UUID**（对应 `biobank_bacterial.bacterial_samples.id`，`records.host` 仅存显示名称时通过它与 `host_strain_code` 构成精准双键引用）。

| 腾讯文档列序 / 来源 | 腾讯文档表头 | 本地 `strain.db` (`records` / `metadata`) | `biobank_viral.viral_samples` 列 | 类型与约束 | 说明 |
|---|---|---|---|---|---|
| 1 | `编号` | `records.sample_code` | `sample_code` / `active_sample_code` | `VARCHAR(64) NOT NULL` | 格式 `<2位拼音首字母>P<拉丁首字母><4位流水号>`；`VIRTUAL` 唯一 |
| 2 | `标识` | `records.code_source` / `meta.sourceFlag` | `code_source` | `VARCHAR(8) NOT NULL DEFAULT '-'` | `-` / `B` / `G` / `P` / `T` |
| 3 | `保存位置` | `records.position` / `records.box_id` | `position` / `box_id` / `slot_start` / `slot_end` / `tube_count` / `tube_slots_json` | 字符 + 整型 + JSON | 第 3 列；同步维护 `sample_slot_occupancies` |
| 4 | `入库时间` | `records.collection_date` / `meta.storageDate` | `collection_date` / `storage_date` | `VARCHAR(32)` + `DATE` | `collection_date` 留存原文，`storage_date` 存 `YYYY-MM-DD` |
| 5 | `种名` | `records.species` / `meta.speciesCn` / `meta.speciesLatin` | `species` / `species_cn` / `species_latin` | `VARCHAR(255)` | 如宿主/噬菌体命名 |
| 6 | `毒株来源` | `records.country` + `records.source` / `meta.rawOrigin` | `country` / `source` / `raw_origin` / `source_channel` | `VARCHAR(128)` / `VARCHAR(255)` | 地区与基质分离 |
| 7 | `噬菌体原始编号` | `records.strain` / `meta.phageOriginalCode` | `phage_original_code` | `VARCHAR(128)` | 对应 `records.strain` 主显示原始号 |
| 8 | `初始宿主菌编号` | `meta.initialHostCode` | `initial_host_code` | `VARCHAR(128)` | 初始分离宿主 |
| 9 | `最适宿主菌编号` | `meta.optimalHostCode` / `meta.hostStrain` | `optimal_host_code` | `VARCHAR(128)` | 最适扩增宿主 |
| 跨库正式宿主关联 | 当前宿主菌实体 | `records.host` / `meta.hostStrainId` / `meta.hostStrainCode` | `host` / `host_strain_code` / `host_strain_id` | `VARCHAR(128)` / `VARCHAR(64)` | `host_strain_code` + `host_strain_id` 与细菌库精准对齐 |
| 10 | `最适扩增温度` | `meta.growthTemp` | `growth_temp` | `VARCHAR(64)` | 扩增温度 |
| 11 | `最高扩增效价` | `meta.maxTiter` | `max_titer` | `VARCHAR(64)` | 兼容 `PFU/mL` 字符串与科学计数显示 |
| 12 | `入库效价` | `meta.storageTiter` | `storage_titer` | `VARCHAR(64)` | 入库/保藏时实测效价（与最高扩增效价独立记录） |
| 13 | `最适培养基条件` | `meta.optimalMedium` | `optimal_medium` | `VARCHAR(255)` | 培养基配方与条件 |
| 14 | `生活习性` | `meta.lifestyle` | `lifestyle` | `VARCHAR(64)` | 如 `裂解性 (Lytic)` / `温和性 (Temperate)` |
| 15 | `是否验证` | `meta.isVerified` | `is_verified_flag` | `VARCHAR(32)` | 验证标志 |
| 16 | `是否测序` | `meta.isSequenced` | `is_sequenced_flag` | `VARCHAR(32)` | 测序标志 |
| 17 | `是否有解聚环` | `meta.hasDepolymeraseHalo` | `has_depolymerase_halo` | `VARCHAR(32)` | 解聚酶环表型 |
| 18 | `是否为基础方` | `meta.isBaseFormula` | `is_base_formula` | `VARCHAR(32)` | 鸡尾酒基础方标记 |
| 19 | `原编号（其他来源需填）` | `meta.originalCode` | `original_code` | `VARCHAR(128)` | 外部引入或赠送原号 |
| 本地/标签必填 | 传代代数 | `records.code_passage` / `meta.passageNumber` | `code_passage` / `passage_label` | `INT` + `VARCHAR(32)` | 标签打印必填项 |
| 远端稳定对账 | 共享表记录身份 | `meta.remoteRecordId` / `meta.sourceSheet` / `meta.remoteSheet` / `meta.remoteExcelRow` | `remote_record_id` / `source_sheet` / `remote_sheet` / `remote_excel_row` / `remote_sync_json` | 字符 + 整型 + JSON | `remote_excel_row` 仅作位置缓存 |
| 垂直拆表 | 基因组/Marker 序列 | `records.sequence` + `sequences.db:sequences` | `viral_sequences` 表 | 独立子表 | `<= 2 MiB` 常规噬菌体基因组入云；超大序列仅存元数据与 `storage_uri` |

### 2.3 配型谱明细与矩阵映射（`biobank_viral.matching_panels` + `phage_host_assays` + `phage_assay_curves`）

- 腾讯文档按**宿主属分表**组织为 `<属码或物种>-明细`（17 列）与 `<属码或物种>-矩阵`（透视展示视图，**矩阵表属于派生展示视图，云端不单设静态矩阵冗余表，直接通过 `phage_host_assays` 复合索引实时聚合渲染**）。
- 17 列配型明细映射至 `phage_host_assays`：
  1. `噬菌体编号` → `phage_code`（并解析 `phage_sample_id`）；
  2. `噬菌体原编号` → `phage_name`；
  3. `宿主菌编号` → `host_strain_code`（关联同集群 `biobank_bacterial.bacterial_samples.sample_code`，并可选冗余 `host_strain_id`）；
  4. `宿主菌原编号` → `host_name`；
  5. `宿主物种` → `host_species`；
  6. `测定方法` → `assay_type`（默认 `spot`）；
  7. `点滴等级` → `spot_grade`（`CL / +++ / ++ / + / ± / -`）；
  8. `裂解评分` → `lysis_score`（`0~5`）；
  9. `EOP` → `eop`；
  10. `噬斑直径(mm)` → `plaque_diameter_mm`；
  11. `晕环直径(mm)` → `halo_diameter_mm`；
  12. `MOI` → `moi`；
  13. `复孔序号` → `replicate_index`（默认 `1`）；
  14. `测定日期` → `assay_date`（保留原始文本）+ `assay_date_parsed`（`DATE` 类型归一化 `YYYY-MM-DD`）；
  15. `操作员` → `operator`；
  16. `备注` → `notes`；
  17. `所属面板` → `panel_id`（关联 `matching_panels.id`）。
- 动力学与溯源扩展列：`growth_inhibition_pct`、`auc_ratio`、`condition_json`、`source_type`、`source_connector_id`、`external_row_key`（配合 `VIRTUAL` 生成列 `active_external_row_key`）、`synced_at`、`is_verified`、`od_curve_json`（下沉至 `phage_assay_curves`，整行 UTF-8 `< 4 MiB`）。

---

## 3. `biobank_bacterial` 云库完整 DDL 与索引说明（12 张表）

以下 DDL 面向 **`biobank` 集群（`TiDB v8.5.3 Serverless`）**，字符集 `utf8mb4` / `utf8mb4_unicode_ci`。`cloud_sync_runs` 使用 TiDB 专有 `AUTO_RANDOM` 主键，仅支持 TiDB 执行。

```sql
CREATE DATABASE IF NOT EXISTS `biobank_bacterial`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE `biobank_bacterial`;

-- 1. 云库 Schema 版本迁移记录表
CREATE TABLE IF NOT EXISTS `schema_migrations` (
  `version` VARCHAR(32) NOT NULL COMMENT '迁移版本号，如 20261207_001',
  `description` VARCHAR(255) NOT NULL COMMENT '变更摘要',
  `checksum` VARCHAR(64) NOT NULL DEFAULT '' COMMENT 'DDL 摘要校验值',
  `applied_by` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '执行客户端或管理员标识',
  `applied_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='云库结构版本基线表';

-- 2. 细菌属码规则与分表映射表（对应 biobank_genus_rules）
CREATE TABLE IF NOT EXISTS `bacterial_genus_rules` (
  `genus_code` VARCHAR(16) NOT NULL COMMENT '属码，如 QDBA、HJBV、ZJ',
  `genus_cn` VARCHAR(128) NOT NULL COMMENT '中文属名',
  `genus_latin` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '拉丁学名',
  `sheet_name` VARCHAR(64) NOT NULL COMMENT '腾讯文档目标分表名',
  `is_builtin` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '1=内置规则, 0=人工扩充规则',
  `notes` VARCHAR(512) NOT NULL DEFAULT '',
  `sync_version` BIGINT NOT NULL DEFAULT 1 COMMENT '乐观锁与同步版本号',
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`genus_code`),
  KEY `idx_bgr_sheet_name` (`sheet_name`),
  KEY `idx_bgr_sync_cursor` (`updated_at`, `genus_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌属码规则与共享表分页签映射';

-- 3. 物理冰箱与多层冻存拓扑表（仅在用户手动绑定物理冰箱时写入）
CREATE TABLE IF NOT EXISTS `freezers` (
  `id` VARCHAR(64) NOT NULL COMMENT '冰箱 UUID',
  `name` VARCHAR(128) NOT NULL COMMENT '冰箱名称',
  `model` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '设备型号',
  `location` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '实验室摆放位置',
  `structure_json` JSON NOT NULL COMMENT 'shelves->cabinets->drawers->boxes->positions 五级嵌套 JSON',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bf_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌云库物理冰箱拓扑定义';

-- 4. 细菌主台账表（含 remote_record_id 稳定身份锚点与 VIRTUAL active_sample_code）
CREATE TABLE IF NOT EXISTS `bacterial_samples` (
  `id` VARCHAR(64) NOT NULL COMMENT '本地/全网统一样本 UUID',
  `sample_code` VARCHAR(64) NOT NULL COMMENT '标准入库编号，如 QDBA0153',
  `active_sample_code` VARCHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, `sample_code`, NULL)) VIRTUAL COMMENT '非删除态唯一编号（VIRTUAL 避免主表存储冗余）',
  `code_source` VARCHAR(8) NOT NULL DEFAULT '-' COMMENT '来源标识: -/B/G/P/T',
  `code_category` VARCHAR(8) NOT NULL DEFAULT 'B' COMMENT '类别固定为 B',
  `code_genus` VARCHAR(16) NOT NULL DEFAULT '' COMMENT '4位属码或 ZJ',
  `code_species` VARCHAR(32) NOT NULL DEFAULT '',
  `code_serial` INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '4位顺序流水号',
  `code_passage` INT NULL DEFAULT NULL COMMENT '传代次数数值（如 1 对应 P1）',
  `passage_label` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '规范化传代代数文本（如 P1）',
  `name` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '台账显示名称',
  `original_code` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '原编号 / strain',
  `accession` VARCHAR(128) NOT NULL DEFAULT '' COMMENT 'NCBI/外部登录号',
  `species` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '完整物种名（兼容显示与筛选）',
  `species_cn` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '中文种名',
  `species_latin` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '拉丁学名',
  `sample_type` VARCHAR(32) NOT NULL DEFAULT 'Bacteria',
  `sequence_type` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '仅在存在真实序列时填入',
  `country` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '采集地区/省市',
  `source` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '分离来源/非生物基质',
  `host` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '宿主名称',
  `raw_origin` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '腾讯文档第6列 菌株来源 原文',
  `host_sample` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '腾讯文档第7列 宿主样本 原文',
  `source_channel` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '来源渠道标识文本',
  `collection_date` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '原始采集/入库日期文本',
  `storage_date` DATE NULL DEFAULT NULL COMMENT '结构化归一化入库日期 (YYYY-MM-DD)',
  `box_id` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '逻辑冻存盒号，如 QDBA-AE',
  `position` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '位置区间文本，如 QDBA-AE-61~63',
  `slot_start` SMALLINT UNSIGNED NULL DEFAULT NULL COMMENT '盒内起始孔号 (1~100)',
  `slot_end` SMALLINT UNSIGNED NULL DEFAULT NULL COMMENT '盒内结束孔号 (1~100)',
  `tube_count` TINYINT UNSIGNED NOT NULL DEFAULT 3 COMMENT '占孔/分装管数（默认3管）',
  `tube_slots_json` JSON NULL DEFAULT NULL COMMENT '孔位数组，如 ["61","62","63"]',
  `freezer_id` VARCHAR(64) NULL DEFAULT NULL COMMENT '可选：人工绑定的物理冰箱 ID',
  `shelf_id` VARCHAR(64) NULL DEFAULT NULL,
  `cabinet_id` VARCHAR(64) NULL DEFAULT NULL,
  `drawer_id` VARCHAR(64) NULL DEFAULT NULL,
  `physical_box_id` VARCHAR(64) NULL DEFAULT NULL COMMENT '对应 metadata.physicalBoxId',
  `virulence_genes` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '第8列 毒力基因',
  `growth_temp` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第9列 最适培养温度',
  `selective_plate_1` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '第10列 选择性平板1菌落特征',
  `selective_plate_2` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '第11列 选择性平板2菌落特征',
  `oxidase_test` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第12列 氧化酶实验',
  `catalase_test` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第13列 触媒实验',
  `is_verified_flag` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第14列 是否验证',
  `is_sequenced_flag` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第15列 是否测序',
  `is_amplification_host` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第16列 是否为扩增宿主',
  `can_be_lysed` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第18列 能否被裂解',
  `lytic_phage_ids` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '第19列 裂解phage编号摘要',
  `commercial_product_lysis_test` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '可选第20列 市面产品裂解测试',
  `notes` TEXT NULL COMMENT '台账备注',
  `remote_record_id` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '腾讯文档稳定记录身份（优先行记录ID，缺省配合 sample_code 对账；row 仅作缓存）',
  `source_sheet` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '归属来源分表名称',
  `remote_sheet` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '远端实际写入分表名称',
  `remote_excel_row` INT NULL DEFAULT NULL COMMENT '腾讯文档 1-based 行号位置缓存（非写回唯一锚点）',
  `remote_sync_json` JSON NULL DEFAULT NULL COMMENT '远端同步回执 {connectorId, sheetId, syncedAt, missingFromRemote}',
  `extra_meta_json` JSON NULL DEFAULT NULL COMMENT '其余动态扩展元数据（含 logical_only 等）',
  `added_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_by` VARCHAR(128) NOT NULL DEFAULT '',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_bs_active_sample_code` (`active_sample_code`),
  KEY `idx_bs_genus_serial` (`code_genus`, `code_serial`),
  KEY `idx_bs_box_slots` (`box_id`, `slot_start`, `slot_end`),
  KEY `idx_bs_original_code` (`original_code`),
  KEY `idx_bs_remote_rec` (`remote_record_id`),
  KEY `idx_bs_remote_row` (`remote_sheet`, `remote_excel_row`),
  KEY `idx_bs_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌云库主台账表';

-- 5. 细菌冻存孔位唯一占用表（一株三管写 3 行，数据库层硬阻断多端并发撞孔）
CREATE TABLE IF NOT EXISTS `sample_slot_occupancies` (
  `id` VARCHAR(64) NOT NULL COMMENT '确定性或随机 UUID',
  `sample_id` VARCHAR(64) NOT NULL COMMENT '关联 bacterial_samples.id',
  `sample_code` VARCHAR(64) NOT NULL COMMENT '关联样本编号',
  `box_id` VARCHAR(64) NOT NULL COMMENT '逻辑冻存盒号，如 QDBA-AE',
  `slot_number` SMALLINT UNSIGNED NOT NULL COMMENT '盒内单个孔号 (1~100)',
  `active_slot_key` VARCHAR(96) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, CONCAT(`box_id`, '#', LPAD(`slot_number`, 3, '0')), NULL)) VIRTUAL COMMENT '非删除态盒孔唯一键（如 QDBA-AE#061）',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_bsso_active_slot` (`active_slot_key`),
  KEY `idx_bsso_sample` (`sample_id`),
  KEY `idx_bsso_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌冻存孔位逐孔唯一占用表（一株三管写3行）';

-- 6. 细菌序列垂直拆分表（<= 2 MiB 入正文，WGS 仅存元数据与对象存储 storage_uri）
CREATE TABLE IF NOT EXISTS `bacterial_sequences` (
  `id` VARCHAR(64) NOT NULL COMMENT '序列记录 UUID',
  `sample_id` VARCHAR(64) NOT NULL COMMENT '关联 bacterial_samples.id',
  `sample_code` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '冗余样本编号',
  `seq_type` VARCHAR(32) NOT NULL DEFAULT '16S' COMMENT '序列类型: 16S / Marker / WGS / Contig',
  `title` VARCHAR(255) NOT NULL DEFAULT '',
  `sequence_text` LONGTEXT NULL DEFAULT NULL COMMENT '仅存 16S/Marker <= 2 MiB 正文；WGS 等大序列置 NULL 防止超过 6 MiB KV 限制',
  `seq_len` INT UNSIGNED NOT NULL DEFAULT 0,
  `gc_content` DECIMAL(6,3) NULL DEFAULT NULL,
  `seq_sha256` CHAR(64) NOT NULL DEFAULT '' COMMENT '序列内容哈希用于去重与对象存储下载校验',
  `storage_uri` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '共享对象存储 URI（如 r2://biobank/wgs/QDBA0153.fasta.gz，禁存本地盘符）',
  `metadata_json` JSON NULL DEFAULT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `added_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bseq_sample` (`sample_id`, `seq_type`),
  KEY `idx_bseq_sha256` (`seq_sha256`),
  KEY `idx_bseq_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌序列与元数据表（WGS 外置防单行 6 MiB 溢出）';

-- 7. 细菌样本传代与效价/浓度批次表
CREATE TABLE IF NOT EXISTS `bacterial_sample_batches` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL,
  `batch_code` VARCHAR(64) NOT NULL,
  `passage_number` INT NOT NULL DEFAULT 1,
  `initial_titer` DOUBLE NULL DEFAULT NULL,
  `current_titer` DOUBLE NULL DEFAULT NULL,
  `titer_unit` VARCHAR(32) NOT NULL DEFAULT 'CFU/mL',
  `volume_ul` DOUBLE NULL DEFAULT NULL,
  `storage_temp` VARCHAR(32) NOT NULL DEFAULT '-80℃',
  `measured_at` VARCHAR(32) NOT NULL DEFAULT '',
  `expires_at` VARCHAR(32) NOT NULL DEFAULT '',
  `notes` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bsb_sample` (`sample_id`, `passage_number`),
  KEY `idx_bsb_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌子代传代与活菌定量批次表';

-- 8. 细菌批量保藏批次主表
CREATE TABLE IF NOT EXISTS `preservation_batches` (
  `id` VARCHAR(64) NOT NULL,
  `device_id` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '发起保藏的客户端/主机标识',
  `connector_id` VARCHAR(64) NULL DEFAULT NULL,
  `source_module` VARCHAR(32) NOT NULL COMMENT 'sangon_16s / blast / manual / import',
  `status` VARCHAR(32) NOT NULL,
  `total_items` INT NOT NULL DEFAULT 0,
  `synced_items` INT NOT NULL DEFAULT 0,
  `failed_items` INT NOT NULL DEFAULT 0,
  `print_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `remote_error` TEXT NULL,
  `tsv_by_sheet_json` MEDIUMTEXT NULL COMMENT '写入前须校验整行 UTF-8 字节数 < 4 MiB',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bpb_status_time` (`status`, `created_at`),
  KEY `idx_bpb_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌批量保藏批次审计主表';

-- 9. 细菌批量保藏批次明细表
CREATE TABLE IF NOT EXISTS `preservation_batch_items` (
  `id` VARCHAR(64) NOT NULL,
  `batch_id` VARCHAR(64) NOT NULL,
  `record_id` VARCHAR(64) NULL DEFAULT NULL,
  `sample_code` VARCHAR(64) NOT NULL,
  `source_flag` VARCHAR(8) NOT NULL DEFAULT '-',
  `genus_code` VARCHAR(16) NOT NULL,
  `sheet_name` VARCHAR(64) NOT NULL,
  `serial_number` INT NOT NULL,
  `species_cn` VARCHAR(128) NOT NULL DEFAULT '',
  `species_latin` VARCHAR(128) NOT NULL DEFAULT '',
  `box_id` VARCHAR(64) NOT NULL,
  `position` VARCHAR(128) NOT NULL,
  `target_excel_row` INT NULL DEFAULT NULL,
  `is_gap_fill` TINYINT(1) NOT NULL DEFAULT 0,
  `storage_date` VARCHAR(32) NOT NULL DEFAULT '',
  `original_code` VARCHAR(128) NOT NULL DEFAULT '',
  `country` VARCHAR(128) NOT NULL DEFAULT '',
  `source` VARCHAR(255) NOT NULL DEFAULT '',
  `host` VARCHAR(128) NOT NULL DEFAULT '',
  `metadata_json` JSON NULL DEFAULT NULL,
  `local_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `remote_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `print_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `error_message` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bpbi_batch` (`batch_id`),
  KEY `idx_bpbi_record` (`record_id`),
  KEY `idx_bpbi_code` (`sample_code`),
  KEY `idx_bpbi_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌批量保藏明细表';

-- 10. 细菌样本-生信分析任务关联摘要表（使用 active_link_key VIRTUAL 唯一键避免软删除后重关联冲突）
CREATE TABLE IF NOT EXISTS `sample_analysis_links` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL,
  `sample_code` VARCHAR(64) NOT NULL DEFAULT '',
  `module` VARCHAR(64) NOT NULL COMMENT 'annotation / assembly / pan_genomics / sangon_16s',
  `task_id` VARCHAR(64) NOT NULL,
  `task_name` VARCHAR(255) NOT NULL DEFAULT '',
  `status` VARCHAR(32) NOT NULL DEFAULT '',
  `summary_json` JSON NULL DEFAULT NULL,
  `result_rel_path` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '仅存相对路径占位，禁止绝对盘符',
  `active_link_key` VARCHAR(200) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, CONCAT(`sample_id`, ':', `module`, ':', `task_id`), NULL)) VIRTUAL COMMENT '非删除态联合唯一键',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_bsal_active_link` (`active_link_key`),
  KEY `idx_bsal_sample` (`sample_id`, `module`),
  KEY `idx_bsal_task` (`module`, `task_id`),
  KEY `idx_bsal_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌样本关联分析任务摘要';

-- 11. 细菌附件索引表（仅存元数据、SHA256 与对象存储 storage_uri，严禁将本机盘符当作多端共享源）
CREATE TABLE IF NOT EXISTS `biobank_attachments` (
  `id` VARCHAR(64) NOT NULL,
  `entity_type` VARCHAR(32) NOT NULL COMMENT 'sample',
  `entity_id` VARCHAR(64) NOT NULL,
  `file_name` VARCHAR(255) NOT NULL,
  `file_ext` VARCHAR(32) NOT NULL DEFAULT '',
  `mime_type` VARCHAR(128) NOT NULL DEFAULT '',
  `size_bytes` BIGINT UNSIGNED NOT NULL DEFAULT 0,
  `sha256` CHAR(64) NOT NULL DEFAULT '',
  `relative_path` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '本地归档相对路径提示（不保证跨机存在）',
  `storage_uri` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '多端共享对象存储 URI（如 r2://biobank/att/...）',
  `notes` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bba_entity` (`entity_type`, `entity_id`),
  KEY `idx_bba_sha256` (`sha256`),
  KEY `idx_bba_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌附件索引元数据表';

-- 12. 云端双向同步审计日志表（TiDB 专有 AUTO_RANDOM 主键）
CREATE TABLE IF NOT EXISTS `cloud_sync_runs` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_RANDOM COMMENT 'TiDB 专有随机打散主键（标准 MySQL 8.0 不兼容）',
  `device_id` VARCHAR(64) NOT NULL COMMENT '发起端客户端 ID',
  `direction` VARCHAR(32) NOT NULL COMMENT 'push / pull / bidirectional / reconcile / docs_reconcile',
  `scope` VARCHAR(64) NOT NULL DEFAULT 'all' COMMENT 'samples / slots / sequences / batches / rules / all',
  `status` VARCHAR(32) NOT NULL COMMENT 'running / success / partial / failed',
  `pushed_count` INT NOT NULL DEFAULT 0,
  `pulled_count` INT NOT NULL DEFAULT 0,
  `conflict_count` INT NOT NULL DEFAULT 0,
  `cursor_before` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '同步起始游标 (<updated_at>|<pk>，兼容 64 位 UUID 主键)',
  `cursor_after` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '同步结束游标 (<updated_at>|<pk>)',
  `summary_json` JSON NULL DEFAULT NULL,
  `error_message` TEXT NULL,
  `started_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `finished_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_bcsr_device_time` (`device_id`, `started_at`),
  KEY `idx_bcsr_status` (`status`, `started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='细菌云库双向同步审计日志';
```

---

## 4. `biobank_viral` 云库完整 DDL 与索引说明（15 张表）

以下 DDL 面向 **`biobank` 集群（`TiDB v8.5.3 Serverless`）**，字符集 `utf8mb4` / `utf8mb4_unicode_ci`。`cloud_sync_runs` 使用 TiDB 专有 `AUTO_RANDOM` 主键，仅支持 TiDB 执行。

```sql
CREATE DATABASE IF NOT EXISTS `biobank_viral`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE `biobank_viral`;

-- 1. 云库 Schema 版本迁移记录表
CREATE TABLE IF NOT EXISTS `schema_migrations` (
  `version` VARCHAR(32) NOT NULL,
  `description` VARCHAR(255) NOT NULL,
  `checksum` VARCHAR(64) NOT NULL DEFAULT '',
  `applied_by` VARCHAR(128) NOT NULL DEFAULT '',
  `applied_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='云库结构版本基线表';

-- 2. 噬菌体属码规则与分表映射表
CREATE TABLE IF NOT EXISTS `viral_genus_rules` (
  `genus_code` VARCHAR(16) NOT NULL COMMENT '噬菌体属码，第3位通常为 P（如 SMPS、DCPE、HJBP）',
  `genus_cn` VARCHAR(128) NOT NULL,
  `genus_latin` VARCHAR(128) NOT NULL DEFAULT '',
  `sheet_name` VARCHAR(64) NOT NULL,
  `is_builtin` TINYINT(1) NOT NULL DEFAULT 1,
  `notes` VARCHAR(512) NOT NULL DEFAULT '',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`genus_code`),
  KEY `idx_vgr_sheet_name` (`sheet_name`),
  KEY `idx_vgr_sync_cursor` (`updated_at`, `genus_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体属码规则与共享表分页签映射';

-- 3. 物理冰箱拓扑表
CREATE TABLE IF NOT EXISTS `freezers` (
  `id` VARCHAR(64) NOT NULL,
  `name` VARCHAR(128) NOT NULL,
  `model` VARCHAR(128) NOT NULL DEFAULT '',
  `location` VARCHAR(255) NOT NULL DEFAULT '',
  `structure_json` JSON NOT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vf_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒云库物理冰箱拓扑定义';

-- 4. 噬菌体 / 病毒主台账表（补齐 host_strain_code 与 remote_record_id，active_sample_code 采用 VIRTUAL 生成列）
CREATE TABLE IF NOT EXISTS `viral_samples` (
  `id` VARCHAR(64) NOT NULL COMMENT '统一样本 UUID',
  `sample_code` VARCHAR(64) NOT NULL COMMENT '标准噬菌体编号，如 HJBVP0001 / SMPS0001',
  `active_sample_code` VARCHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, `sample_code`, NULL)) VIRTUAL COMMENT '非删除态唯一编号（VIRTUAL 避免冗余存储）',
  `code_source` VARCHAR(8) NOT NULL DEFAULT '-' COMMENT '来源标识: -/B/G/P/T',
  `code_category` VARCHAR(8) NOT NULL DEFAULT 'P' COMMENT '类别固定为 P (Phage/Viral)',
  `code_genus` VARCHAR(16) NOT NULL DEFAULT '',
  `code_species` VARCHAR(32) NOT NULL DEFAULT '',
  `code_serial` INT UNSIGNED NOT NULL DEFAULT 0,
  `code_passage` INT NULL DEFAULT NULL,
  `passage_label` VARCHAR(32) NOT NULL DEFAULT '',
  `name` VARCHAR(255) NOT NULL DEFAULT '',
  `phage_original_code` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '第7列 噬菌体原始编号（主显示号）',
  `original_code` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '第18列 原编号（其他来源需填）',
  `accession` VARCHAR(128) NOT NULL DEFAULT '',
  `species` VARCHAR(255) NOT NULL DEFAULT '',
  `species_cn` VARCHAR(128) NOT NULL DEFAULT '',
  `species_latin` VARCHAR(128) NOT NULL DEFAULT '',
  `sample_type` VARCHAR(32) NOT NULL DEFAULT 'Phage',
  `sequence_type` VARCHAR(32) NOT NULL DEFAULT '',
  `country` VARCHAR(128) NOT NULL DEFAULT '',
  `source` VARCHAR(255) NOT NULL DEFAULT '',
  `raw_origin` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '第6列 毒株来源 原文',
  `source_channel` VARCHAR(128) NOT NULL DEFAULT '',
  `host` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '显示用宿主名称',
  `initial_host_code` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '第8列 初始宿主菌编号',
  `optimal_host_code` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '第9列 最适宿主菌编号',
  `host_strain_code` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '当前正式关联的细菌标准编号（如 QDBA0153，与 host_strain_id 构成双键引用）',
  `host_strain_id` VARCHAR(64) NULL DEFAULT NULL COMMENT '跨库关联 biobank_bacterial.bacterial_samples.id',
  `collection_date` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第4列 入库时间原文',
  `storage_date` DATE NULL DEFAULT NULL COMMENT '结构化归一化入库日期 (YYYY-MM-DD)',
  `box_id` VARCHAR(64) NOT NULL DEFAULT '',
  `position` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '第3列 保存位置',
  `slot_start` SMALLINT UNSIGNED NULL DEFAULT NULL,
  `slot_end` SMALLINT UNSIGNED NULL DEFAULT NULL,
  `tube_count` TINYINT UNSIGNED NOT NULL DEFAULT 3,
  `tube_slots_json` JSON NULL DEFAULT NULL,
  `freezer_id` VARCHAR(64) NULL DEFAULT NULL,
  `shelf_id` VARCHAR(64) NULL DEFAULT NULL,
  `cabinet_id` VARCHAR(64) NULL DEFAULT NULL,
  `drawer_id` VARCHAR(64) NULL DEFAULT NULL,
  `physical_box_id` VARCHAR(64) NULL DEFAULT NULL,
  `growth_temp` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第10列 最适扩增温度',
  `max_titer` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第11列 最高扩增效价',
  `storage_titer` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第12列 入库效价',
  `optimal_medium` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '第13列 最适培养基条件',
  `lifestyle` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第14列 生活习性',
  `is_verified_flag` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第15列 是否验证',
  `is_sequenced_flag` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第16列 是否测序',
  `has_depolymerase_halo` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第17列 是否有解聚环',
  `is_base_formula` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '第18列 是否为基础方',
  `notes` TEXT NULL,
  `remote_record_id` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '腾讯文档稳定记录身份（优先行记录ID，缺省配合 sample_code 对账；row 仅作缓存）',
  `source_sheet` VARCHAR(64) NOT NULL DEFAULT '',
  `remote_sheet` VARCHAR(64) NOT NULL DEFAULT '',
  `remote_excel_row` INT NULL DEFAULT NULL COMMENT '腾讯文档 1-based 行号位置缓存',
  `remote_sync_json` JSON NULL DEFAULT NULL,
  `extra_meta_json` JSON NULL DEFAULT NULL,
  `added_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_by` VARCHAR(128) NOT NULL DEFAULT '',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_vs_active_sample_code` (`active_sample_code`),
  KEY `idx_vs_genus_serial` (`code_genus`, `code_serial`),
  KEY `idx_vs_box_slots` (`box_id`, `slot_start`, `slot_end`),
  KEY `idx_vs_phage_orig` (`phage_original_code`),
  KEY `idx_vs_optimal_host` (`optimal_host_code`),
  KEY `idx_vs_host_code` (`host_strain_code`),
  KEY `idx_vs_remote_rec` (`remote_record_id`),
  KEY `idx_vs_remote_row` (`remote_sheet`, `remote_excel_row`),
  KEY `idx_vs_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒/噬菌体云库主台账表';

-- 5. 病毒/噬菌体冻存孔位唯一占用表（一株三管写 3 行，数据库层硬阻断多端并发撞孔）
CREATE TABLE IF NOT EXISTS `sample_slot_occupancies` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL COMMENT '关联 viral_samples.id',
  `sample_code` VARCHAR(64) NOT NULL,
  `box_id` VARCHAR(64) NOT NULL COMMENT '逻辑冻存盒号，如 SMPS-AA',
  `slot_number` SMALLINT UNSIGNED NOT NULL COMMENT '盒内单个孔号 (1~100)',
  `active_slot_key` VARCHAR(96) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, CONCAT(`box_id`, '#', LPAD(`slot_number`, 3, '0')), NULL)) VIRTUAL COMMENT '非删除态盒孔唯一键（如 SMPS-AA#001）',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_vsso_active_slot` (`active_slot_key`),
  KEY `idx_vsso_sample` (`sample_id`),
  KEY `idx_vsso_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒/噬菌体冻存孔位逐孔唯一占用表（一株三管写3行）';

-- 6. 病毒/噬菌体基因组与序列正文表（<= 2 MiB 入正文，超大基因组仅存元数据与 storage_uri）
CREATE TABLE IF NOT EXISTS `viral_sequences` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL COMMENT '关联 viral_samples.id',
  `sample_code` VARCHAR(64) NOT NULL DEFAULT '',
  `seq_type` VARCHAR(32) NOT NULL DEFAULT 'Genome' COMMENT 'Genome / Contig / Marker',
  `title` VARCHAR(255) NOT NULL DEFAULT '',
  `sequence_text` LONGTEXT NULL DEFAULT NULL COMMENT '<= 2 MiB 常规噬菌体序列入正文；超大序列置 NULL 仅存元数据',
  `seq_len` INT UNSIGNED NOT NULL DEFAULT 0,
  `gc_content` DECIMAL(6,3) NULL DEFAULT NULL,
  `seq_sha256` CHAR(64) NOT NULL DEFAULT '',
  `storage_uri` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '共享对象存储 URI（如 r2://biobank/viral/...）',
  `metadata_json` JSON NULL DEFAULT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `added_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vseq_sample` (`sample_id`, `seq_type`),
  KEY `idx_vseq_sha256` (`seq_sha256`),
  KEY `idx_vseq_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体/病毒序列正文与元数据表';

-- 7. 噬菌体传代与效价批次表
CREATE TABLE IF NOT EXISTS `viral_sample_batches` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL,
  `batch_code` VARCHAR(64) NOT NULL,
  `passage_number` INT NOT NULL DEFAULT 1,
  `initial_titer` DOUBLE NULL DEFAULT NULL,
  `current_titer` DOUBLE NULL DEFAULT NULL,
  `titer_unit` VARCHAR(32) NOT NULL DEFAULT 'PFU/mL',
  `volume_ul` DOUBLE NULL DEFAULT NULL,
  `storage_temp` VARCHAR(32) NOT NULL DEFAULT '4℃',
  `measured_at` VARCHAR(32) NOT NULL DEFAULT '',
  `expires_at` VARCHAR(32) NOT NULL DEFAULT '',
  `notes` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vsb_sample` (`sample_id`, `passage_number`),
  KEY `idx_vsb_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体子代传代与效价批次表';

-- 8. 配型谱面板主表（对应 matching_panels）
CREATE TABLE IF NOT EXISTS `matching_panels` (
  `id` VARCHAR(64) NOT NULL,
  `name` VARCHAR(255) NOT NULL,
  `description` TEXT NULL,
  `assay_method` VARCHAR(32) NOT NULL DEFAULT 'spot' COMMENT 'spot / eop / liquid_od / double_layer',
  `default_metric` VARCHAR(64) NOT NULL DEFAULT 'lysis_score',
  `default_conditions_json` JSON NULL DEFAULT NULL,
  `connector_id` VARCHAR(64) NULL DEFAULT NULL,
  `last_synced_at` DATETIME(3) NULL DEFAULT NULL,
  `is_local_archived` TINYINT(1) NOT NULL DEFAULT 1,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vmp_name` (`name`),
  KEY `idx_vmp_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体-宿主配型实验面板表';

-- 9. 噬菌体-宿主裂解配型明细表（active_external_row_key 为 VIRTUAL；暂缓 host_name 与 assay_date_parsed 索引以省写入 RU）
CREATE TABLE IF NOT EXISTS `phage_host_assays` (
  `id` VARCHAR(64) NOT NULL,
  `panel_id` VARCHAR(64) NULL DEFAULT NULL COMMENT '关联 matching_panels.id',
  `phage_sample_id` VARCHAR(64) NOT NULL COMMENT '关联 viral_samples.id；外部样本为 ext:<名称>',
  `phage_code` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '冗余噬菌体标准编号，支撑按噬菌体号直接检索',
  `phage_name` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '噬菌体原编号/名称',
  `host_strain_id` VARCHAR(64) NULL DEFAULT NULL COMMENT '跨库关联 biobank_bacterial.bacterial_samples.id',
  `host_strain_code` VARCHAR(64) NOT NULL DEFAULT '' COMMENT '跨库逻辑键（细菌标准编号如 QDBA0153）',
  `host_name` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '宿主原编号/名称',
  `host_species` VARCHAR(255) NOT NULL DEFAULT '' COMMENT '宿主物种',
  `assay_type` VARCHAR(32) NOT NULL DEFAULT 'spot',
  `lysis_score` TINYINT NOT NULL DEFAULT 0 COMMENT '裂解评分 0~5',
  `spot_grade` VARCHAR(16) NOT NULL DEFAULT '' COMMENT 'CL / +++ / ++ / + / ± / -',
  `eop` DOUBLE NULL DEFAULT NULL,
  `plaque_diameter_mm` DOUBLE NULL DEFAULT NULL,
  `halo_diameter_mm` DOUBLE NULL DEFAULT NULL,
  `moi` DOUBLE NULL DEFAULT NULL,
  `replicate_index` SMALLINT UNSIGNED NOT NULL DEFAULT 1,
  `growth_inhibition_pct` DOUBLE NULL DEFAULT NULL,
  `auc_ratio` DOUBLE NULL DEFAULT NULL,
  `condition_json` JSON NULL DEFAULT NULL,
  `assay_date` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '原始实验日期文本',
  `assay_date_parsed` DATE NULL DEFAULT NULL COMMENT '结构化归一化测定日期 (YYYY-MM-DD)，暂未单独建索引',
  `operator` VARCHAR(64) NOT NULL DEFAULT '',
  `notes` TEXT NULL,
  `source_type` VARCHAR(32) NOT NULL DEFAULT 'manual' COMMENT 'manual / sheet_sync / liquid_import',
  `source_connector_id` VARCHAR(64) NULL DEFAULT NULL,
  `external_row_key` VARCHAR(255) NULL DEFAULT NULL COMMENT '幂等行键 {scope}::{phage}::{host}[::{rep}]',
  `active_external_row_key` VARCHAR(255) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL AND `external_row_key` IS NOT NULL AND `external_row_key` <> '', `external_row_key`, NULL)) VIRTUAL,
  `is_verified` TINYINT(1) NOT NULL DEFAULT 1,
  `synced_at` DATETIME(3) NULL DEFAULT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_vpha_active_ext_key` (`active_external_row_key`),
  KEY `idx_vpha_phage_host` (`phage_sample_id`, `host_strain_code`, `lysis_score`),
  KEY `idx_vpha_phage_code` (`phage_code`, `host_strain_code`),
  KEY `idx_vpha_host_strain` (`host_strain_id`, `lysis_score`),
  KEY `idx_vpha_host_code` (`host_strain_code`, `lysis_score`),
  KEY `idx_vpha_panel` (`panel_id`, `assay_type`),
  KEY `idx_vpha_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体-细菌宿主裂解配型明细表（后续如有云端按宿主名或日期直查需求再在线 ADD INDEX）';

-- 10. 液体动力学 OD 曲线大字段独立拆分表（整行 UTF-8 写入校验 < 4 MiB）
CREATE TABLE IF NOT EXISTS `phage_assay_curves` (
  `assay_id` VARCHAR(64) NOT NULL COMMENT '1:1 关联 phage_host_assays.id',
  `od_curve_json` MEDIUMTEXT NOT NULL COMMENT '时间序列 OD 数据 JSON（整行写入前校验 < 4 MiB）',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`assay_id`),
  KEY `idx_vpac_sync_cursor` (`updated_at`, `assay_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='噬菌体液体动力学生长曲线数据表';

-- 11. 病毒批量保藏批次主表
CREATE TABLE IF NOT EXISTS `preservation_batches` (
  `id` VARCHAR(64) NOT NULL,
  `device_id` VARCHAR(64) NOT NULL DEFAULT '',
  `connector_id` VARCHAR(64) NULL DEFAULT NULL,
  `source_module` VARCHAR(32) NOT NULL,
  `status` VARCHAR(32) NOT NULL,
  `total_items` INT NOT NULL DEFAULT 0,
  `synced_items` INT NOT NULL DEFAULT 0,
  `failed_items` INT NOT NULL DEFAULT 0,
  `print_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `remote_error` TEXT NULL,
  `tsv_by_sheet_json` MEDIUMTEXT NULL COMMENT '写入前须校验整行 UTF-8 字节数 < 4 MiB',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vpb_status_time` (`status`, `created_at`),
  KEY `idx_vpb_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒/噬菌体批量保藏批次主表';

-- 12. 病毒批量保藏批次明细表
CREATE TABLE IF NOT EXISTS `preservation_batch_items` (
  `id` VARCHAR(64) NOT NULL,
  `batch_id` VARCHAR(64) NOT NULL,
  `record_id` VARCHAR(64) NULL DEFAULT NULL,
  `sample_code` VARCHAR(64) NOT NULL,
  `source_flag` VARCHAR(8) NOT NULL DEFAULT '-',
  `genus_code` VARCHAR(16) NOT NULL,
  `sheet_name` VARCHAR(64) NOT NULL,
  `serial_number` INT NOT NULL,
  `species_cn` VARCHAR(128) NOT NULL DEFAULT '',
  `species_latin` VARCHAR(128) NOT NULL DEFAULT '',
  `box_id` VARCHAR(64) NOT NULL,
  `position` VARCHAR(128) NOT NULL,
  `target_excel_row` INT NULL DEFAULT NULL,
  `is_gap_fill` TINYINT(1) NOT NULL DEFAULT 0,
  `storage_date` VARCHAR(32) NOT NULL DEFAULT '',
  `original_code` VARCHAR(128) NOT NULL DEFAULT '',
  `country` VARCHAR(128) NOT NULL DEFAULT '',
  `source` VARCHAR(255) NOT NULL DEFAULT '',
  `host` VARCHAR(128) NOT NULL DEFAULT '',
  `metadata_json` JSON NULL DEFAULT NULL,
  `local_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `remote_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `print_status` VARCHAR(32) NOT NULL DEFAULT 'pending',
  `error_message` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vpbi_batch` (`batch_id`),
  KEY `idx_vpbi_record` (`record_id`),
  KEY `idx_vpbi_code` (`sample_code`),
  KEY `idx_vpbi_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒/噬菌体批量保藏明细表';

-- 13. 病毒/噬菌体样本-生信分析任务关联摘要表
CREATE TABLE IF NOT EXISTS `sample_analysis_links` (
  `id` VARCHAR(64) NOT NULL,
  `sample_id` VARCHAR(64) NOT NULL,
  `sample_code` VARCHAR(64) NOT NULL DEFAULT '',
  `module` VARCHAR(64) NOT NULL COMMENT 'annotation / assembly / phage_discovery / phage_structure',
  `task_id` VARCHAR(64) NOT NULL,
  `task_name` VARCHAR(255) NOT NULL DEFAULT '',
  `status` VARCHAR(32) NOT NULL DEFAULT '',
  `summary_json` JSON NULL DEFAULT NULL,
  `result_rel_path` VARCHAR(512) NOT NULL DEFAULT '',
  `active_link_key` VARCHAR(200) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL, CONCAT(`sample_id`, ':', `module`, ':', `task_id`), NULL)) VIRTUAL COMMENT '非删除态联合唯一键',
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_vsal_active_link` (`active_link_key`),
  KEY `idx_vsal_sample` (`sample_id`, `module`),
  KEY `idx_vsal_task` (`module`, `task_id`),
  KEY `idx_vsal_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒样本关联分析任务摘要';

-- 14. 病毒/配型附件元数据索引表
CREATE TABLE IF NOT EXISTS `biobank_attachments` (
  `id` VARCHAR(64) NOT NULL,
  `entity_type` VARCHAR(32) NOT NULL COMMENT 'sample / panel / assay',
  `entity_id` VARCHAR(64) NOT NULL,
  `file_name` VARCHAR(255) NOT NULL,
  `file_ext` VARCHAR(32) NOT NULL DEFAULT '',
  `mime_type` VARCHAR(128) NOT NULL DEFAULT '',
  `size_bytes` BIGINT UNSIGNED NOT NULL DEFAULT 0,
  `sha256` CHAR(64) NOT NULL DEFAULT '',
  `relative_path` VARCHAR(512) NOT NULL DEFAULT '',
  `storage_uri` VARCHAR(512) NOT NULL DEFAULT '' COMMENT '多端共享对象存储 URI（如 r2://biobank/att/...）',
  `notes` TEXT NULL,
  `sync_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `deleted_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vba_entity` (`entity_type`, `entity_id`),
  KEY `idx_vba_sha256` (`sha256`),
  KEY `idx_vba_sync_cursor` (`updated_at`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒与配型附件元数据索引表';

-- 15. 云端双向同步审计日志表（TiDB 专有 AUTO_RANDOM 主键）
CREATE TABLE IF NOT EXISTS `cloud_sync_runs` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_RANDOM COMMENT 'TiDB 专有随机打散主键（标准 MySQL 8.0 不兼容）',
  `device_id` VARCHAR(64) NOT NULL,
  `direction` VARCHAR(32) NOT NULL,
  `scope` VARCHAR(64) NOT NULL DEFAULT 'all',
  `status` VARCHAR(32) NOT NULL,
  `pushed_count` INT NOT NULL DEFAULT 0,
  `pulled_count` INT NOT NULL DEFAULT 0,
  `conflict_count` INT NOT NULL DEFAULT 0,
  `cursor_before` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '同步起始游标 (<updated_at>|<pk>，兼容 64 位 UUID 主键)',
  `cursor_after` VARCHAR(128) NOT NULL DEFAULT '' COMMENT '同步结束游标 (<updated_at>|<pk>)',
  `summary_json` JSON NULL DEFAULT NULL,
  `error_message` TEXT NULL,
  `started_at` DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `finished_at` DATETIME(3) NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_vcsr_device_time` (`device_id`, `started_at`),
  KEY `idx_vcsr_status` (`status`, `started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='病毒云库双向同步审计日志';
```

---

## 5. Phase 2 同步引擎硬契约与连接规范

### 5.1 核心查询场景与强制生成列命中写法

| 业务场景 | 目标表 | 命中索引 | 设计收益与强制查询写法 |
|---|---|---|---|
| 按属分配下一流水号（空缺补号 + 顺延） | `bacterial_samples` / `viral_samples` | `idx_*_genus_serial (code_genus, code_serial)` | 覆盖属内所有流水号排序扫描 |
| 多端入盒孔位硬防撞校验 | `sample_slot_occupancies` | `uk_*sso_active_slot (active_slot_key)` | 必须写 `WHERE active_slot_key = ?`（一株三管写 3 行，1062 硬阻断撞孔） |
| 菌株编号全局查重与软删复用 | `bacterial_samples` / `viral_samples` | `uk_*_active_sample_code (active_sample_code)` | 必须写 `WHERE active_sample_code = ?` 才命中生成列 `Point_Get` |
| 按噬菌体标准号/UUID 查配型与矩阵 | `phage_host_assays` | `idx_vpha_phage_code`、`idx_vpha_phage_host` | 覆盖标准号检索与双向矩阵聚合 |
| 按宿主菌反查可裂解噬菌体 | `phage_host_assays`、`viral_samples` | `idx_vpha_host_code`、`idx_vs_host_code` | 同集群支持两库联合巡检与关联查询 |
| 配型与生信关联幂等去重 | `phage_host_assays`、`sample_analysis_links` | `uk_vpha_active_ext_key`、`uk_*sal_active_link` | 必须直接查询生成列 `active_external_row_key` / `active_link_key` |
| 腾讯文档稳定性身份与位置缓存对账 | `bacterial_samples` / `viral_samples` | `idx_*_remote_rec (remote_record_id)`、`idx_*_remote_row` | 优先按 `remote_record_id` 或 `sample_code` 锚定，`remote_excel_row` 仅作缓存 |
| 多端增量游标拉取 | 全同步表 | `idx_*_sync_cursor (updated_at, <pk>)` | 拉取前取服务端时间上界，本地事务提交后再推进游标 |

### 5.2 Phase 2 同步引擎 5 项硬契约与连接参数

1. **连接安全参数（SSLContext + UTC 时区 + 分段连接复用）**：
   - 使用标准库 `ssl.create_default_context(cafile=certifi.where())` 传给 `PyMySQL` `ssl` 参数，并设 `init_command="SET time_zone = '+00:00'"`。
   - 连接池默认 `pool_size=3`、`max_overflow=5`、`pool_recycle=270`、`pool_pre_ping=True`。
   - **分段复用与短事务**：避免单大事务超 30 分钟限制与全量回滚，也避免单连接长期持有没有释放导致 `pool_recycle=270` 失效——同步循环按 **每 10~20 批或累计耗时达 180 秒** 主动退出外层 `with engine.connect() as conn:` 归还并重借连接；内层每 100~200 行（序列大表 20~50 条/批）通过 `with conn.begin():` 独立提交短事务。
2. **契约 1 — 本地 SQLite 持久化 Outbox、变更折叠与孔位级联软删**：
   - 新增本地 SQLite 表 `sync_outbox(change_id, db_target, table_name, entity_id, operation, base_sync_version, payload_hash, status, created_at)`。
   - 任何本地业务增删改与写 `sync_outbox` **必须在同一个 SQLite 事务内原子提交**；云端拉回落库的数据不写 `sync_outbox`，从根源上杜绝断电漏推与多端同步乒乓。
   - **同记录变更折叠**：离线期间同一记录连续编辑多次产生多条待推条目时，推送前按 `(table_name, entity_id)` 折叠为 1 次推送——取最早未推记录的 `base_sync_version` 作乐观锁基准、取本地当前最新行状态作 payload，节省 RU 并跳过无用中间态。
   - **样本与孔位同事务级联软删**：软删除样本或执行移盒修改位置时，必须在同一本地事务及同一云端短事务内将旧 `sample_slot_occupancies` 行置为 `deleted_at = CURRENT_TIMESTAMP(3)`，杜绝孔位永久悬挂锁定。
3. **契约 2 — 原子乐观锁写入、1062 冲突甄别与派生表 UUIDv5 防碰撞规则**：
   - 预检 `SELECT` 仅用于批前预分类；最终更新**必须执行原子乐观锁条件写**：
     ```sql
     UPDATE bacterial_samples
     SET ..., sync_version = sync_version + 1, updated_at = CURRENT_TIMESTAMP(3)
     WHERE id = :id AND sync_version = :base_sync_version;
     ```
     严格校验 `rowcount == 1`；若 `rowcount == 0` 直接判定为并发修改冲突，转入冲突队列并记入 `cloud_sync_runs.conflict_count`。
   - 新增写入捕获 `IntegrityError (1062)` 时，立刻回查云端冲突键记录：若业务特征与本地幂等凭证一致则视为幂等重试收敛，若属不同设备生成的同编号或同孔记录（如异端撞号/撞孔）则拦截进冲突表，绝不静默覆盖。
   - **派生表确定性 UUIDv5 与复活更新约定（防主键 1062 碰撞与历史误覆盖）**：
     - `sample_slot_occupancies`：**必须按 `(sample_id, box_id, slot_number)` 三元组生成 UUIDv5**（严禁仅按 `(box_id, slot_number)` 生成！否则菌株 A 软删释放孔位后，新菌株 B 复用同孔会算出相同 `id` 导致撞 PK 1062 或误覆写 A 的归档行）。
     - `phage_host_assays`（带 `external_row_key` 时）与 `sample_analysis_links`（按 `(sample_id, module, task_id)`）：按上述业务唯一键生成确定性 UUIDv5 时，必须遵循**“软删后重新关联/重导入执行复活更新”**：检测到原 `id` 已存在但 `deleted_at IS NOT NULL` 时，不新建行，而是直接按 `id` 执行复活 `UPDATE ... SET deleted_at = NULL, sync_version = sync_version + 1, updated_at = CURRENT_TIMESTAMP(3)`。
4. **契约 3 — 服务端上界闭合区间游标推进 + 每日全量哈希对账**：
   - TiDB Cloud Starter 无 Changefeed（CDC），单事务最长 30 分钟，单纯 60 秒回溯无法从数学上保证极罕见延迟提交绝对不漏数。
   - 每次拉取前先执行 `SELECT CURRENT_TIMESTAMP(3)` 获取本轮读取上界 `upper_bound_ts`：
     - **首次全量**：`WHERE updated_at <= :upper_bound_ts ORDER BY updated_at ASC, <pk> ASC LIMIT 200`；
     - **增量第 1 页**：`WHERE updated_at >= DATE_SUB(:last_cursor_ts, INTERVAL 60 SECOND) AND updated_at <= :upper_bound_ts ORDER BY updated_at ASC, <pk> ASC LIMIT 200`；
     - **第 2..N 页**：严格使用 `(updated_at, <pk>) > (:page_last_ts, :page_last_pk) AND updated_at <= :upper_bound_ts ORDER BY updated_at ASC, <pk> ASC LIMIT 200`，避免翻页期间新写入引起页漂移。
   - 整表本轮拉取全部落入本地 SQLite 事务后，将本地游标 `(device_id, db_target, table_name)` 推进至本轮实际拉取到的最后时间戳（若本轮无新增行，则推进至 `upper_bound_ts`，下轮 60 秒回溯依然安全）。
   - 同步引擎内置**每日一次低频全量哈希对账任务**：按表比对云端与本地的 `COUNT(*)` 及关键列/版本号摘要哈希，一旦发现偏差自动触发定点补拉自愈。
5. **契约 4 — 整行 UTF-8 实际字节数闸门与多主键表登记**：
   - 同步引擎写入前统一计算整行（所有文本列 + 所有 JSON 列）的 UTF-8 实际字节数，强制校验 **`< 4 MiB`**；序列正文 `<= 2 MiB` 才入正文，超限自动仅写元数据 + `storage_uri`。
   - 元数据注册表显式登记 3 张非 `id` 主键同步表：`bacterial_genus_rules.genus_code`、`viral_genus_rules.genus_code`、`phage_assay_curves.assay_id`。
6. **契约 5 — 离线编号与孔位分配纪律**：
   - 联网状态下优先向云端 `bacterial_samples` / `viral_samples` 与 `sample_slot_occupancies` 原子申请正式流水号和孔位；
   - 离线状态下不尝试猜测全局连续流水号，统一生成 `TMP-<设备短码>-<序号>` 临时编号，待联网推送时再由统一规则转正或弹窗人工确认。

---

## 6. 容灾备份、外置存储与双库一致性巡检

### 6.1 独立异地备份闭环（弥补 Starter 1 天保留且无 PITR 的短板）

- TiDB Cloud Starter 免费档自动备份仅保留 **1 天且不支持 PITR 任意时间点恢复**。上线前必须部署独立每日逻辑备份脚本：
  1. 每日定时对 `biobank` 集群内 `biobank_bacterial` 与 `biobank_viral` 在**统一时间点先后逻辑导出**（压缩归档 + `.sha256` 校验文件）；
  2. 同步保存双份副本：实验室本地 NAS + 独立于 TiDB 的云端对象存储（如 Cloudflare R2 / 阿里云 OSS），**至少保留 30 天滚动快照**；
  3. 每月定期做一次备份压缩包回放至临时库核验可读性与巡检脚本。

### 6.2 同集群双库联合一致性巡检 SQL（目标指标持续为 `0`）

```sql
-- 1. 有效编号重复数（目标 = 0）
SELECT active_sample_code, COUNT(*) AS cnt FROM biobank_bacterial.bacterial_samples
WHERE active_sample_code IS NOT NULL GROUP BY active_sample_code HAVING cnt > 1;
SELECT active_sample_code, COUNT(*) AS cnt FROM biobank_viral.viral_samples
WHERE active_sample_code IS NOT NULL GROUP BY active_sample_code HAVING cnt > 1;

-- 2. 有效冻存孔位重复数（目标 = 0）
SELECT active_slot_key, COUNT(*) AS cnt FROM biobank_bacterial.sample_slot_occupancies
WHERE active_slot_key IS NOT NULL GROUP BY active_slot_key HAVING cnt > 1;
SELECT active_slot_key, COUNT(*) AS cnt FROM biobank_viral.sample_slot_occupancies
WHERE active_slot_key IS NOT NULL GROUP BY active_slot_key HAVING cnt > 1;

-- 3. 同集群跨库检查：非外部宿主配型孤儿引用数（目标 = 0）
SELECT a.id, a.phage_code, a.host_strain_code
FROM biobank_viral.phage_host_assays a
LEFT JOIN biobank_bacterial.bacterial_samples b
  ON b.active_sample_code = a.host_strain_code
WHERE a.deleted_at IS NULL
  AND a.host_strain_code <> ''
  AND a.host_strain_code NOT LIKE 'ext:%'
  AND b.id IS NULL;

-- 4. 噬菌体主表正式宿主孤儿引用数（目标 = 0）
SELECT v.id, v.sample_code, v.host_strain_code
FROM biobank_viral.viral_samples v
LEFT JOIN biobank_bacterial.bacterial_samples b
  ON b.active_sample_code = v.host_strain_code
WHERE v.deleted_at IS NULL
  AND v.host_strain_code <> ''
  AND b.id IS NULL;

-- 5. 悬挂孔位检查：孔位仍有效，但对应样本已软删除（两库均目标 = 0）
SELECT o.id, o.sample_id, o.active_slot_key
FROM biobank_bacterial.sample_slot_occupancies o
LEFT JOIN biobank_bacterial.bacterial_samples s
  ON s.id = o.sample_id AND s.deleted_at IS NULL
WHERE o.deleted_at IS NULL AND s.id IS NULL;

SELECT o.id, o.sample_id, o.active_slot_key
FROM biobank_viral.sample_slot_occupancies o
LEFT JOIN biobank_viral.viral_samples s
  ON s.id = o.sample_id AND s.deleted_at IS NULL
WHERE o.deleted_at IS NULL AND s.id IS NULL;
```

### 6.3 共享外置存储规范

- 禁止将 Windows/Linux 本机绝对盘符或私人目录同步至云端 `storage_uri`；
- 多台电脑需共享访问的细菌 WGS 序列、电镜照片与测序原始报告统一上传至团队对象存储（推荐 Cloudflare R2 / OSS / 内网 MinIO），云库仅存规范 URI（如 `r2://biobank/wgs/QDBA0153.fasta.gz`）配合 `sha256` 与 `size_bytes`，下载后由客户端按 `sha256` 校验落盘。

---

## 7. 整合版分阶段实施路线（Phase 0 – Phase 3C）与强制验收门禁

| 阶段 | 核心交付物 | 强制验收标准（DoD / 门禁） | 灰度与回滚防线 |
|---|---|---|---|
| **Phase 0：环境预检与安全基线** | `biobank` 单集群与双空库、连接冒烟核验、最小权限应用 DB 账号、独立备份导出脚本 | 实测通过 `SSLContext` + UTC + `AUTO_RANDOM` + `VIRTUAL` 唯一索引 `Point_Get` + 变量核验；完成首次导出与恢复演练 | 密钥严格留在本地 `.cloud_db_secrets.json`，不入库、不入 Git |
| **Phase 1：云库初始化与自检** | `cloud_db_migrator.py`（支持 `dry-run`、checksum、`schema diff`、幂等续跑）+ `schema_migrations` | **T12**：重复执行无破坏；`viral_samples.host_strain_code`、`remote_record_id` 与 `sample_slot_occupancies` 就位；`EXPLAIN` 验证 `active_sample_code` 与 `LPAD` 生成列 `active_slot_key` 均走 `Point_Get` | DDL 只做向后兼容演进，禁止无备份 `DROP` |
| **Phase 2A：本地→云单向影子推送** | 本地 SQLite `sync_outbox`、同步元数据注册表（含 3 张非 `id` 主键表）、分段连接原子推送器、整行 UTF-8 字节闸门 | **T01** 双端撞号拦截；**T02** 原子乐观锁捕获并发修改；**T05** 重复推送幂等；**T06** 软删复用编号；**T07** 防撞孔；**T10** 整行超 4 MiB / 序列超 2 MiB 拦截 | 单台测试电脑灰度；提供全局同步总开关 |
| **Phase 2B：云→本地只读拉取** | 服务端上界游标拉取器（首次全量 / 60s 回溯 / 第 2 页严格复合键翻页）、无 `sync_outbox` 回声落库 | **T04** 断网/强杀进程断点续传；软删除墓碑正确传播；拉取后 **0 乒乓回推** | 本地先只读影子库验证，确认无误再切生产 `strain.db` |
| **Phase 2C：双向闭环与故障注入** | 冲突查看与人工处置 UI、每日全量哈希对账任务、双库联合恢复演练 | **T03** 模拟延迟提交超 60s 后由哈希对账找回（0 永久漏数）；**T09** 外置基因组下载 SHA256 一致；**T11** 恢复后双库一致性巡检全 `0` | 支持一键切换云端“只读模式”；冲突只落审计表不静默覆盖 |
| **Phase 3A：腾讯文档只读对账** | 腾讯文档读取器与差异报告生成器（`remote_record_id` / `sample_code` 锚定） | **T08** 人工插行、删行、排序、改表头后仍准确匹配原记录；矩阵由 `phage_host_assays` 实时聚合 | 纯只读，零写入风险 |
| **Phase 3B：腾讯文档受控回写** | 幂等回写器、限流指数退避、失败重试队列、行号漂移前置校验 | 回写前校验目标行身份，漂移即中止并报人工确认；失败批次可重放 | 默认先输出差异预览，人工确认后回写 |
| **Phase 3C：全链路观测与调优** | 轻量监控看板（`biobank` RU / 存储水位、设备最后同步时间、未决冲突数、告警） | 完整性巡检指标持续为 `0`；按线上真实慢查询在线 `ADD INDEX` | 保留三端可随时解耦回退到本地 SQLite 独立运行的能力 |
