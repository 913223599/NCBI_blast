# 菌株 / 噬菌体分离式台账与入库及标签打印全链路适配记录

## 1. 背景与梳理结论
针对「菌株与噬菌体共用台账导致列定义和筛选混杂」以及「核查噬菌体和菌株能否顺利入库并打印标签」的需求，本轮对前后端全链路开展了系统梳理，识别并修复了以下阻塞问题：

1. **台账展示混合与类型枚举不统一**：
   - 原 `CatalogModule` 未区分细菌与噬菌体台账，导致噬菌体专属字段（噬菌体原编号、初始宿主菌、最适宿主菌、最高效价、生活史、解聚环、基础方）无法在列表主表直接展示；
   - `records.sample_type` 在部分路径下存在 `phage` / `bacteria` 小写与中文混存，导致前端严格全等筛选漏数或无法加载 `PhageForm`。
2. **在线表格合并导入误判**：
   - 多表合并时因同时包含细菌表与噬菌体表头，全表共用的 `headers_are_phage` 标志会将后续无显式 `sample_type` 列的细菌行误判为 `Phage`；
   - 合并表头中同名语义多列（如 `菌株来源` 与 `毒株来源`，`最适培养温度` 与 `最适扩增温度`）只取首个列下标，导致噬菌体行的来源与扩增温度丢失。
3. **批量保藏、批量导入与快捷导入中的噬菌体断点**：
   - `GenusCodeSuggestRequest` / `suggest_genus_rule` 未透传 `category="P"`，且未知属噬菌体会静默回退到细菌杂菌 `ZJ`；
   - `validate_preservation_required_fields` 强制要求细菌 4 项必填，不识别噬菌体原编号及宿主菌编号字段，阻断纯噬菌体条目提交；
   - `_link_sequences_after_commit` 对附带序列硬编码 `seq_type="16S"`，使噬菌体基因组未标记为 `WGS`；
   - `_apply_remote_field_updates_locally` 缺失全部 10 个噬菌体表头列的本地同步分支；
   - 双文档场景下 `_resolve_strain_connector` 与删除路由未按 `sample_type` 优选细菌/噬菌体连接器；
   - `ImportTemplateManager` 与 `useBatchImport` 缺失实验室噬菌体 7 个专属列，且无物理冰箱时无法执行逻辑批量导入。
4. **标签打印噬菌体缺口**：
   - 缺少 30x15mm 噬菌体冻存管内置模板，`preservation_payload_to_label_records` 与 `strain_records_to_label_records`（前后端）未提取宿主菌与效价字段，`build_records_from_strain_ids` 未查询 `host` 列；
   - 纯英文噬菌体名会渲染出两行重复文本，未知或空值可选占位符 `{host}` 会直接残留花括号字面量。

## 2. 主要实现变更
1. **后端同步、保藏与打印适配**：
   - [strain_sheet_normalizer.py](file:///f:/NCBI%20blast/src/backend/services/biobank/strain_sheet_normalizer.py)：补全 6 个对称噬菌体属码规则；新增 `_resolve_col_indices_multi()` 与 `_first_nonempty_cell()` 修复多表同名语义多列丢值；修复 `_infer_row_sample_type()` 混合工作簿误判。
   - [preservation_allocator.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_allocator.py)、[preservation_service.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_service.py)、[biobank_preservation.py](file:///f:/NCBI%20blast/src/backend/routes/biobank_preservation.py) 与 [remote_sheet_writer.py](file:///f:/NCBI%20blast/src/backend/services/biobank/remote_sheet_writer.py)：支持 `category="P"` 属码推导、未知噬菌体不落 `ZJ`、噬菌体 3 项必填校验、双文档按 `sample_type` 分流、序列关联 `WGS`、远端修改同步噬菌体字段及 3 列 `编码汇总` 表适配。
   - [matching_store.py](file:///f:/NCBI%20blast/src/backend/services/biobank/matching_store.py) 与 [strains.py](file:///f:/NCBI%20blast/src/backend/routes/strains.py)：统一将 `sample_type` 归一化为 PascalCase 规范值。
   - [templates.py](file:///f:/NCBI%20blast/src/backend/services/biobank/label_print/templates.py)、[service.py](file:///f:/NCBI%20blast/src/backend/services/biobank/label_print/service.py) 与 [biobank_adapter.py](file:///f:/NCBI%20blast/src/backend/services/biobank/label_print/biobank_adapter.py)：新增内置模板 `phage_cryovial_2ml_dm`、实现占位符空值消隐、SQL 补查 `host` 列、修复纯英文物种名双行重复、全量映射噬菌体宿主与效价数据。
2. **前端分离式台账与 5 大入库渠道打通**：
   - 新增工具模块 [sampleTypeUtils.ts](file:///f:/NCBI%20blast/src/web-next/src/stores/strain/sampleTypeUtils.ts) 与列配置 [ledgerColumns.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/ledgerColumns.ts)，并在 Store 同步/筛选/详情/侧边栏/统计中统一归一化处理。
   - 扩充工作台为 8 张卡片（[StrainView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/StrainView.vue)、[router/index.ts](file:///f:/NCBI%20blast/src/web-next/src/router/index.ts)、[zh_CN/strain.json](file:///f:/NCBI%20blast/src/resources/locales/zh_CN/strain.json)、[en_US/strain.json](file:///f:/NCBI%20blast/src/resources/locales/en_US/strain.json)），在 [CatalogModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/CatalogModule.vue)、[StrainListContainer.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListContainer.vue)、[StrainListTable.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListTable.vue) 及 [StrainListAdvancedSearch.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListAdvancedSearch.vue) 中提供 `菌株台账 | 噬菌体台账 | 全部/其他样本` 实时切换、专属字段列渲染及单行快捷打印。
   - 批量保藏工作台（[usePreservationWorkbench.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)、[PreservationWorkbenchModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)）、快速入库（[SampleEntryDialog.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/SampleEntryDialog.vue)）、批量导入（[ImportTemplateManager.ts](file:///f:/NCBI%20blast/src/web-next/src/modules/BioSpatial-Coordinator/core/ImportTemplateManager.ts)、[useBatchImport.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/useBatchImport.ts)、[BatchImportDialog.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/BatchImportDialog.vue)）、文本/文件/NCBI 导入（[StrainImportPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/StrainImportPanel.vue)）以及标签打印映射与弹窗（[recordMapper.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/labelPrint/engine/recordMapper.ts)、[canvasRenderer.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/labelPrint/engine/canvasRenderer.ts)、[LabelPrintQuickModal.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/LabelPrintQuickModal.vue)）全部实现菌株/噬菌体双轨打通与自动模板推荐。

## 3. 验证清单
- 后端新增离线测试（混合合并表、噬菌体批量保藏全链路、噬菌体标签打印模板与占位符）与全量 Biobank/安全/卫生测试；
- 前端新增 [catalogSplitLedger.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/catalogSplitLedger.test.ts) 并扩充 [strainHubRouting.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/strainHubRouting.test.ts)、[preservationWorkbench.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/preservationWorkbench.test.ts)、[labelPrintModule.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/labelPrintModule.test.ts)；
- 全栈静态检查（`ruff`、`pyright`、`lint:electron`、`vue-tsc`、`eslint`）及产物构建全部通过。
