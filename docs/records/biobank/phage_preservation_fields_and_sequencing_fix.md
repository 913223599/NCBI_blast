# 噬菌体入库字段缺失（地址来源等）与「是否测序」默认填“是”问题修复记录

## 1. 问题现象与根因定位

### 1.1 「是否测序」静默默认填入「是」及性状默认填「否」
- **后端自动推导逻辑**：[preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py) 的 `allocate_slots_gap_first` 与 `build_standard_row_values`，以及 [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py) 的 `_normalize_row_metadata_for_db` 在 `is_sequenced` 未填时，一旦条目携带 `sequence`（BLAST/生工 16S/手动粘贴序列）即自动填入 `"是"`，违背「未填不代填」规范。
- **前端默认值与控件缺失**：[usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts) 缺少 `is_sequenced` 字段配置且将 `has_depolymerase_halo`、`is_base_formula` 默认为 `"否"`；[PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue) 与 [PhageForm.vue](../../../src/web-next/src/components/strain/forms/PhageForm.vue) 缺少「是否测序」下拉选项。

### 1.2 噬菌体入库缺失「地址来源」等条目及存入报错
- **UI 字段隐藏与缺失**：[PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue) 在 `isPhageMode` 下隐藏了批量公共字段与手工追加的 `country`（采集地区/地址来源），明细表亦缺少 `country`、最适扩增温度 (`growth_temp`)、最适培养基 (`optimal_medium`)、解聚环 (`has_depolymerase_halo`) 与基础方 (`is_base_formula`) 编辑控件。
- **前后校验错配与提示模糊**：从 `Bacteria` 队列切换到噬菌体入库 `(P)` 后，部分条目 `sample_type` 未同步为 `'Phage'` 或在未归属属码 (`genus_code=""`, `serial_number=0`) 时提交，触发后端按细菌校验必填项或底层空属码报错。

---

## 2. 修复方案与改动清单

1. **后端默认留空与噬菌体来源整合**：
   - [preservation_allocator.py](../../../src/backend/services/biobank/preservation_allocator.py)：移除 `allocate_slots_gap_first` 与 `build_standard_row_values` 中 `"是" if sequence else ""` 的自动推导，未显式录入 `is_sequenced` 时恒留空 `""`；在 `build_standard_row_values` 中针对噬菌体组合 `country` 与 `source` 写入 `毒株来源` 列（互不包含时组合为 `"{country} / {source}"`，否则优先非空项）。
   - [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)：移除 `_normalize_row_metadata_for_db` 中 `isSequenced` 的 `"是"` 推导；在 `_prepare_items_for_binding` 对未分配属码/流水号的条目给出明确中文业务提示；在 `_persist_local_preservation_tx` 为噬菌体落盘 `records.country`、`records.source` 及组合 `metadata.rawOrigin`。
2. **前端补全条目与提交流程防错**：
   - [usePreservationWorkbench.ts](../../../src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts)：补充 `initial_host_code`、`is_verified`、`is_sequenced`（均默认 `""`），将 `has_depolymerase_halo` 与 `is_base_formula` 默认改为 `""`；在 `commitPreservation` 校验未归属属码条目并阻断提交，在 `isPhageMode` 下强制规范化每行 `sample_type: 'Phage'` 与 `phage_original_code` / `optimal_host_code`。
   - [PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)：噬菌体模式放开批量与手工「地址来源（地区）」输入，补齐初始宿主菌、生活史、最适扩增温度、最适培养基、解聚环、基础方及「是否测序」选择框；计划明细表同步增加「地址来源（地区）」「扩增温度」「最适培养基」「是否测序」列，并统一使用 `""` 未录入选项。
   - [PhageForm.vue](../../../src/web-next/src/components/strain/forms/PhageForm.vue)、[ledgerColumns.ts](../../../src/web-next/src/components/strain/list/ledgerColumns.ts)、[types.ts](../../../src/web-next/src/stores/strain/types.ts)：补充「是否验证 / 是否测序」控件与类型定义，并在噬菌体台账默认开启 `country` 列可见性。

---

## 3. 测试覆盖与门禁实测结果

- 后端测试（[test_biobank_preservation_workflow.py](../../../tests/test_biobank_preservation_workflow.py)）：更新附带序列样本默认不写 `isSequenced='是'` 断言，新增 `test_preservation_is_sequenced_no_default_yes_and_phage_origin_fields` 覆盖默认留空、仅填地区/仅填来源/双向组合及空属码报错。
- 前端测试（[preservationWorkbench.test.ts](../../../src/web-next/src/views/Strain/__tests__/preservationWorkbench.test.ts)）：新增第 22 条用例验证噬菌体模式地址来源、扩增温度/培养基、是否测序默认留空与提交 `sample_type='Phage'` 透传。

| 门禁检查项 | 执行范围 | 实测结果 |
| :--- | :--- | :--- |
| 后端 Lint & Pyright | `ruff check` & `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json` | `All checks passed!`，`0 errors, 0 warnings` |
| 后端 Biobank 专属测试集 | `pytest`（8 份核心测试文件） | `87 passed` |
| 前端 Lint & 类型检查 | `npx eslint ...` & `npx vue-tsc --noEmit` | `0 errors` |
| 前端 Biobank 专属测试集 | `npx vitest run`（13 个测试文件） | `106 passed` |
| 前端生产构建 | `npm run build` | 构建成功 |
