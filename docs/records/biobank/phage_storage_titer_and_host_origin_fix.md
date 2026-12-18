# 噬菌体入库效价独立列、云库扩展及宿主来源串填修复留档

## 1. 背景与核查结论
1. **效价列排查**：既有腾讯文档《噬菌体入库表》（18 列）仅设 K 列 `最高扩增效价`，无独立「入库效价 / 登记效价」列；系统内同步映射、批量保藏写回与标签打印将 `titer` 与 `maxTiter` 混写至同一列。数值本身未写反，需拆分独立字段并保留两者各自语义。
2. **宿主与毒株来源串填问题**：`strain_sheet_normalizer.py` 的 `_extract_origin_and_host_semantics()` 在来源为空时会将宿主字段兜底写入 `records.source`，导致 `QDPA` 分表空毒株来源被初始宿主菌编号（如 `QB27`）污染；前端 `getPhageOptimalHost()` 在 `optimalHostCode` 为空时兜底读 `hostStrain / record.host`，将初始宿主重复显示在「最适宿主菌」列。
3. **云数据库支持**：TiDB Cloud `biobank_viral.viral_samples` 原已支持 18 列结构化字段及 `extra_meta_json` 兜底，但缺少独立的 `storage_titer` 结构化列；反向拉回 `_sync_sample_meta()` 未显式回写云端结构化效价/温度/培养基列。

## 2. 主要实现变更
1. **后端同步、保藏写回与标签打印**：
   - [strain_sheet_normalizer.py](../../../src/backend/services/biobank/strain_sheet_normalizer.py)：新增 `storageTiter`（别名 `入库效价`/`登记效价`/`保藏效价`/`storageTiter`/`stockTiter`/`entryTiter`）独立映射与指纹纳管；噬菌体行调用 `_extract_origin_and_host_semantics(..., fallback_host_to_source=False)` 阻断宿主菌编号污染 `records.source` 与 `hostSample`。
   - [preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py)：`STANDARD_PHAGE_PRESERVATION_HEADERS` 升级为 19 列（在 K 列 `最高扩增效价` 右侧新增 L 列 `入库效价`）；`build_standard_row_values` 与 `build_label_print_payload` 拆分 `max_titer` 与 `storage_titer`，且仅填初始宿主时不再自动覆写最适宿主列。
   - [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)：补齐 `storage_titer` / `storageTiter` 持久化、历史批次标签缺项检测/补填与远端单字段更新本地同步。
   - [remote_sheet_writer.py](../../../src/backend/services/biobank/remote_sheet_writer.py)：更新字段映射将 `titer`/`storage_titer`/`入库效价` 独立映射至 `入库效价` 列；新增幂等远端结构升级方法 `insert_phage_storage_titer_column()`，支持在 `最高扩增效价` 右侧插列并可选复制原列非空值。
   - [biobank_adapter.py](../../../src/backend/services/biobank/label_print/biobank_adapter.py)：冻存管标签 `{titer}` 优先取 `storage_titer` / `storageTiter`，为空时兼容回退 `max_titer` / `maxTiter` / `titer` / `potency`。
2. **TiDB Cloud `biobank_viral` 扩展与迁移**：
   - [schema_registry.py](../../../src/backend/services/cloud_db/schema_registry.py)、[cloud_database_schema_and_indexes.md](../../specs/cloud_database_schema_and_indexes.md)：`viral_samples` 新增 `storage_titer VARCHAR(64) NOT NULL DEFAULT '' COMMENT '第12列 入库效价'`，登记 `required_columns` 与 `column_migrations`（已对线上 `biobank_viral` 完成幂等 `ALTER TABLE` 迁移，`schema_ready=true`）。
   - [row_mapper.py](../../../src/backend/services/cloud_db/row_mapper.py) 与 [local_applier.py](../../../src/backend/services/cloud_db/local_applier.py)：补齐 `storage_titer` 推送映射及 `max_titer`/`storage_titer`/`growth_temp`/`optimal_medium`/`lifestyle`/`has_depolymerase_halo`/`is_base_formula` 反向拉回显式同步。
3. **前端台账、表单、保藏工作台、批量导入与双语词条**：
   - [zh_CN/metadata.json](../../../src/resources/locales/zh_CN/metadata.json) 与 [en_US/metadata.json](../../../src/resources/locales/en_US/metadata.json)：对称新增 `metadata.storageTiter`。
   - [ledgerColumns.ts](../../../src/web-next/src/components/strain/list/ledgerColumns.ts) 与 [StrainListTable.vue](../../../src/web-next/src/components/strain/list/StrainListTable.vue)：噬菌体台账在「最高效价」右侧新增「入库效价」独立列并拆分取值函数；修复 `getPhageOptimalHost()` 仅有初始宿主时不再重复显示。
   - [PhageForm.vue](../../../src/web-next/src/components/strain/forms/PhageForm.vue) 与 [useSampleDetail.ts](../../../src/web-next/src/components/strain/detail/useSampleDetail.ts)：明确区分「入库效价 (`storageTiter`)」与「最高扩增效价 (`maxTiter`)」，兼容旧 `titer`/`potency` 读取。
   - [PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)、[usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[biobankPreservation.ts](../../../src/web-next/src/bridge/domains/biobankPreservation.ts)、[types.ts](../../../src/web-next/src/stores/strain/types.ts)、[actions-records.ts](../../../src/web-next/src/stores/strain/actions-records.ts)、[ImportTemplateManager.ts](../../../src/web-next/src/modules/BioSpatial-Coordinator/core/ImportTemplateManager.ts)、[useBatchImport.ts](../../../src/web-next/src/components/strain/useBatchImport.ts)、[recordMapper.ts](../../../src/web-next/src/views/Strain/modules/labelPrint/engine/recordMapper.ts)、[LabelPrintQuickModal.vue](../../../src/web-next/src/components/strain/LabelPrintQuickModal.vue)：全链路补齐 `storage_titer` / `storageTiter` 支持。

## 3. 验证记录
- 后端单测：`test_biobank_connectors_and_plugins.py`、`test_biobank_preservation_workflow.py`、`test_biobank_label_print.py`、`test_tencent_docs_sheet_db.py`（102 passed），`tests/test_cloud_db_*.py -m offline`（139 passed），`test_repo_hygiene.py`、`test_biobank_online_sync_and_scheduler.py`。
- 静态与构建：`ruff check` 0 错误、`pyright -p pyrightconfig.ci.json` 0 错误、前端 Vitest（21 files / 174 passed）、`npm run lint`、`npm run build`。
- 线上云库迁移：`apply_migrations("viral")` 已为 `biobank_viral.viral_samples` 完成 `ALTER TABLE ADD COLUMN storage_titer`，`schema_ready=true`。
- 腾讯文档在线插列与三端校准：已对《噬菌体入库表》4 张业务分表（`HJPV`、`QDPA`、`SMPS`、`YBPB`）在 K 列 `最高扩增效价` 右侧插入 L 列 `入库效价` 并复制原非空值（`HJPV` 11 行、`QDPA` 26 行、`SMPS` 1 行、`YBPB` 0 行），跨会话导出复核 0 差异；完成本地全量同步（124 条噬菌体 `has_maxTiter=35`、`has_storageTiter=35`、`source==host=0`）并全量推送至 TiDB Cloud `biobank_viral`（`viral_samples` 124 条 0 冲突 0 失败）。
