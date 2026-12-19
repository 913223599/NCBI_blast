/**
 * useFreezer3DRelocate - 3D 场景直接挪盒交互与独立「暂存区」状态引擎
 * 支持单盒/多盒取出至暂存区、跨抽屉/跨架/跨冰箱导航点击空槽落位、实时 3D 腾空/预放预览与一键落盘。
 */
import { computed, ref } from 'vue'
import { getBridge } from '../../../bridge'
import type { BoxLocationRef, BoxMovePair } from '../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../stores/app'
import { useStrainStore } from '../../../stores/strain'
import type { PendingUnplacedBox } from '../../../stores/strain/unplacedBoxes'
import type {
  Freezer,
  FreezerBox,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
  StrainRecord,
} from '../../../stores/strain/types'
import { createLogger } from '../../../utils/logger'
import type {
  Freezer3DHoverInfo,
  Freezer3DRelocateBoxClickPayload,
  Freezer3DRelocateOverlay,
} from './types'

const logger = createLogger('Freezer3DRelocate')

export interface StagedRelocateBox {
  sourceKey: string
  kind: 'physical' | 'unplaced_new'
  ref: BoxLocationRef
  boxName: string
  freezerName: string
  shelfName: string
  cabinetName: string
  drawerName: string
  occupiedCount: number
  totalCount: number
  sampleCount?: number
  originPath: string
}

export interface PlannedRelocateMove {
  sourceKey: string
  targetKey: string
  source: StagedRelocateBox
  targetRef: BoxLocationRef
  targetBoxName: string
  targetPath: string
}

export function buildRelocateSlotKey(ref: BoxLocationRef): string {
  const logicalCode = String(ref.logical_box_code || '').trim().toUpperCase()
  if (!String(ref.freezer_id || '').trim() && logicalCode) {
    return `unplaced::${logicalCode}`
  }
  return `${ref.freezer_id}|${ref.shelf_id}|${ref.cabinet_id}|${ref.drawer_id}|${ref.box_id}`
}

