# 菌毒种库保藏一致性加固与噬菌体-菌株双向裂解关联研发记录（v2.7.4 - v2.7.5）

- **日期**：2026-12-04
- **版本范围**：`v2.7.4`（commit `6ebaa39`）与 `v2.7.5`
- **核心模块**：
  - 后端：[freezer_binding.py](../../../src/backend/services/biobank/freezer_binding.py)、[preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py)、[preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)、[biobank_preservation.py](../../../src/backend/routes/biobank_preservation.py)、[matching_store.py](../../../src/backend/services/biobank/matching_store.py)、[biobank_matching.py](../../../src/backend/routes/biobank_matching.py)
  - 前端：[OperationOverlay.vue](../../../src/web-next/src/components/common/OperationOverlay.vue)、[titerFormat.ts](../../../src/web-next/src/utils/titerFormat.ts)、[lysisGrading.ts](../../../src/web-next/src/utils/lysisGrading.ts)、[LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue)、[biobankMatching.ts](../../../src/web-next/src/bridge/domains/biobankMatching.ts)、[SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue)、[SampleEntryDialog.vue](../../../src/web-next/src/components/strain/SampleEntryDialog.vue)、[StrainListTable.vue](../../../src/web-next/src/components/strain/list/StrainListTable.vue)、[PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)

---

## 1. v2.7.4 保藏一致性与交互反馈加固（commit `6ebaa39`）

1. **冰箱孔位陈旧占用自校准**
   - 在 [freezer_binding.py](../../../src/backend/services/biobank/freezer_binding.py) 新增 `build_record_slot_occupancy()` 与 `reconcile_freezer_occupancy()`，并在 [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py) 保藏预检与提交前自动执行。
   - 以 `records` 表为事实源，清理已删除记录的孤儿占用、已迁出物理盒或已更换孔位的陈旧缓存；无 `sampleId` 的手工历史占位予以保留，防止误清。
2. **历史保藏批次保留上限（5 条）**
   - 定义 `MAX_PRESERVATION_BATCHES = 5`（前端对称常量 `PRESERVATION_BATCH_HISTORY_LIMIT = 5`）；新批次落盘后经 `_prune_preservation_batches_with_conn()` 自动覆盖清理更早的批次及明细，避免历史表无限增长，并在工作台历史页签补充留档提示。
3. **默认字段去猜测化**
   - [preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py) 与 [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py) 中，「是否验证」与「是否测序」不再默认填「是/否」，仅保留显式录入值（存在真实序列时「是否测序」仍自动推导为「是」）。
4. **效价科学计数法统一展示**
   - 新增 [titerFormat.ts](../../../src/web-next/src/utils/titerFormat.ts)（`formatTiterScientific`），绝对值达到 `10000` 及以上且可解析为数值的效价统一格式化为 `8.8E+9` 形式，应用于台账列（`ledgerColumns.ts`）、样本详情（`useSampleDetail.ts`）及标签打印（`recordMapper.ts`）。
5. **长耗时操作遮罩与防重复点击**
   - 新增通用遮罩组件 [OperationOverlay.vue](../../../src/web-next/src/components/common/OperationOverlay.vue)，接入保藏预检/提交；台账工具栏（`StrainListToolbar.vue`）批量删除期间展示加载态并禁用删除/打印/导出按钮。

---

## 2. v2.7.5 噬菌体 ⇄ 菌株双向裂解关联与保藏细节修复

1. **后端双向裂解关联 API 与存储聚合**
   - [biobank_matching.py](../../../src/backend/routes/biobank_matching.py) 新增 4 个端点：
     - `GET /api/biobank/matching/links?record_id=...`：查询单条记录的 `as_phage`（裂解）与 `as_host`（被裂解）双向投影；
     - `GET /api/biobank/matching/links/summary`：返回全库各记录的双向关联计数，供台账列表实时渲染；
     - `POST /api/biobank/matching/links/batch`：按 `phage + host` 对去重批量登记或更新关联，写入后广播 `strains` 与 `biobank_matching`；
     - `DELETE /api/biobank/matching/links/{assay_id}`：按 `phage + host` 对级联解除复孔测定并广播同步。
   - [matching_store.py](../../../src/backend/services/biobank/matching_store.py) 实现 `_normalize_lysis_anchor_type()`、`_fetch_record_rows()`、`_lysis_link_item()`、`_group_lysis_rows()`、`list_lysis_links()`、`get_lysis_link_summary()`、`save_lysis_links()` 与 `delete_lysis_link()`。
2. **裂解等级与评分统一口径**
   - 新增 [lysisGrading.ts](../../../src/web-next/src/utils/lysisGrading.ts)，将 `SPOT_GRADE_SCORE_MAP`（`CL/+++ = 4`、`++ = 3`、`+ = 2`、`± = 1`、`- = 0`）与后端 `matching_analytics.SPOT_GRADE_TO_SCORE` 对齐，并由 [useMatchingWorkspace.ts](../../../src/web-next/src/views/Strain/modules/matching/composables/useMatchingWorkspace.ts) 与 `LysisLinkDialog.vue` 共同复用。
