/**
 * useMoveBoxesModal - 物理冻存盒挪盒与互换位置工作台组合式逻辑
 * 支持单盒或批量多盒取出、跨冰箱/跨架/跨抽屉迁移、目标连续空槽位自动顺延与单盒互换。
 */
import { computed, ref, watch } from 'vue'
import { getBridge } from '../../../bridge'
import type {
  BoxLocationRef,
  BoxMoveMode,
  BoxMovePair,
  BoxMovePreviewItem,
  BoxMovePreviewResponse,
  BoxMoveCommitResponse,
  PreservationTourStop,
} from '../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../stores/app'
import { useStrainStore } from '../../../stores/strain'
import type {
  Freezer,
  FreezerCabinet,
  FreezerDrawer,
  FreezerShelf,
} from '../../../stores/strain/types'
import { createLogger } from '../../../utils/logger'

const logger = createLogger('MoveBoxesModal')

export interface FlattenedPhysicalBox {
  key: string
  kind: 'physical' | 'unplaced_new'
  ref: BoxLocationRef
  freezerName: string
  shelfName: string
  cabinetName: string
  drawerName: string
  boxName: string
  occupiedCount: number
  totalCount: number
  sampleCount: number
  pathDisplay: string
}

export function boxRefKey(ref: BoxLocationRef): string {
  const logicalCode = String(ref.logical_box_code || '').trim().toUpperCase()
  if (!String(ref.freezer_id || '').trim() && logicalCode) {
    return `unplaced::${logicalCode}`
  }
  return [
    ref.freezer_id.trim(),
    ref.shelf_id.trim(),
    ref.cabinet_id.trim(),
    ref.drawer_id.trim(),
    ref.box_id.trim(),
  ].join('|')
}

function isSameBoxRef(a: BoxLocationRef, b: BoxLocationRef): boolean {
  return boxRefKey(a) === boxRefKey(b)
}

