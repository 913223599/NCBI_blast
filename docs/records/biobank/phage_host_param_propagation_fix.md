# 噬菌体保藏最适宿主/初始宿主参数传递与覆盖修复记录

## 1. 问题现象

在菌毒种批量保藏工作台录入多株噬菌体（如 `SMPS0011`~`SMPS0022`）时，虽然逐行修改了最适宿主菌/初始宿主菌（`SMBS0016`、`SMBS0018`、`SMBS0019`、`SMBS0020`），实际提交保藏写回在线表格后，整批 H 列（初始宿主菌编号）与 I 列（最适宿主菌编号）均被写成同一宿主（`SMBS0016`），且在历史批次「补填信息」面板中仅能编辑单一宿主列。

## 2. 根因分析

1. **前端批量默认字段残留与覆盖**：
   - 顶部「批量公共字段」在保藏成功、清空队列或切换实体类型后未重置宿主输入，残留上一批宿主（如 `SMBS0016`）；
   - 「应用至全表」无「仅补填缺失项」模式，应用传代代数、来源标识或管数时会连带将顶部残留宿主覆写到所有已手工修改的行；
   - 行内修改最适宿主/初始宿主后仅更新 `plannedItems`，未同步回写 `strainStore.preservationQueue` 与 `item.metadata`，重开弹窗会丢失行内修改并回退至 `batchDefaults.host`。
2. **手工追加与提交载荷缺漏**：
   - `addManualDraft()` 中 `initial_host_code` 未读取 `batchDefaults.initial_host_code`；`manualForm.source_flag` 初始值为 `'-'` 导致 `'-' || batchDefaults.source_flag` 恒取 `'-'`，忽略批量公共来源标识（如 `P`）；追加后未清空手工宿主输入框；
   - `commitPreservation()` 规范化载荷时遗漏显式透传 `initial_host_code`，且未同步刷新或清理条目 `metadata.optimalHostCode` / `metadata.initialHostCode`。
3. **后端宿主优先级倒挂与陈旧 `metadata` 反向污染**：
   - `preservation_allocator.py` 中 `allocate_slots_gap_first()` 未同步更新噬菌体 `optimal_host_code` / `initial_host_code` 与 `host`；`build_standard_row_values()` 中 `_meta_val` 在顶层显式传空串时会回退读取陈旧 `metadata`，且 `initial_host_val` 回退旧 `host_col`；
   - `preservation_service.py` 中 `_prepare_items_for_binding()` 未在校验、TSV、远端直写与本地落库前统一权威规范化宿主字段；`_persist_local_preservation_tx()` 中 `item.get("host")` 优先于 `optimal_host_code`，导致新最适宿主被旧 `host` 覆写；`_normalize_row_metadata_for_db()` 无法清除被显式清空的旧 `metadata` 键。
4. **历史批次补填面板缺少初始宿主列**：
   - `batchInfoEditor` 与 `update_batch_label_info` 仅处理 `host`（`optimalHostCode`），未支持独立查看与修正噬菌体的 `initial_host_code`（`initialHostCode`）。

## 3. 修复内容

### 后端
- `src/backend/services/biobank/preservation_allocator.py`：
  - 新增 `_resolve_explicit_or_meta()`，顶层显式传入键（含空串）时不再回退读取旧 `metadata`；
  - `allocate_slots_gap_first()` 显式规范化噬菌体 `optimal_host_code`、`initial_host_code`、`host` 并同步清理陈旧 `metadata`；
  - `build_standard_row_values()` 噬菌体条目下优先取最新 `optimal_host_code` 与 `initial_host_code` 分别写出 I 列与 H 列（初始宿主未填时仅回退至当前最新的 `optimal_host_val`，杜绝旧 `host` 污染）。
- `src/backend/services/biobank/preservation_service.py`：
  - `_prepare_items_for_binding()` 在进入校验、TSV、远端直写与本地落库前统一权威规范化噬菌体宿主字段并同步刷新 `metadata`；
  - `_normalize_row_metadata_for_db()` 支持顶层显式置空时移除对应旧 `metadata` 键；
  - `_persist_local_preservation_tx()` 修正噬菌体 `host` 优先级为 `optimal_host_code` 优先于陈旧 `item["host"]`；
  - 历史批次补填（`_LABEL_INFO_FIELD_ALIASES`、`_apply_label_info_to_batch_item_in_tx`、`_apply_label_info_to_record_in_tx`）新增 `initial_host_code` 支持。

### 前端
- `src/web-next/src/bridge/domains/biobankPreservation.ts`：`LabelInfoPatchFields` 补充 `optimal_host_code`、`initial_host_code`。
- `src/web-next/src/stores/strain/index.ts`：新增 `replacePreservationQueue()` 用于安全同步工作台行内编辑结果。
- `src/web-next/src/views/Strain/modules/catalog/composables/usePreservationWorkbench.ts`：
  - 新增 `updatePlannedOptimalHost()` / `updatePlannedInitialHost()` / `syncPlannedEditsToQueue()`，行内编辑实时同步 `host`、`metadata` 与 `preservationQueue`（弹窗关闭重开不丢修改）；
  - `applyBatchDefaults(onlyMissing = false)` 支持「仅补填缺失项」模式，保护行内已修改宿主；提交成功、清空队列与切换实体类型时自动清空公共及手工宿主输入；
  - 修复 `addManualDraft()` 继承 `batchDefaults.source_flag` 与 `batchDefaults.initial_host_code`，并在追加后清空手工宿主框；
  - `commitPreservation()` 显式透传 `optimal_host_code`、`initial_host_code`、`host` 并同步刷新/清理 `metadata`；
  - `batchInfoEditor` 补齐噬菌体「初始宿主菌」字段回显、批量填充与保存。
- `src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue`：
  - 批量公共字段新增「仅补填缺失项」按钮；
  - 行内最适宿主/初始宿主输入框接入受控更新方法（`??` 绑定避免清空回弹）；
  - 历史批次补填面板为噬菌体新增「最适宿主菌 / 初始宿主菌」双列编辑。

## 4. 验证结果

- 后端回归测试：`pytest tests/test_biobank_preservation_workflow.py tests/test_biobank_label_print.py tests/test_repo_hygiene.py -q`（含新增 `test_phage_host_fields_not_polluted_by_stale_host_or_metadata`）全部通过；
- 后端静态检查：`ruff check` 与 `pyright -p pyrightconfig.ci.json` 0 错误；
- 前端回归测试：`npx vitest run src/views/Strain/__tests__/preservationWorkbench.test.ts`（27/27，含新增用例 24）全部通过；
- 前端构建与检查：`npm run lint`（ESLint）与 `npm run build`（`vue-tsc -b && vite build`）全部通过。