3. **全局裂解关联弹窗与多入口联动**
   - 新增 [LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue) 并作为全局唯一实例挂载于 [StrainView.vue](../../../src/web-next/src/views/StrainView.vue)：
     - 支持按编号/名称/物种/原编号检索候选、选择模式与画笔模式互斥切换、鼠标指针拖拽框选与边缘自动滚动、橡皮擦批量清除；
     - 已关联对象默认隐藏去重，开启「显示已关联对象」后仅回显并禁止重复登记；顶部已关联列表支持行内编辑等级/EOP/备注与二次确认解除；
     - 通过 Pinia Store（`actions-records.ts` / `actions-sync.ts`）在台账列表「裂解关联」列（[StrainListTable.vue](../../../src/web-next/src/components/strain/list/StrainListTable.vue)）与样本详情弹窗（[SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue)）双向同步计数与明细。
4. **保藏与台账体验修复**
   - [PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue) 与 [usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)：噬菌体入库模式下拉仅列噬菌体 `P` 码分表并支持回显待同步分表；噬菌体 `lifestyle`（生活史）默认留空不再默认写入「烈性」。
   - [CatalogModule.vue](../../../src/web-next/src/views/Strain/modules/catalog/CatalogModule.vue)：分栏切换改为纯组件内部状态，避免内嵌工作台场景误触发路由跳转。
   - [SampleEntryDialog.vue](../../../src/web-next/src/components/strain/SampleEntryDialog.vue)：将 `SAMPLE_TYPE_TO_CODE_CATEGORY` 提前至调用前声明，消除 `const` 暂时性死区（TDZ）。

---

## 3. 自动化测试与定向验证覆盖

- **后端测试**：
  - [test_freezer_occupancy_reconcile.py](../../../tests/test_freezer_occupancy_reconcile.py)（冰箱孔位陈旧占用校准与手工占位保护）
  - [test_biobank_preservation_workflow.py](../../../tests/test_biobank_preservation_workflow.py)（批次 5 条裁剪、空默认值与全链路回归）
  - [test_biobank_lysis_links.py](../../../tests/test_biobank_lysis_links.py)（双向裂解关联查询、去重登记、汇总计数与级联解除）
  - 守卫测试：`test_repo_hygiene.py`、`test_static_safety_guards.py`、`test_core_layer_and_task_db.py`
- **前端测试**：
  - [OperationOverlay.test.ts](../../../src/web-next/src/components/common/__tests__/OperationOverlay.test.ts)、[titerFormat.test.ts](../../../src/web-next/src/utils/__tests__/titerFormat.test.ts)、[strainListToolbar.test.ts](../../../src/web-next/src/components/strain/list/__tests__/strainListToolbar.test.ts)、[lysisLinkDialog.test.ts](../../../src/web-next/src/components/strain/__tests__/lysisLinkDialog.test.ts)
  - 关联回归：`phase3StrainUpgrade.test.ts`、`catalogSplitLedger.test.ts`、`labelPrintModule.test.ts`、`preservationWorkbench.test.ts`、`matchingModule.test.ts`、`strainHubRouting.test.ts`、`phase3UiAndA11y.test.ts`、`phase4CitationsAndA11y.test.ts`

---

## 4. 协作者提交复核与遗漏修复记录（2026-12-06）

对 `6ebaa39`（v2.7.4）与 `79db53b`（v2.7.5）逐项审计后，发现并修复以下 6 项遗漏与工程规范问题：

1. **编辑裂解关联字段清空与分值冲突**：[matching_store.py](../../../src/backend/services/biobank/matching_store.py) 新增 `_pick_present()` 使显式传 `None`/空串可正确清空 `eop` 与 `notes`；单独改 `spot_grade` 自动按等级重算 `lysis_score`，单独改 `lysis_score` 若与旧等级冲突则清空旧等级；补充发起方与目标 `sample_type` 方向校验（禁噬菌体连噬菌体或细菌连细菌）。
2. **斑马标签打印后端效价格式化**：[biobank_adapter.py](../../../src/backend/services/biobank/label_print/biobank_adapter.py) 新增 `format_titer_scientific()`，对 `>= 10000` 数值及 `8.8x10^9` 科学计数法文本统一输出 `8.8E+9`（对齐前端 `titerFormat.ts`），同时补查 `potency` 元数据键。
3. **跨冰箱搬迁与移出冰箱陈旧占位遗漏**：[freezer_binding.py](../../../src/backend/services/biobank/freezer_binding.py) 在 `build_record_slot_occupancy()` 增查 `freezer_id` 与 `raw_box_id`，使已移出冰箱或迁往其他冰箱同名逻辑盒的记录均能准确清理原冰箱残留占用。
4. **样本详情双向刷新与等级芯片展示**：[useSampleDetail.ts](../../../src/web-next/src/components/strain/detail/useSampleDetail.ts) 删除宿主测定或解除裂解关联均互刷 `assays`、`lysisLinks` 与列表汇总；[SampleDetailDialog.vue](../../../src/web-next/src/components/strain/SampleDetailDialog.vue) 裂解关联行补充展示 `等级` 芯片（`lysis-link-grade-chip`）。
5. **超大组件拆分与保存防误关（规则 13）**：将 [LysisLinkDialog.vue](../../../src/web-next/src/components/strain/LysisLinkDialog.vue)（原 1574 行）中的候选框选/画笔/自动滚动抽离至 [useLysisCandidateMarquee.ts](../../../src/web-next/src/components/strain/composables/useLysisCandidateMarquee.ts)，样式迁出至 [LysisLinkDialog.css](../../../src/web-next/src/components/strain/LysisLinkDialog.css)；保存期间锁定遮罩/关闭按钮防误关，非保存期支持 `Escape` 关闭。