export function useMoveBoxesModal(options: {
  getOpen: () => boolean
  getInitialBoxes: () => BoxLocationRef[]
  getInitialFreezerId: () => string | null | undefined
  onClose: () => void
}) {
  const strain = useStrainStore()
  const appStore = useAppStore()

  // 源列表筛选状态
  const filterFreezerId = ref('')
  const filterCabinetId = ref('')
  const filterKeyword = ref('')
  const onlyOccupiedSource = ref(true)

  // 源多选状态
  const selectedSourceKeys = ref<string[]>([])
  const sourceAnchorKey = ref<string | null>(null)

  // 目标分配状态
  const batchTargetFreezerId = ref('')
  const batchTargetShelfId = ref('')
  const batchTargetCabinetId = ref('')
  const batchTargetDrawerId = ref('')
  const targetBySourceKey = ref<Record<string, BoxLocationRef>>({})
  const moveMode = ref<BoxMoveMode>('move')

  // 预检与提交状态
  const loadingPreview = ref(false)
  const committing = ref(false)
  const previewResult = ref<BoxMovePreviewResponse | null>(null)
  const commitResult = ref<BoxMoveCommitResponse | null>(null)
  const previewError = ref('')

  // 统计每盒对应的记录数（结合 positions 与 records）
  const recordCountByBoxKey = computed<Map<string, number>>(() => {
    const map = new Map<string, number>()
    for (const rec of strain.records) {
      const fId = String(rec.freezerId || '').trim()
      const bId = String(rec.boxId || '').trim()
      if (!fId || !bId) continue
      const shortKey = `${fId}|${bId}`
      map.set(shortKey, (map.get(shortKey) ?? 0) + 1)
    }
    return map
  })

  // 物理槽位集合（仅用于目标空槽查找与物理源列表）
  const flattenedBoxes = computed<FlattenedPhysicalBox[]>(() => {
    const list: FlattenedPhysicalBox[] = []
    for (const freezer of strain.freezers) {
      for (const shelf of freezer.shelves || []) {
        for (const cabinet of shelf.cabinets || []) {
          for (const drawer of cabinet.drawers || []) {
            for (const box of drawer.boxes || []) {
              const positions = box.positions || []
              const occupiedPositions = positions.filter((p) => p.occupied)
              const occupiedCount = occupiedPositions.length
              const totalCount = positions.length || box.rows * box.cols
              const sampleIds = new Set(
                occupiedPositions.map((p) => p.sampleId).filter((id): id is string => Boolean(id)),
              )
              const recByShort = recordCountByBoxKey.value.get(`${freezer.id}|${box.id}`) ?? 0
              const sampleCount = Math.max(sampleIds.size, recByShort)
              const boxRef: BoxLocationRef = {
                freezer_id: freezer.id,
                shelf_id: shelf.id,
                cabinet_id: cabinet.id,
                drawer_id: drawer.id,
                box_id: box.id,
              }
              list.push({
                key: boxRefKey(boxRef),
                kind: 'physical',
                ref: boxRef,
                freezerName: freezer.name,
                shelfName: shelf.name,
                cabinetName: cabinet.name,
                drawerName: drawer.name,
                boxName: box.name,
                occupiedCount,
                totalCount,
                sampleCount,
                pathDisplay: `${freezer.name} / ${shelf.name} / ${cabinet.name} / ${drawer.name} / ${box.name}`,
              })
            }
          }
        }
      }
    }
    return list
  })

  // 已申领属下待手动分配的新增逻辑盒（置顶展示，不可作为目标槽位）
  const pendingUnplacedSourceBoxes = computed<FlattenedPhysicalBox[]>(() => {
    return strain.pendingUnplacedBoxes.map((item) => {
      const boxRef: BoxLocationRef = {
        freezer_id: '',
        shelf_id: '',
        cabinet_id: '',
        drawer_id: '',
        box_id: '',
        logical_box_code: item.logicalBoxCode,
      }
      return {
        key: boxRefKey(boxRef),
        kind: 'unplaced_new',
        ref: boxRef,
        freezerName: '待手动分配',
        shelfName: '',
        cabinetName: item.genusCode || '',
        drawerName: '',
        boxName: item.logicalBoxCode,
        occupiedCount: item.tubeCount,
        totalCount: Math.max(100, item.tubeCount),
        sampleCount: item.sampleCount,
        pathDisplay: '待手动分配（未入冰箱）',
      }
    })
  })

  const pendingUnplacedCount = computed(() => pendingUnplacedSourceBoxes.value.length)

  const allSourceBoxes = computed<FlattenedPhysicalBox[]>(() => [
    ...pendingUnplacedSourceBoxes.value,
    ...flattenedBoxes.value,
  ])

  const boxEntryByKey = computed<Map<string, FlattenedPhysicalBox>>(() => {
    const map = new Map<string, FlattenedPhysicalBox>()
    for (const item of allSourceBoxes.value) {
      map.set(item.key, item)
    }
    return map
  })

  const sourceCabinetOptions = computed<Array<{ id: string; label: string }>>(() => {
    const opts: Array<{ id: string; label: string }> = []
    const targetFreezers = filterFreezerId.value
      ? strain.freezers.filter((f) => f.id === filterFreezerId.value)
      : strain.freezers
    for (const f of targetFreezers) {
      for (const s of f.shelves || []) {
        for (const c of s.cabinets || []) {
          opts.push({
            id: c.id,
            label: `${f.name} · ${s.name} · ${c.name}`,
          })
        }
      }
    }
    return opts
  })

  const filteredSourceBoxes = computed<FlattenedPhysicalBox[]>(() => {
    const kw = filterKeyword.value.trim().toLowerCase()
    const selectedSet = new Set(selectedSourceKeys.value)
    return allSourceBoxes.value.filter((item) => {
      if (item.kind === 'unplaced_new') {
        if (filterFreezerId.value || filterCabinetId.value) return selectedSet.has(item.key)
        if (kw) {
          const hay = `${item.boxName} ${item.cabinetName} 待手动分配 新增`.toLowerCase()
          return hay.includes(kw)
        }
        return true
      }
      if (filterFreezerId.value && item.ref.freezer_id !== filterFreezerId.value) return false
      if (filterCabinetId.value && item.ref.cabinet_id !== filterCabinetId.value) return false
      if (
        onlyOccupiedSource.value &&
        item.occupiedCount === 0 &&
        item.sampleCount === 0 &&
        !selectedSet.has(item.key)
      ) {
        return false
      }
      if (kw) {
        const hay = `${item.boxName} ${item.cabinetName} ${item.drawerName} ${item.freezerName}`.toLowerCase()
        if (!hay.includes(kw)) return false
      }
      return true
    })
  })

  const hasUnplacedInSelection = computed(() =>
    selectedSourceEntries.value.some((entry) => entry.kind === 'unplaced_new'),
  )

  const selectedSourceEntries = computed<FlattenedPhysicalBox[]>(() => {
    const list: FlattenedPhysicalBox[] = []
    for (const key of selectedSourceKeys.value) {
      const entry = boxEntryByKey.value.get(key)
      if (entry) list.push(entry)
    }
    return list
  })

  // 批量目标级联列表
  const batchTargetFreezer = computed<Freezer | null>(
    () => strain.freezers.find((f) => f.id === batchTargetFreezerId.value) ?? null,
  )
  const batchTargetShelves = computed<FreezerShelf[]>(
    () => batchTargetFreezer.value?.shelves ?? [],
  )
  const batchTargetShelf = computed<FreezerShelf | null>(
    () => batchTargetShelves.value.find((s) => s.id === batchTargetShelfId.value) ?? null,
  )
  const batchTargetCabinets = computed<FreezerCabinet[]>(
    () => batchTargetShelf.value?.cabinets ?? [],
  )
  const batchTargetCabinet = computed<FreezerCabinet | null>(
    () => batchTargetCabinets.value.find((c) => c.id === batchTargetCabinetId.value) ?? null,
  )
  const batchTargetDrawers = computed<FreezerDrawer[]>(
    () => batchTargetCabinet.value?.drawers ?? [],
  )

  function getFreezerShelves(freezerId: string): FreezerShelf[] {
    return strain.freezers.find((f) => f.id === freezerId)?.shelves ?? []
  }

  function getShelfCabinets(freezerId: string, shelfId: string): FreezerCabinet[] {
    return getFreezerShelves(freezerId).find((s) => s.id === shelfId)?.cabinets ?? []
  }

  function getCabinetDrawers(freezerId: string, shelfId: string, cabinetId: string): FreezerDrawer[] {
    return getShelfCabinets(freezerId, shelfId).find((c) => c.id === cabinetId)?.drawers ?? []
  }

  function getDrawerBoxes(
    freezerId: string,
    shelfId: string,
    cabinetId: string,
    drawerId: string,
  ): Array<{ id: string; name: string; occupiedCount: number; totalCount: number }> {
    const drawer = getCabinetDrawers(freezerId, shelfId, cabinetId).find((d) => d.id === drawerId)
    return (drawer?.boxes ?? []).map((b) => {
      const positions = b.positions ?? []
      return {
        id: b.id,
        name: b.name,
        occupiedCount: positions.filter((p) => p.occupied).length,
        totalCount: positions.length || b.rows * b.cols,
      }
    })
  }

  function findFirstFreeBoxInRange(
    excludeKeys: Set<string>,
    preferredFreezerId?: string,
    preferredShelfId?: string,
    preferredCabinetId?: string,
    preferredDrawerId?: string,
  ): BoxLocationRef | null {
    const ordered: FlattenedPhysicalBox[] = []
    const tail: FlattenedPhysicalBox[] = []

    for (const item of flattenedBoxes.value) {
      const matchFreezer = !preferredFreezerId || item.ref.freezer_id === preferredFreezerId
      const matchShelf = !preferredShelfId || item.ref.shelf_id === preferredShelfId
      const matchCabinet = !preferredCabinetId || item.ref.cabinet_id === preferredCabinetId
      const matchDrawer = !preferredDrawerId || item.ref.drawer_id === preferredDrawerId
      if (matchFreezer && matchShelf && matchCabinet && matchDrawer) {
        ordered.push(item)
      } else if (matchFreezer) {
        tail.push(item)
      }
    }

    const candidates = [...ordered, ...tail, ...flattenedBoxes.value]
    for (const item of candidates) {
      if (excludeKeys.has(item.key)) continue
      if (item.occupiedCount === 0 && item.sampleCount === 0) {
        return { ...item.ref }
      }
    }
    return null
  }

  function autoAssignTargets(preferCascade = true): void {
    if (selectedSourceKeys.value.length === 0) return

    const sourceSet = new Set(selectedSourceKeys.value)
    const claimedTargets = new Set<string>(sourceSet)
    const nextMap: Record<string, BoxLocationRef> = {}

    const prefF = preferCascade ? batchTargetFreezerId.value : undefined
    const prefS = preferCascade ? batchTargetShelfId.value : undefined
    const prefC = preferCascade ? batchTargetCabinetId.value : undefined
    const prefD = preferCascade ? batchTargetDrawerId.value : undefined

    // 构建目标顺序队列：先从选定位置向后，再落回全库剩余空盒位
    const inScope: FlattenedPhysicalBox[] = []
    const inFreezerRest: FlattenedPhysicalBox[] = []
    const globalRest: FlattenedPhysicalBox[] = []

    let started = !prefD && !prefC && !prefS
    for (const item of flattenedBoxes.value) {
      const sameF = !prefF || item.ref.freezer_id === prefF
      const sameS = !prefS || item.ref.shelf_id === prefS
      const sameC = !prefC || item.ref.cabinet_id === prefC
      const sameD = !prefD || item.ref.drawer_id === prefD
      if (!started && sameF && sameS && sameC && sameD) {
        started = true
      }
      if (started && sameF && (!prefC || sameC)) {
        inScope.push(item)
      } else if (sameF) {
        inFreezerRest.push(item)
      } else {
        globalRest.push(item)
      }
    }

    const pool = [...inScope, ...inFreezerRest, ...globalRest]
    let assignedCount = 0

    for (const srcKey of selectedSourceKeys.value) {
      let picked: BoxLocationRef | null = null
      for (const candidate of pool) {
        if (claimedTargets.has(candidate.key)) continue
        if (candidate.occupiedCount === 0 && candidate.sampleCount === 0) {
          picked = { ...candidate.ref }
          claimedTargets.add(candidate.key)
          break
        }
      }
      if (!picked) {
        picked = findFirstFreeBoxInRange(claimedTargets, prefF, prefS, prefC, prefD)
        if (picked) {
          claimedTargets.add(boxRefKey(picked))
        }
      }
      if (picked) {
        nextMap[srcKey] = picked
        assignedCount += 1
      }
    }

    targetBySourceKey.value = nextMap
    if (assignedCount < selectedSourceKeys.value.length) {
      appStore.showNotification(
        `仅找到 ${assignedCount} / ${selectedSourceKeys.value.length} 个空物理盒位，请手动调整剩余目标或使用互换模式`,
        'warning',
      )
    } else if (preferCascade) {
      appStore.showNotification(`已为 ${assignedCount} 个冻存盒依次匹配空槽位`, 'info')
    }
    void runPreview()
  }

  function ensureTargetInitializedForSource(srcKey: string): void {
    if (targetBySourceKey.value[srcKey]) return
    const usedKeys = new Set<string>([
      ...selectedSourceKeys.value,
      ...Object.values(targetBySourceKey.value).map(boxRefKey),
    ])
    const found = findFirstFreeBoxInRange(
      usedKeys,
      batchTargetFreezerId.value || filterFreezerId.value || undefined,
      batchTargetShelfId.value || undefined,
      batchTargetCabinetId.value || undefined,
      batchTargetDrawerId.value || undefined,
    )
    if (found) {
      targetBySourceKey.value = {
        ...targetBySourceKey.value,
        [srcKey]: found,
      }
    } else {
      const entry = boxEntryByKey.value.get(srcKey)
      if (entry && entry.kind === 'physical') {
        targetBySourceKey.value = {
          ...targetBySourceKey.value,
          [srcKey]: { ...entry.ref },
        }
      }
    }
  }

  function toggleSourceSelection(boxKey: string, event?: MouseEvent): void {
    const current = new Set(selectedSourceKeys.value)
    if (event?.shiftKey && sourceAnchorKey.value) {
      const orderedKeys = filteredSourceBoxes.value.map((b) => b.key)
      const fromIdx = orderedKeys.indexOf(sourceAnchorKey.value)
      const toIdx = orderedKeys.indexOf(boxKey)
      if (fromIdx !== -1 && toIdx !== -1) {
        const start = Math.min(fromIdx, toIdx)
        const end = Math.max(fromIdx, toIdx)
        for (let i = start; i <= end; i += 1) {
          const k = orderedKeys[i]
          if (k) current.add(k)
        }
        selectedSourceKeys.value = Array.from(current)
        sourceAnchorKey.value = boxKey
        for (const k of selectedSourceKeys.value) {
          ensureTargetInitializedForSource(k)
        }
        if (selectedSourceKeys.value.length !== 1 && moveMode.value === 'swap') {
          moveMode.value = 'move'
        }
        void runPreview()
        return
      }
    }

    if (current.has(boxKey)) {
      current.delete(boxKey)
      const nextTargets = { ...targetBySourceKey.value }
      delete nextTargets[boxKey]
      targetBySourceKey.value = nextTargets
    } else {
      current.add(boxKey)
    }

    selectedSourceKeys.value = Array.from(current)
    sourceAnchorKey.value = boxKey
    for (const k of selectedSourceKeys.value) {
      ensureTargetInitializedForSource(k)
    }
    if (selectedSourceKeys.value.length !== 1 && moveMode.value === 'swap') {
      moveMode.value = 'move'
    }
    void runPreview()
  }

  function selectAllFilteredSources(): void {
    const keys = filteredSourceBoxes.value.map((b) => b.key)
    selectedSourceKeys.value = keys
    if (keys.length !== 1 && moveMode.value === 'swap') {
      moveMode.value = 'move'
    }
    for (const k of keys) {
      ensureTargetInitializedForSource(k)
    }
    void runPreview()
  }

  function invertFilteredSources(): void {
    const current = new Set(selectedSourceKeys.value)
    for (const item of filteredSourceBoxes.value) {
      if (current.has(item.key)) current.delete(item.key)
      else current.add(item.key)
    }
    selectedSourceKeys.value = Array.from(current)
    if (selectedSourceKeys.value.length !== 1 && moveMode.value === 'swap') {
      moveMode.value = 'move'
    }
    for (const k of selectedSourceKeys.value) {
      ensureTargetInitializedForSource(k)
    }
    void runPreview()
  }

  function selectAllPendingUnplacedSources(): void {
    const keys = pendingUnplacedSourceBoxes.value.map((b) => b.key)
    if (keys.length === 0) return
    filterFreezerId.value = ''
    filterCabinetId.value = ''
    selectedSourceKeys.value = keys
    sourceAnchorKey.value = keys[keys.length - 1] ?? null
    moveMode.value = 'move'
    autoAssignTargets(true)
  }

  function clearSelectedSources(): void {
    selectedSourceKeys.value = []
    sourceAnchorKey.value = null
    targetBySourceKey.value = {}
    moveMode.value = 'move'
    previewResult.value = null
    previewError.value = ''
  }

  function updateRowTargetFreezer(srcKey: string, freezerId: string): void {
    const shelves = getFreezerShelves(freezerId)
    const firstShelf = shelves[0]
    const firstCab = firstShelf?.cabinets?.[0]
    const firstDrawer = firstCab?.drawers?.[0]
    const firstBox = firstDrawer?.boxes?.[0]
    targetBySourceKey.value = {
      ...targetBySourceKey.value,
      [srcKey]: {
        freezer_id: freezerId,
        shelf_id: firstShelf?.id || '',
        cabinet_id: firstCab?.id || '',
        drawer_id: firstDrawer?.id || '',
        box_id: firstBox?.id || '',
      },
    }
    void runPreview()
  }

  function updateRowTargetShelf(srcKey: string, shelfId: string): void {
    const cur = targetBySourceKey.value[srcKey]
    if (!cur) return
    const cabs = getShelfCabinets(cur.freezer_id, shelfId)
    const firstCab = cabs[0]
    const firstDrawer = firstCab?.drawers?.[0]
    const firstBox = firstDrawer?.boxes?.[0]
    targetBySourceKey.value = {
      ...targetBySourceKey.value,
      [srcKey]: {
        ...cur,
        shelf_id: shelfId,
        cabinet_id: firstCab?.id || '',
        drawer_id: firstDrawer?.id || '',
        box_id: firstBox?.id || '',
      },
    }
    void runPreview()
  }

  function updateRowTargetCabinet(srcKey: string, cabinetId: string): void {
    const cur = targetBySourceKey.value[srcKey]
    if (!cur) return
    const drawers = getCabinetDrawers(cur.freezer_id, cur.shelf_id, cabinetId)
    const firstDrawer = drawers[0]
    const firstBox = firstDrawer?.boxes?.[0]
    targetBySourceKey.value = {
      ...targetBySourceKey.value,
      [srcKey]: {
        ...cur,
        cabinet_id: cabinetId,
        drawer_id: firstDrawer?.id || '',
        box_id: firstBox?.id || '',
      },
    }
    void runPreview()
  }

  function updateRowTargetDrawer(srcKey: string, drawerId: string): void {
    const cur = targetBySourceKey.value[srcKey]
    if (!cur) return
    const boxes = getDrawerBoxes(cur.freezer_id, cur.shelf_id, cur.cabinet_id, drawerId)
    targetBySourceKey.value = {
      ...targetBySourceKey.value,
      [srcKey]: {
        ...cur,
        drawer_id: drawerId,
        box_id: boxes[0]?.id || '',
      },
    }
    void runPreview()
  }

  function updateRowTargetBox(srcKey: string, boxId: string): void {
    const cur = targetBySourceKey.value[srcKey]
    if (!cur) return
    targetBySourceKey.value = {
      ...targetBySourceKey.value,
      [srcKey]: {
        ...cur,
        box_id: boxId,
      },
    }
    void runPreview()
  }

  function handleBatchFreezerChange(freezerId: string): void {
    batchTargetFreezerId.value = freezerId
    const shelves = getFreezerShelves(freezerId)
    const s = shelves[0]
    batchTargetShelfId.value = s?.id || ''
    const c = s?.cabinets?.[0]
    batchTargetCabinetId.value = c?.id || ''
    const d = c?.drawers?.[0]
    batchTargetDrawerId.value = d?.id || ''
  }

  function handleBatchShelfChange(shelfId: string): void {
    batchTargetShelfId.value = shelfId
    const cabs = getShelfCabinets(batchTargetFreezerId.value, shelfId)
    const c = cabs[0]
    batchTargetCabinetId.value = c?.id || ''
    const d = c?.drawers?.[0]
    batchTargetDrawerId.value = d?.id || ''
  }

  function handleBatchCabinetChange(cabinetId: string): void {
    batchTargetCabinetId.value = cabinetId
    const drawers = getCabinetDrawers(
      batchTargetFreezerId.value,
      batchTargetShelfId.value,
      cabinetId,
    )
    batchTargetDrawerId.value = drawers[0]?.id || ''
  }

  function buildMovesPayload(): BoxMovePair[] {
    const moves: BoxMovePair[] = []
    for (const srcKey of selectedSourceKeys.value) {
      const entry = boxEntryByKey.value.get(srcKey)
      const target = targetBySourceKey.value[srcKey]
      if (!entry || !target || !target.box_id) continue
      moves.push({
        source: { ...entry.ref },
        target: { ...target },
      })
    }
    return moves
  }

  async function runPreview(): Promise<void> {
    const moves = buildMovesPayload()
    if (moves.length === 0) {
      previewResult.value = null
      previewError.value = ''
      return
    }
    loadingPreview.value = true
    previewError.value = ''
    try {
      const res = await getBridge().previewMoveFreezerBoxes({
        moves,
        mode: moveMode.value,
      })
      if (res.success === false) {
        previewError.value = res.error || '挪盒预检失败'
        previewResult.value = null
      } else {
        previewResult.value = res
      }
    } catch (err) {
      previewError.value = err instanceof Error ? err.message : '挪盒预检请求异常'
      previewResult.value = null
      logger.warn('挪盒预检异常:', err)
    } finally {
      loadingPreview.value = false
    }
  }

  function switchToSwapMode(): void {
    if (selectedSourceKeys.value.length !== 1 || hasUnplacedInSelection.value) return
    moveMode.value = moveMode.value === 'swap' ? 'move' : 'swap'
    void runPreview()
  }

  watch(hasUnplacedInSelection, (hasUnplaced) => {
    if (hasUnplaced && moveMode.value === 'swap') {
      moveMode.value = 'move'
    }
  })

  const previewItemBySourceKey = computed<Record<string, BoxMovePreviewItem>>(() => {
    const map: Record<string, BoxMovePreviewItem> = {}
    for (const item of previewResult.value?.items ?? []) {
      map[boxRefKey(item.source)] = item
    }
    return map
  })

  const canConfirmMove = computed(() => {
    if (committing.value || loadingPreview.value) return false
    if (!previewResult.value) return false
    return Boolean(previewResult.value.can_commit && previewResult.value.items.length > 0)
  })

  async function handleConfirmMove(): Promise<void> {
    const moves = buildMovesPayload()
    if (moves.length === 0 || !canConfirmMove.value) return
    committing.value = true
    previewError.value = ''
    try {
      const res = await getBridge().commitMoveFreezerBoxes({
        moves,
        mode: moveMode.value,
      })
      if (res.success === false || res.ok === false) {
        const msg = res.error || '挪盒提交失败'
        previewError.value = msg
        appStore.showNotification(msg, 'error')
        return
      }
      commitResult.value = res
      await strain.initFromDatabase(true)
      strain.refreshFreezerOccupancy(false)
      appStore.showNotification(
        `挪盒完成：已迁移 ${res.moved_box_count} 个冻存盒（影响 ${res.updated_record_count} 条菌株记录）`,
        'success',
      )
    } catch (err) {
      const msg = err instanceof Error ? err.message : '挪盒提交请求异常'
      previewError.value = msg
      appStore.showNotification(msg, 'error')
      logger.error('挪盒提交异常:', err)
    } finally {
      committing.value = false
    }
  }

  function launchTourToMovedBoxes(): void {
    const stops: PreservationTourStop[] = commitResult.value?.physical_tour_stops ?? []
    if (stops.length === 0) {
      options.onClose()
      return
    }
    strain.requestLocateIn3D({
      mode: 'batch_tour',
      stops,
      title: moveMode.value === 'swap' ? '互换完成定位' : '挪盒完成定位',
    })
    options.onClose()
  }

  function initializeModalState(): void {
    commitResult.value = null
    previewResult.value = null
    previewError.value = ''
    moveMode.value = 'move'

    const prefFreezerId = options.getInitialFreezerId() || strain.activeFreezerId || strain.freezers[0]?.id || ''
    filterFreezerId.value = ''
    filterCabinetId.value = ''
    filterKeyword.value = ''
    handleBatchFreezerChange(prefFreezerId)

    const initial = options.getInitialBoxes()
    if (initial.length > 0) {
      const initialKeys: string[] = []
      let includesEmpty = false
      for (const refItem of initial) {
        const key = boxRefKey(refItem)
        const matched = boxEntryByKey.value.get(key)
        if (matched) {
          initialKeys.push(matched.key)
          if (matched.occupiedCount === 0 && matched.sampleCount === 0) {
            includesEmpty = true
          }
        }
      }
      onlyOccupiedSource.value = !includesEmpty
      selectedSourceKeys.value = initialKeys
      sourceAnchorKey.value = initialKeys[initialKeys.length - 1] ?? null
      if (initial[0]?.freezer_id) {
        handleBatchFreezerChange(initial[0].freezer_id)
      }
      autoAssignTargets(false)
    } else {
      onlyOccupiedSource.value = true
      selectedSourceKeys.value = []
      sourceAnchorKey.value = null
      targetBySourceKey.value = {}
    }
  }

  watch(
    () => options.getOpen(),
    (isOpen) => {
      if (isOpen) {
        initializeModalState()
      }
    },
    { immediate: true },
  )

  return {
    strain,
    filterFreezerId,
    filterCabinetId,
    filterKeyword,
    onlyOccupiedSource,
    selectedSourceKeys,
    batchTargetFreezerId,
    batchTargetShelfId,
    batchTargetCabinetId,
    batchTargetDrawerId,
    targetBySourceKey,
    moveMode,
    loadingPreview,
    committing,
    previewResult,
    commitResult,
    previewError,
    sourceCabinetOptions,
    pendingUnplacedCount,
    hasUnplacedInSelection,
    filteredSourceBoxes,
    selectedSourceEntries,
    batchTargetShelves,
    batchTargetCabinets,
    batchTargetDrawers,
    previewItemBySourceKey,
    canConfirmMove,
    getFreezerShelves,
    getShelfCabinets,
    getCabinetDrawers,
    getDrawerBoxes,
    isSameBoxRef,
    toggleSourceSelection,
    selectAllFilteredSources,
    selectAllPendingUnplacedSources,
    invertFilteredSources,
    clearSelectedSources,
    handleBatchFreezerChange,
    handleBatchShelfChange,
    handleBatchCabinetChange,
    autoAssignTargets,
    updateRowTargetFreezer,
    updateRowTargetShelf,
    updateRowTargetCabinet,
    updateRowTargetDrawer,
    updateRowTargetBox,
    switchToSwapMode,
    runPreview,
    handleConfirmMove,
    launchTourToMovedBoxes,
  }
}
