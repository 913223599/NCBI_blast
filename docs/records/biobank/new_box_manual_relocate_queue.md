# 申领后新增冻存盒进入挪盒整理待手动分配与角标提示留档

## 1. 背景与目标
- 此前某个属码申领（认领）到物理冰箱后，批量保藏算号在默认 `auto` 模式下会通过 `rack_auto_slot` 自动将新增逻辑冻存盒（物理冰箱中尚无同名物理盒，如 `HJBV-AB`、`HJPV-AD`）塞进同属码冻存架的首个空盒位并改名占用，不符合实验室先人工摆盒再入槽的实际流程。
- 改造目标：
  1. 默认 `auto` 模式下，仅保留已有同名物理盒的续填（`exact_box`），不再自动占用冰箱空槽位；手工显式选择 `mode="rack"` / `mode="box"` 与存量认领保持原有行为。
  2. 已申领属下产生、具合法逻辑盒号与有效孔位但未绑定物理槽位的新增冻存盒，统一进入「挪盒整理」（3D 挪盒暂存区与 2D 表单挪盒弹窗）等待手动分配至指定冰箱/层/架/抽屉/空槽位。
  3. 在「挪盒整理」按钮与菌毒种库总览页「冰箱与冻存盒位」卡片显示待分配新盒数量角标，落位保存后自动清零。

## 2. 判定口径（前后端单一事实源）
- 仅在物理冰箱数量大于 0 时启用。
- 扫描 `freezer_id` 为空、具合法逻辑盒号（如 `HJBV-AB`）且解析出至少 1 个有效孔位（`tubeSlots.length > 0`，避免未登记保存位置的存量记录误计）的记录，按逻辑盒号聚合。
- 满足以下任一条件即纳入「待手动分配新增冻存盒」队列：
  1. 所属属码已存在于物理冰箱中（存在同名属码冻存架、以 `<属码>-` 开头的物理盒，或该属已有绑定物理槽位的记录）；
  2. 组内记录带有显式标记 `metadata.pendingPhysicalPlacement === true`。
- 从未申领过的历史存量属不进入该队列，继续由「认领存量菌株」处理。

## 3. 主要改动
### 3.1 后端
- [freezer_binding.py](../../../src/backend/services/biobank/freezer_binding.py)：移除默认 `auto` 模式的 `_find_auto_genus_box` / `rack_auto_slot` 自动占位，新增 `_is_genus_claimed_in_freezers`，已申领属的新逻辑盒返回 `match_mode="pending_placement"`。
- [preservation_service.py](../../../src/backend/services/biobank/preservation_service.py)：提交保藏时对 `pending_placement` 条目保留逻辑 `box_id`/`position`/`boxCode`，写入 `tubeSlots` 与 `metadata.pendingPhysicalPlacement = True`。
- [biobank_preservation.py](../../../src/backend/routes/biobank_preservation.py)：`BoxSlotRef` 增加可选 `logical_box_code`，允许未入冰箱新盒的物理字段为空串。
- [freezer_box_transfer.py](../../../src/backend/services/biobank/freezer_box_transfer.py)：扩展 `preview_move_boxes` 与 `commit_move_boxes` 支持未入冰箱新增逻辑盒（`source.logical_box_code` 非空且 `freezer_id` 为空）的预检与单事务放置（兼容与老盒挪位链式组合、拦截 `swap` 互换、落盘后清除 `pendingPhysicalPlacement` 并写入 TiDB Outbox）。

### 3.2 前端
- [unplacedBoxes.ts](../../../src/web-next/src/stores/strain/unplacedBoxes.ts)（新增）与 [index.ts](../../../src/web-next/src/stores/strain/index.ts)：实现 `computeClaimedGenera`、`computePendingUnplacedBoxes` 并在 Store 暴露 `pendingUnplacedBoxes` / `pendingUnplacedBoxCount`。
- [biobankPreservation.ts](../../../src/web-next/src/bridge/domains/biobankPreservation.ts)：`BoxLocationRef` 增加 `logical_box_code?: string`，`BoxMovePreviewItem` 增加 `is_unplaced_new?: boolean`。
- [StorageModule.vue](../../../src/web-next/src/views/Strain/modules/storage/StorageModule.vue) 与 [StrainView.vue](../../../src/web-next/src/views/StrainView.vue)：在「挪盒整理」按钮与「冰箱与冻存盒位」卡片增加待放新盒数量角标与提示。
- [useFreezer3DRelocate.ts](../../../src/web-next/src/components/strain/freezer3d/useFreezer3DRelocate.ts)、[Freezer3DRelocateDock.vue](../../../src/web-next/src/components/strain/freezer3d/Freezer3DRelocateDock.vue)、[Freezer3DStage.vue](../../../src/web-next/src/components/strain/freezer3d/Freezer3DStage.vue)：进入 3D 挪盒模式自动载入新增待放盒（不计入 `vacatedSourceKeys`、隐藏「放回原位」），支持分批落位提交。
- [useMoveBoxesModal.ts](../../../src/web-next/src/components/strain/freezer/useMoveBoxesModal.ts) 与 [MoveBoxesModal.vue](../../../src/web-next/src/components/strain/MoveBoxesModal.vue)：置顶展示新增待放盒、提供一键勾选按钮并自动禁用互换模式。
- [PreservationWorkbenchModal.vue](../../../src/web-next/src/views/Strain/modules/catalog/components/PreservationWorkbenchModal.vue)：映射标签识别 `pending_placement` 为「新增待挪盒分配」，并在提交结果卡补充待分配提醒。

## 4. 验证记录
- 后端：
  - `ruff check src/backend/services/biobank/freezer_binding.py src/backend/services/biobank/freezer_box_transfer.py src/backend/services/biobank/preservation_service.py src/backend/routes/biobank_preservation.py tests/test_biobank_preservation_workflow.py`：`All checks passed!`
  - `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
  - `pytest -m offline tests/test_biobank_preservation_workflow.py tests/test_freezer_occupancy_reconcile.py tests/test_biobank_outbox_and_push_guards.py tests/test_cloud_db_write_hooks_and_allocation.py tests/test_repo_hygiene.py -q`：`59 passed in 30.81s`
- 前端：
  - `npx vitest run`（`unplacedBoxes.test.ts`、`strainSelectionAndMoveBoxes.test.ts`、`freezer3d.test.ts`、`preservationWorkbench.test.ts`）：共 `75 passed`（48 + 27，0 failed）
  - `npm run lint`：0 error
  - `npm run build`（`vue-tsc -b && vite build`）：`built in 17.52s`，0 error
- 本地库只读自检（`database/strain.db?mode=ro`）：
  - 物理冰箱 1 台，已申领属 19 个；
  - 识别出已申领属新增待分配冻存盒 3 个（`HJBV-AE`、`QDBA-AF`、`XWBS-AB`）；
  - 未申领属（`HJPV`、`SMPS`）未误计入挪盒角标。
