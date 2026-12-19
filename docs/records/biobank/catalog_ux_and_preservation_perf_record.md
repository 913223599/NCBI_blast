# 台账交互优化、旧入库弹窗移除与保藏算号性能修复记录

日期：2026-12-19

## 背景与问题
1. **「关联生信任务」弹窗透明花屏**：`BatchLinkTasksModal.vue` 误写 `.wb-dialog-card`（全局样式表实际定义实体底色类名为 `.wb-dialog-content`），导致背景内容透出重叠。
2. **菌株 / 噬菌体台账工具栏冗余与信息密度偏低**：
   - 台账页顶栏与页面内同时出现重复的入库按钮；
   - 工具栏双行堆叠、存在重复「全选当前」复选框及操作提示文案；
   - `保存位置` 路径过长挤占核心数据列，噬菌体模式默认展示多项低频/全空列；
   - 表头滚动无冻结首尾列。
3. **双轨入库弹窗冲突**：旧版 `SampleEntryDialog`（「快速入库」）将隐藏字段 `name` 设为必填且与正式规则（4 位属码/P 码、来源标识、一株三管制、远端同步）冲突。按确认方案彻底移除，统一收敛至 `PreservationWorkbenchModal`（含台账、2D/3D 冰箱空孔位与 BLAST 草稿转入）。
4. **批量保藏工作台逐条追加越来越慢**：
   - 每次 `plan_preservation()` 无缓存地通过 `openpyxl` 重新解压解析在线表 `.xlsx` 缓存并重建 `row_locator`；
   - 单次 `plan_preservation()` 对 `records` 表反复扫描 4~5 遍并重复 `json.loads(metadata)`；
   - `_get_genus_resolver()` 未做结果缓存；
   - 前端 `runPlan()` 每次无条件覆盖 `freezerOptions.value`，触发多余的深度响应更新；
   - 工作台「传代代数」及宽占位输入框存在文字截断。

## 核心改动

### 后端算号性能修复
- [preservation_service.py](file:///f:/NCBI%20blast/src/backend/services/biobank/preservation_service.py)：
  - 新增线程安全缓存 `_PLAN_SHEET_CACHE`（键 `(cache_id, mtime_ns, size)`，上限 8）与 `_GENUS_RESOLVER_CACHE`（上限 1024）及 `_clear_preservation_plan_caches()`；
  - 新增 `_collect_records_snapshot(conn)` 将单次 `plan_preservation()` 中多遍 `records` 读取合并为 1 遍快照，复用至 `reconcile_freezer_occupancy()`；
  - `refresh_remote=True` 刷新成功后主动清理规划缓存，确保远端最新数据不被旧缓存遮蔽。
- [test_biobank_preservation_workflow.py](file:///f:/NCBI%20blast/tests/test_biobank_preservation_workflow.py)：新增 `test_plan_preservation_caches_xlsx_and_reuses_snapshot`。

### 前端弹窗修复、台账优化与入口收敛
- [BatchLinkTasksModal.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/BatchLinkTasksModal.vue)：将 `.wb-dialog-card` 修正为 `.wb-dialog-content`。
- [ledgerColumns.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/ledgerColumns.ts)：噬菌体模式默认隐藏 `species`、`country`、`source`、`collectionDate`；新增 `formatShortLocation()` 输出 `盒号 · 孔位` 短显格式。
- [StrainListTable.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListTable.vue)：`保存位置` 改为短显 + hover 完整路径 + 点击 3D 定位；冻结首列（勾选+编号）与尾列（操作）；收敛行内边距与 `min-width`。
- [StrainListToolbar.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListToolbar.vue) & [StrainListContainer.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/list/StrainListContainer.vue)：移除重复全选与操作提示文案，合并 `[导出 ▾]` 下拉（CSV/FASTA/JSON），将「高级筛选」调整为「列与筛选」。
- [CatalogModule.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/CatalogModule.vue)：收敛为单行工具栏（分类 Tab + 内联搜索 + `+ 保藏入库` / `+ 噬菌体保藏入库` + `[导入 ▾]` 下拉 + `关联生信任务`），移除第二行导出栏与旧快速入库弹窗。
- [StrainView.vue](file:///f:/NCBI%20blast/src/web-next/src/views/StrainView.vue)：隐藏台账页顶栏重复入库按钮，移除 `SampleEntryDialog`；`pendingBlastDraft` 统一经 `convertBlastDraftToPreservation()` 转换并入队打开 `PreservationWorkbenchModal`。
- [FreezerDetailPanel.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/FreezerDetailPanel.vue)、[useFreezerDetail.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/freezer/useFreezerDetail.ts)、[Freezer3DStage.vue](file:///f:/NCBI%20blast/src/web-next/src/components/strain/freezer3d/Freezer3DStage.vue)：移除 `SampleEntryDialog` 依赖，点击/框选空孔位统一引导打开 `PreservationWorkbenchModal`。
- 删除废弃组件 `src/web-next/src/components/strain/SampleEntryDialog.vue`。
- [PreservationWorkbenchModal.vue](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)：新增 `.field-wide-in` 与 `.passage-in` 宽度样式并精简占位词，消除 `传代代数` 等输入框文字截断。
- [usePreservationWorkbench.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)：新增 `computeFreezerOptionsSignature()`，仅在冰箱拓扑摘要变更时更新 `freezerOptions.value`。

### 测试同步
- [phase3StrainUpgrade.test.ts](file:///f:/NCBI%20blast/src/web-next/src/components/strain/__tests__/phase3StrainUpgrade.test.ts)：移除已废弃的 `SampleEntryDialog` 测试；新增 `BatchLinkTasksModal` `.wb-dialog-content` 与 `formatShortLocation` 回归断言，并将 `StrainView` 测试更新为验证 `pendingBlastDraft` 自动转入 `PreservationWorkbenchModal`。
- [catalogSplitLedger.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/catalogSplitLedger.test.ts) & [strainHubRouting.test.ts](file:///f:/NCBI%20blast/src/web-next/src/views/Strain/__tests__/strainHubRouting.test.ts)：移除旧弹窗 stub，同步顶栏收敛与 `[导入 ▾]` 下拉交互断言。

## 验证结果
- 后端：
  - `pytest tests/test_biobank_preservation_workflow.py -q` → `24 passed in 11.71s`
  - `ruff check src/backend/services/biobank/preservation_service.py tests/test_biobank_preservation_workflow.py` → `All checks passed!`
  - `pyright src/backend/services/biobank/preservation_service.py` → `0 errors, 0 warnings, 0 informations`
- 前端（`src/web-next`）：
  - `npx vitest run src/views/Strain/ src/components/strain/` → `21 passed (21)` / `207 passed (207)`
  - `npm run lint` → 0 errors, 0 warnings
  - `npm run build`（含 `vue-tsc -b` 与 `vite build`）→ 构建通过（`built in 17.28s`）
  - 备注：仅改了 `StrainView.vue` 的 `convertBlastDraftToPreservation()` 去掉了不存在的 `metadata` 字段并补透传 `identity`/`evalue`/`passage`，单测前两处回归均已通过且 `npm run build` 全量类型检查通过。