export function useFreezer3DRelocate(options: {
  getFreezers: () => Freezer[]
  getRecords: () => StrainRecord[]
  getPendingUnplacedBoxes?: () => PendingUnplacedBox[]
  isDemoMode: () => boolean
  onCommitted: () => void
}) {
  const strain = useStrainStore()
  const appStore = useAppStore()

  const relocateMode = ref(false)
  const stagingBoxes = ref<StagedRelocateBox[]>([])
  const activeStagedKey = ref<string | null>(null)
  const plannedMoves = ref<PlannedRelocateMove[]>([])
  const committingRelocate = ref(false)

  // 将记录归属的盒键索引化，避免在批量取出/落位时对 records 全表做 O(boxes * records) 线性扫描
  const occupiedRecordBoxKeySet = computed<Set<string>>(() => {
    const set = new Set<string>()
    for (const r of options.getRecords()) {
      const fId = String(r.freezerId || '').trim().toLowerCase()
      const bId = String(r.boxId || '').trim().toLowerCase()
      if (fId && bId) {
        set.add(`${fId}|${bId}`)
      }
    }
    return set
  })

  function isSlotBoxOriginallyEmpty(freezerId: string, box: FreezerBox): boolean {
    if ((box.positions || []).some((p) => p.occupied)) {
      return false
    }
    const shortKey = `${freezerId.trim().toLowerCase()}|${box.id.trim().toLowerCase()}`
    return !occupiedRecordBoxKeySet.value.has(shortKey)
  }

  const activeStagedBox = computed<StagedRelocateBox | null>(() => {
    if (stagingBoxes.value.length === 0) return null
    if (activeStagedKey.value) {
      const hit = stagingBoxes.value.find((item) => item.sourceKey === activeStagedKey.value)
      if (hit) return hit
    }
    return stagingBoxes.value[0] ?? null
  })

  // 传给 Freezer3DSceneController 的实时腾空/预放状态图
  const relocateOverlay = computed<Freezer3DRelocateOverlay>(() => {
    if (!relocateMode.value) {
      return {
        active: false,
        vacatedSourceKeys: new Set<string>(),
        stagedTargetMap: new Map<string, string>(),
      }
    }
    const stagedTargetMap = new Map<string, string>()
    for (const move of plannedMoves.value) {
      stagedTargetMap.set(move.targetKey, move.source.boxName)
    }

    const vacatedSourceKeys = new Set<string>()
    for (const box of stagingBoxes.value) {
      if (box.kind === 'physical' && !stagedTargetMap.has(box.sourceKey)) {
        vacatedSourceKeys.add(box.sourceKey)
      }
    }
    for (const move of plannedMoves.value) {
      if (move.source.kind === 'physical' && !stagedTargetMap.has(move.sourceKey)) {
        vacatedSourceKeys.add(move.sourceKey)
      }
    }

    return {
      active: true,
      vacatedSourceKeys,
      stagedTargetMap,
    }
  })

  const hasPendingPhysicalStaged = computed(() =>
    stagingBoxes.value.some((b) => b.kind === 'physical'),
  )

  const canCommitRelocate = computed(
    () => !committingRelocate.value && plannedMoves.value.length > 0 && !hasPendingPhysicalStaged.value,
  )

  const canReturnAll = computed(
    () =>
      stagingBoxes.value.some((b) => b.kind === 'physical') ||
      plannedMoves.value.length > 0,
  )

  function findSlotContext(ref: BoxLocationRef): {
    freezer: Freezer
    shelf: FreezerShelf
    cabinet: FreezerCabinet
    drawer: FreezerDrawer
    box: FreezerBox
    occupiedCount: number
    totalCount: number
    path: string
    originallyEmpty: boolean
  } | null {
    const freezer = options.getFreezers().find((f) => f.id === ref.freezer_id)
    if (!freezer) return null
    const shelf = freezer.shelves.find((s) => s.id === ref.shelf_id)
    if (!shelf) return null
    const cabinet = shelf.cabinets.find((c) => c.id === ref.cabinet_id)
    if (!cabinet) return null
    const drawer = cabinet.drawers.find((d) => d.id === ref.drawer_id)
    if (!drawer) return null
    const box = drawer.boxes.find((b) => b.id === ref.box_id)
    if (!box) return null

    const occupiedCount = (box.positions || []).filter((p) => p.occupied).length
    const totalCount = (box.positions || []).length || box.rows * box.cols
    const path = `${freezer.name} / ${shelf.name} / ${cabinet.name} / ${drawer.name} / ${box.name}`
    const originallyEmpty = isSlotBoxOriginallyEmpty(freezer.id, box)
    return {
      freezer,
      shelf,
      cabinet,
      drawer,
      box,
      occupiedCount,
      totalCount,
      path,
      originallyEmpty,
    }
  }

  function toStagedItem(ref: BoxLocationRef): StagedRelocateBox | null {
    const ctx = findSlotContext(ref)
    if (!ctx) return null
    return {
      sourceKey: buildRelocateSlotKey(ref),
      kind: 'physical',
      ref: { ...ref },
      boxName: ctx.box.name,
      freezerName: ctx.freezer.name,
      shelfName: ctx.shelf.name,
      cabinetName: ctx.cabinet.name,
      drawerName: ctx.drawer.name,
      occupiedCount: ctx.occupiedCount,
      totalCount: ctx.totalCount,
      originPath: ctx.path,
    }
  }

  function toUnplacedStagedItem(box: PendingUnplacedBox): StagedRelocateBox {
    const logicalCode = box.logicalBoxCode.trim().toUpperCase()
    const ref: BoxLocationRef = {
      freezer_id: '',
      shelf_id: '',
      cabinet_id: '',
      drawer_id: '',
      box_id: '',
      logical_box_code: logicalCode,
    }
    return {
      sourceKey: buildRelocateSlotKey(ref),
      kind: 'unplaced_new',
      ref,
      boxName: logicalCode,
      freezerName: '',
      shelfName: '',
      cabinetName: '',
      drawerName: '',
      occupiedCount: box.tubeCount,
      totalCount: Math.max(100, box.tubeCount),
      sampleCount: box.sampleCount,
      originPath: '待手动分配（未入冰箱）',
    }
  }

  function isKeyAlreadyRemovedFromOrigin(slotKey: string): boolean {
    if (stagingBoxes.value.some((b) => b.sourceKey === slotKey)) return true
    return plannedMoves.value.some((m) => m.sourceKey === slotKey)
  }

  function isSlotAvailableForDrop(slotKey: string, ref: BoxLocationRef): boolean {
    if (plannedMoves.value.some((m) => m.targetKey === slotKey)) {
      return false
    }
    if (relocateOverlay.value.vacatedSourceKeys.has(slotKey)) {
      return true
    }
    const ctx = findSlotContext(ref)
    return Boolean(ctx?.originallyEmpty)
  }

  function takeBoxToStaging(ref: BoxLocationRef, silent = false): boolean {
    if (options.isDemoMode()) {
      appStore.showNotification('演示模式不支持真实挪盒，请先退出演示并添加物理冰箱', 'warning')
      return false
    }
    const key = buildRelocateSlotKey(ref)
    if (stagingBoxes.value.some((b) => b.sourceKey === key)) {
      activeStagedKey.value = key
      return false
    }
    if (plannedMoves.value.some((m) => m.sourceKey === key)) {
      appStore.showNotification('该盒已在待保存移位清单中，可先点「退回暂存区」再调整', 'info')
      return false
    }

    const item = toStagedItem(ref)
    if (!item) return false
    stagingBoxes.value = [...stagingBoxes.value, item]
    activeStagedKey.value = item.sourceKey
    if (!silent) {
      appStore.showNotification(`已取出 ${item.boxName} 至 3D 暂存区，请导航至目标抽屉点击空槽位放入`, 'info')
    }
    return true
  }

  function enterRelocateMode(initialBoxes: BoxLocationRef[] = []): void {
    if (options.isDemoMode()) {
      appStore.showNotification('演示模式不支持真实挪盒，请先退出演示模式', 'warning')
      return
    }
    relocateMode.value = true

    const pendingNewItems = (options.getPendingUnplacedBoxes?.() ?? []).map(toUnplacedStagedItem)
    const nextStaging = [...stagingBoxes.value]
    const existingKeys = new Set([
      ...nextStaging.map((b) => b.sourceKey),
      ...plannedMoves.value.map((m) => m.sourceKey),
    ])
    let loadedNewCount = 0
    for (const item of pendingNewItems) {
      if (existingKeys.has(item.sourceKey)) continue
      nextStaging.unshift(item)
      existingKeys.add(item.sourceKey)
      loadedNewCount += 1
    }
    if (loadedNewCount > 0) {
      stagingBoxes.value = nextStaging
      if (!activeStagedKey.value) {
        activeStagedKey.value = stagingBoxes.value[0]?.sourceKey ?? null
      }
    }

    let added = 0
    for (const ref of initialBoxes) {
      if (takeBoxToStaging(ref, true)) {
        added += 1
      }
    }
    if (loadedNewCount > 0 && added > 0) {
      appStore.showNotification(`已开启 3D 挪盒模式：载入 ${loadedNewCount} 个新增待放盒及 ${added} 个已选盒`, 'info')
    } else if (loadedNewCount > 0) {
      appStore.showNotification(`已载入 ${loadedNewCount} 个新增待分配冻存盒，请拉开抽屉点击空槽位放入`, 'info')
    } else if (added > 0) {
      appStore.showNotification(`已开启 3D 挪盒模式并将 ${added} 盒放入暂存区`, 'info')
    } else if (stagingBoxes.value.length === 0 && plannedMoves.value.length === 0) {
      appStore.showNotification('已开启 3D 挪盒模式：抽出抽屉后点击实体盒即可收入暂存区，再点击空槽位放入', 'info')
    }
  }

  function exitRelocateMode(): void {
    relocateMode.value = false
    stagingBoxes.value = []
    activeStagedKey.value = null
    plannedMoves.value = []
  }

  function setActiveStagedKey(sourceKey: string): void {
    if (stagingBoxes.value.some((b) => b.sourceKey === sourceKey)) {
      activeStagedKey.value = sourceKey
    }
  }

  function returnStagedBoxToOrigin(sourceKey: string): void {
    const target = stagingBoxes.value.find((b) => b.sourceKey === sourceKey)
    if (!target || target.kind === 'unplaced_new') return
    stagingBoxes.value = stagingBoxes.value.filter((b) => b.sourceKey !== sourceKey)
    if (activeStagedKey.value === sourceKey) {
      activeStagedKey.value = stagingBoxes.value[0]?.sourceKey ?? null
    }
    appStore.showNotification(`已将 ${target.boxName} 放回原位`, 'info')
  }

  function unplacePlannedMove(sourceKey: string): void {
    const target = plannedMoves.value.find((m) => m.sourceKey === sourceKey)
    if (!target) return
    plannedMoves.value = plannedMoves.value.filter((m) => m.sourceKey !== sourceKey)
    if (!stagingBoxes.value.some((b) => b.sourceKey === sourceKey)) {
      stagingBoxes.value =
        target.source.kind === 'unplaced_new'
          ? [target.source, ...stagingBoxes.value]
          : [...stagingBoxes.value, target.source]
    }
    activeStagedKey.value = sourceKey
    appStore.showNotification(`已将 ${target.source.boxName} 从 ${target.targetPath} 撤回暂存区`, 'info')
  }

  function returnAllToOrigin(): void {
    const retainedNew: StagedRelocateBox[] = []
    const seen = new Set<string>()
    for (const box of stagingBoxes.value) {
      if (box.kind === 'unplaced_new' && !seen.has(box.sourceKey)) {
        retainedNew.push(box)
        seen.add(box.sourceKey)
      }
    }
    for (const move of plannedMoves.value) {
      if (move.source.kind === 'unplaced_new' && !seen.has(move.sourceKey)) {
        retainedNew.push(move.source)
        seen.add(move.sourceKey)
      }
    }
    stagingBoxes.value = retainedNew
    plannedMoves.value = []
    activeStagedKey.value = retainedNew[0]?.sourceKey ?? null
    appStore.showNotification(
      retainedNew.length > 0
        ? '已将实体盒放回原位，新增待分配盒保留在暂存区'
        : '已全部清空并放回原位',
      'info',
    )
  }

  function placeStagedBoxIntoSlot(staged: StagedRelocateBox, targetRef: BoxLocationRef): boolean {
    const targetKey = buildRelocateSlotKey(targetRef)
    // 点回自己原始槽位视作放弃挪动、放回原位
    if (targetKey === staged.sourceKey) {
      returnStagedBoxToOrigin(staged.sourceKey)
      return true
    }
    if (!isSlotAvailableForDrop(targetKey, targetRef)) {
      appStore.showNotification('目标槽位当前非空，请先将目标原盒取出或选择其他空槽位', 'warning')
      return false
    }
    const ctx = findSlotContext(targetRef)
    if (!ctx) return false

    stagingBoxes.value = stagingBoxes.value.filter((b) => b.sourceKey !== staged.sourceKey)
    plannedMoves.value = [
      ...plannedMoves.value,
      {
        sourceKey: staged.sourceKey,
        targetKey,
        source: staged,
        targetRef: { ...targetRef },
        targetBoxName: ctx.box.name,
        targetPath: ctx.path,
      },
    ]
    activeStagedKey.value = stagingBoxes.value[0]?.sourceKey ?? null
    appStore.showNotification(`已暂定将 ${staged.boxName} 放入 ${ctx.path}`, 'info')
    return true
  }

  function handleRelocateBoxClick(payload: Freezer3DRelocateBoxClickPayload): void {
    if (!relocateMode.value) return
    const clickedRef: BoxLocationRef = {
      freezer_id: payload.freezerId,
      shelf_id: payload.shelfId,
      cabinet_id: payload.cabinetId,
      drawer_id: payload.drawerId,
      box_id: payload.boxId,
    }
    const clickedKey = buildRelocateSlotKey(clickedRef)

    // 1. 点击已落位的目标槽位 -> 撤回暂存区重新选择目标
    const existingPlaced = plannedMoves.value.find((m) => m.targetKey === clickedKey)
    if (existingPlaced) {
      unplacePlannedMove(existingPlaced.sourceKey)
      return
    }

    // 2. 点击未取出的有样本实体盒 -> 取出到暂存区
    const ctx = findSlotContext(clickedRef)
    if (!ctx) return
    const slotOriginallyOccupied = !ctx.originallyEmpty
    const slotStillOccupied = slotOriginallyOccupied && !isKeyAlreadyRemovedFromOrigin(clickedKey)
    if (slotStillOccupied) {
      takeBoxToStaging(clickedRef)
      return
    }

    // 3. 点击空槽位（原本空或已取出腾空）-> 将当前手持盒放入
    const held = activeStagedBox.value
    if (held) {
      placeStagedBoxIntoSlot(held, clickedRef)
    } else {
      appStore.showNotification('暂存区暂无待放冻存盒，请先点击有样本的实体盒取出', 'info')
    }
  }

  function takeDrawerBoxesToStaging(
    freezer: Freezer | null,
    shelf: FreezerShelf | null,
    cabinet: FreezerCabinet | null,
    drawer: FreezerDrawer | null,
  ): void {
    if (!freezer || !shelf || !cabinet || !drawer) return
    let taken = 0
    for (const bx of drawer.boxes) {
      const ref: BoxLocationRef = {
        freezer_id: freezer.id,
        shelf_id: shelf.id,
        cabinet_id: cabinet.id,
        drawer_id: drawer.id,
        box_id: bx.id,
      }
      const key = buildRelocateSlotKey(ref)
      const emptyOrigin = isSlotBoxOriginallyEmpty(freezer.id, bx)
      if (!emptyOrigin && !isKeyAlreadyRemovedFromOrigin(key)) {
        if (takeBoxToStaging(ref, true)) {
          taken += 1
        }
      }
    }
    if (taken > 0) {
      appStore.showNotification(`已从 ${drawer.name} 取出 ${taken} 个实体盒至暂存区`, 'info')
    } else {
      appStore.showNotification(`${drawer.name} 内暂无可取出的实体盒`, 'info')
    }
  }

  function placeStagedBoxesIntoDrawer(
    freezer: Freezer | null,
    shelf: FreezerShelf | null,
    cabinet: FreezerCabinet | null,
    drawer: FreezerDrawer | null,
  ): void {
    if (!freezer || !shelf || !cabinet || !drawer) return
    if (stagingBoxes.value.length === 0) {
      appStore.showNotification('暂存区当前没有待放入的冻存盒', 'info')
      return
    }

    const queue = [...stagingBoxes.value]
    let placedCount = 0
    for (const bx of drawer.boxes) {
      if (queue.length === 0) break
      const ref: BoxLocationRef = {
        freezer_id: freezer.id,
        shelf_id: shelf.id,
        cabinet_id: cabinet.id,
        drawer_id: drawer.id,
        box_id: bx.id,
      }
      const key = buildRelocateSlotKey(ref)
      if (!isSlotAvailableForDrop(key, ref)) continue
      const nextStaged = queue.shift()
      if (nextStaged && placeStagedBoxIntoSlot(nextStaged, ref)) {
        placedCount += 1
      }
    }

    if (placedCount > 0) {
      appStore.showNotification(`已将 ${placedCount} 盒顺序放置到 ${drawer.name} 空槽位`, 'info')
    } else {
      appStore.showNotification(`${drawer.name} 当前没有可用空槽位`, 'warning')
    }
  }

  function toMovePairs(): BoxMovePair[] {
    return plannedMoves.value.map((m) => ({
      source: { ...m.source.ref },
      target: { ...m.targetRef },
    }))
  }

  async function commitRelocateMoves(): Promise<boolean> {
    if (committingRelocate.value) return false
    const pendingPhysicalCount = stagingBoxes.value.filter((b) => b.kind === 'physical').length
    if (pendingPhysicalCount > 0) {
      appStore.showNotification(
        `暂存区还有 ${pendingPhysicalCount} 个已取出实体盒未放入新位置（请先放置好或点「放回原位」）`,
        'warning',
      )
      return false
    }
    const moves = toMovePairs()
    if (moves.length === 0) {
      appStore.showNotification('暂无已放置的新位置变更', 'info')
      return false
    }

    committingRelocate.value = true
    try {
      const res = await getBridge().commitMoveFreezerBoxes({
        moves,
        mode: 'move',
      })
      if (!res || res.ok === false || res.success === false) {
        appStore.showNotification(res?.error || '保存 3D 挪盒变更失败', 'error')
        return false
      }
      await strain.initFromDatabase(true)
      appStore.showNotification(
        `3D 挪盒已保存：迁移 ${res.moved_box_count} 个冻存盒（${res.updated_record_count} 条记录）`,
        'success',
      )
      exitRelocateMode()
      options.onCommitted()
      return true
    } catch (err) {
      const msg = err instanceof Error ? err.message : '保存 3D 挪盒异常'
      appStore.showNotification(msg, 'error')
      logger.error('3D 直接挪盒提交异常:', err)
      return false
    } finally {
      committingRelocate.value = false
    }
  }

  function getRelocateHoverHint(hover: Freezer3DHoverInfo | null): string | null {
    if (!relocateMode.value || !hover || hover.kind !== 'box' || !hover.boxId) {
      return null
    }
    const key = buildRelocateSlotKey({
      freezer_id: hover.freezerId,
      shelf_id: hover.shelfId ?? '',
      cabinet_id: hover.cabinetId ?? '',
      drawer_id: hover.drawerId ?? '',
      box_id: hover.boxId,
    })
    const placed = plannedMoves.value.find((m) => m.targetKey === key)
    if (placed) {
      return `预放位置（原 ${placed.source.boxName}）· 点击撤回暂存区`
    }
    const isVacated = relocateOverlay.value.vacatedSourceKeys.has(key)
    const isEmptyNow = isVacated || (hover.occupiedCount ?? 0) === 0
    if (isEmptyNow) {
      if (activeStagedBox.value) {
        if (activeStagedBox.value.kind === 'unplaced_new') {
          return `空槽位 · 点击将新增盒「${activeStagedBox.value.boxName}」放入此空槽`
        }
        if (activeStagedBox.value.sourceKey === key) {
          return `原槽位 · 点击放回 ${activeStagedBox.value.boxName}`
        }
        return `空槽位 · 点击将暂存区「${activeStagedBox.value.boxName}」放入此处`
      }
      return '空槽位 · 请先点击其他实体盒取出到暂存区'
    }
    return `3D 挪盒模式 · 点击取出「${hover.boxName || hover.boxId}」到暂存区`
  }

  return {
    relocateMode,
    stagingBoxes,
    activeStagedKey,
    activeStagedBox,
    plannedMoves,
    committingRelocate,
    hasPendingPhysicalStaged,
    canCommitRelocate,
    canReturnAll,
    relocateOverlay,
    enterRelocateMode,
    exitRelocateMode,
    takeBoxToStaging,
    setActiveStagedKey,
    returnStagedBoxToOrigin,
    unplacePlannedMove,
    returnAllToOrigin,
    handleRelocateBoxClick,
    takeDrawerBoxesToStaging,
    placeStagedBoxesIntoDrawer,
    commitRelocateMoves,
    toMovePairs,
    getRelocateHoverHint,
  }
}
