/**
 * useFreezerDetail - 冻存冰箱层级导航、占用率统计、拖拽框选与样本详情状态管理
 * 从 FreezerDetailPanel.vue 拆解而出，保持单一职责与完整响应式语义。
 */
import { computed, onMounted, onUnmounted, ref, toRaw, watch } from 'vue'
import { useI18n } from '../../../locales'
import { shouldSubmitOnEnter } from '../../../utils/ime'
import {
  useStrainStore,
  type Freezer,
  type FreezerBox,
  type FreezerCabinet,
  type FreezerDrawer,
  type FreezerShelf,
  type StrainRecord,
} from '../../../stores/strain'
import {
  extractLogicalBoxName,
  normalizeSlotLabel,
  parseTubeSlotLabels,
} from '../../../stores/strain/freezerNaming'
import { useAppStore } from '../../../stores/app'

export type FreezerBoxPosition = FreezerBox['positions'][number]
type StrainRecordCompat = StrainRecord & { freezer_id?: string; box_id?: string }

function findBoxInFreezer(freezer: Freezer, boxId: string): FreezerBox | null {
  const targetId = String(boxId || '').trim().toLowerCase()
  if (!targetId) return null
  for (const s of freezer.shelves) {
    for (const c of s.cabinets) {
      for (const d of c.drawers) {
        for (const b of d.boxes) {
          if (b.id.toLowerCase() === targetId) return b
        }
      }
    }
  }
  return null
}

function recordMatchesBox(
  record: StrainRecordCompat,
  freezerId: string,
  shelfId: string,
  cabinetId: string,
  drawerId: string,
  boxId: string,
  boxName?: string,
): boolean {
  const recFreezerId = String(record.freezerId || record.freezer_id || '').trim().toLowerCase()
  if (!recFreezerId || recFreezerId !== freezerId.trim().toLowerCase()) return false

  const rawRecBoxId = String(record.boxId || record.box_id || '').trim()
  const targetBoxId = String(boxId || '').trim().toLowerCase()
  if (rawRecBoxId && targetBoxId && rawRecBoxId.toLowerCase() === targetBoxId) {
    return true
  }

  const logicalName = extractLogicalBoxName(record.position, rawRecBoxId, record.metadata).toLowerCase()
  const targetBoxName = String(boxName || '').trim().toLowerCase()
  if (!logicalName || !targetBoxName || logicalName !== targetBoxName) return false

  if (record.shelfId && record.shelfId !== shelfId) return false
  if (record.cabinetId && record.cabinetId !== cabinetId) return false
  if (record.drawerId && record.drawerId !== drawerId) return false
  return true
}

export interface EntryPositionPayload {
  freezerId: string
  shelfId: string
  cabinetId: string
  drawerId: string
  boxId: string
  position: string
  selectedPositions?: string[]
}

export interface FocusLocationTarget {
  shelfId?: string
  cabinetId?: string
  drawerId?: string
  boxId?: string
}

export function useFreezerDetail() {
  const { t } = useI18n()
  const strain = useStrainStore()
  const appStore = useAppStore()

  // 层级导航状态
  const currentLevel = ref<'shelf' | 'cabinet' | 'drawer' | 'box'>('shelf')
  const selectedShelf = ref<FreezerShelf | null>(null)
  const selectedCabinet = ref<FreezerCabinet | null>(null)
  const selectedDrawer = ref<FreezerDrawer | null>(null)
  const activeBoxId = ref<string>('')

  // 对话框与悬停状态
  const showEntryDialog = ref(false)
  const showEditDialog = ref(false)
  const hoveredSample = ref<StrainRecord | null>(null)
  const entryPosition = ref<EntryPositionPayload | null>(null)

  // 拖拽多选状态
  const isSelecting = ref(false)
  const selectionStartIdx = ref<number | null>(null)
  const selectedIndices = ref<Set<number>>(new Set())

  // 架名与盒号内联改名状态
  const editingCabinetId = ref<string | null>(null)
  const editingCabinetName = ref('')
  const editingBoxId = ref<string | null>(null)
  const editingBoxName = ref('')

  const totalPositions = computed(() => {
    if (!strain.activeFreezer) return 0
    let total = 0
    for (const shelf of strain.activeFreezer.shelves) {
      for (const cabinet of shelf.cabinets) {
        for (const drawer of cabinet.drawers) {
          for (const box of drawer.boxes) {
            total += box.rows * box.cols
          }
        }
      }
    }
    return total
  })

  const activeBox = computed<FreezerBox | null>(() => {
    if (!selectedDrawer.value || !activeBoxId.value) return null
    return selectedDrawer.value.boxes.find((b) => b.id === activeBoxId.value) || null
  })

  function getTotalCabinets(): number {
    if (!strain.activeFreezer) return 0
    let total = 0
    for (const shelf of strain.activeFreezer.shelves) {
      total += shelf.cabinets.length
    }
    return total
  }

  function getTotalDrawers(): number {
    if (!strain.activeFreezer) return 0
    let total = 0
    for (const shelf of strain.activeFreezer.shelves) {
      for (const cabinet of shelf.cabinets) {
        total += cabinet.drawers.length
      }
    }
    return total
  }

  function getCabinetStats(shelf: FreezerShelf): string {
    let totalDrawers = 0
    let totalBoxes = 0
    for (const cabinet of shelf.cabinets) {
      totalDrawers += cabinet.drawers.length
      for (const drawer of cabinet.drawers) {
        totalBoxes += drawer.boxes.length
      }
    }
    return `${totalDrawers} 抽屉 · ${totalBoxes} 盒`
  }

  function getDrawerCount(cabinet: FreezerCabinet): number {
    return (cabinet.drawers || []).length
  }

  function getBoxUsedCountAndTotal(box: FreezerBox | null | undefined) {
    if (!box || !box.positions) return { used: 0, total: 0 }
    const total = box.rows * box.cols
    const used = box.positions.filter((p) => p.occupied).length
    return { used, total }
  }

  function getShelfUsage(shelf: FreezerShelf): number {
    let totalCount = 0
    let usedCount = 0
    shelf.cabinets.forEach((c) => {
      c.drawers.forEach((d) => {
        d.boxes.forEach((b) => {
          const stats = getBoxUsedCountAndTotal(b)
          totalCount += stats.total
          usedCount += stats.used
        })
      })
    })
    return totalCount > 0 ? (usedCount / totalCount) * 100 : 0
  }

  function getCabinetUsage(_shelfId: string, cabinet: FreezerCabinet): number {
    let totalCount = 0
    let usedCount = 0
    cabinet.drawers.forEach((d) => {
      d.boxes.forEach((b) => {
        const stats = getBoxUsedCountAndTotal(b)
        totalCount += stats.total
        usedCount += stats.used
      })
    })
    return totalCount > 0 ? (usedCount / totalCount) * 100 : 0
  }

  function getDrawerUsage(_shelfId: string, _cabinetId: string, drawer: FreezerDrawer): number {
    let totalCount = 0
    let usedCount = 0
    drawer.boxes.forEach((b) => {
      const stats = getBoxUsedCountAndTotal(b)
      totalCount += stats.total
      usedCount += stats.used
    })
    return totalCount > 0 ? (usedCount / totalCount) * 100 : 0
  }

  function getBoxUsage(_shelfId: string | undefined, _cabinetId: string | undefined, _drawerId: string | undefined, box: FreezerBox): number {
    const stats = getBoxUsedCountAndTotal(box)
    return stats.total > 0 ? (stats.used / stats.total) * 100 : 0
  }

  function isPositionOccupied(shelfId: string, cabinetId: string, drawerId: string, boxId: string, posLabel: string): boolean {
    if (!strain.activeFreezer) return false
    const targetSlot = normalizeSlotLabel(posLabel)
    if (!targetSlot) return false
    const box = findBoxInFreezer(strain.activeFreezer, boxId)
    if (box) {
      const posObj = box.positions.find((p) => normalizeSlotLabel(p.label) === targetSlot)
      if (posObj?.occupied) return true
    }
    return getSampleByPosition(strain.activeFreezer.id, shelfId, cabinetId, drawerId, boxId, posLabel) !== null
  }

  function getBoxUsedCount(box: FreezerBox | null | undefined): number {
    if (!box || !box.positions) return 0
    return box.positions.filter((p) => p.occupied).length
  }

  function getSteppedUsage(percentage: number): number {
    if (percentage <= 0) return 0
    const stepped = Math.ceil(percentage / 5) * 5
    return Math.min(stepped, 100)
  }

  function getUsageLevel(percentage: number): string {
    if (percentage >= 80) return 'high'
    if (percentage >= 50) return 'medium'
    if (percentage > 0) return 'low'
    return 'empty'
  }

  function selectShelf(shelf: FreezerShelf) {
    selectedShelf.value = shelf
    selectedCabinet.value = null
    selectedDrawer.value = null
    currentLevel.value = 'cabinet'
  }

  function selectCabinet(cabinet: FreezerCabinet) {
    selectedCabinet.value = cabinet
    selectedDrawer.value = null
    currentLevel.value = 'drawer'
  }

  function selectDrawer(drawer: FreezerDrawer) {
    selectedDrawer.value = drawer
    currentLevel.value = 'box'
    hoveredSample.value = null
    if (drawer.boxes.length > 0 && drawer.boxes[0]) {
      activeBoxId.value = drawer.boxes[0].id
    }
    selectedIndices.value.clear()
  }

  function handlePositionHover(position: FreezerBoxPosition | null | undefined, _box?: FreezerBox | null) {
    if (position?.sampleId) {
      hoveredSample.value = strain.records.find((r) => r.id === position.sampleId) || null
    } else {
      hoveredSample.value = null
    }
  }

  function getFilteredMetadata(metadata: Record<string, unknown> | null | undefined): Record<string, unknown> {
    if (!metadata) return {}
    const excludeKeys = ['description', 'notes', 'storageDate', 'isExpression']
    const filtered: Record<string, unknown> = {}
    Object.keys(metadata).forEach((key) => {
      if (!excludeKeys.includes(key) && metadata[key]) {
        filtered[key] = metadata[key]
      }
    })
    return filtered
  }

  function translateMetadataKey(key: string): string {
    return t(`metadata.${key}`)
  }

  function navigateToLevel(level: 'shelf' | 'cabinet' | 'drawer' | 'box') {
    currentLevel.value = level
    if (level === 'shelf') {
      selectedShelf.value = null
      selectedCabinet.value = null
      selectedDrawer.value = null
      activeBoxId.value = ''
    } else if (level === 'cabinet' && selectedShelf.value) {
      selectedCabinet.value = null
      selectedDrawer.value = null
      activeBoxId.value = ''
    } else if (level === 'drawer' && selectedCabinet.value) {
      selectedDrawer.value = null
      activeBoxId.value = ''
    }
  }

  function focusLocation(loc?: FocusLocationTarget | null) {
    updateBoxOccupancy()
    const freezer = strain.activeFreezer
    if (!freezer || !loc) {
      navigateToLevel('shelf')
      return
    }

    let shelf = loc.shelfId ? freezer.shelves.find((s) => s.id === loc.shelfId) || null : null
    let cabinet = shelf && loc.cabinetId ? shelf.cabinets.find((c) => c.id === loc.cabinetId) || null : null
    let drawer = cabinet && loc.drawerId ? cabinet.drawers.find((d) => d.id === loc.drawerId) || null : null

    if (!shelf && loc.boxId) {
      for (const s of freezer.shelves) {
        for (const c of s.cabinets) {
          for (const d of c.drawers) {
            if (d.boxes.some((b) => b.id === loc.boxId)) {
              shelf = s
              cabinet = c
              drawer = d
              break
            }
          }
          if (drawer) break
        }
        if (drawer) break
      }
    }

    if (!shelf) {
      navigateToLevel('shelf')
      return
    }

    selectedShelf.value = shelf
    if (!cabinet) {
      selectedCabinet.value = null
      selectedDrawer.value = null
      activeBoxId.value = ''
      currentLevel.value = 'cabinet'
      return
    }

    selectedCabinet.value = cabinet
    if (!drawer) {
      selectedDrawer.value = null
      activeBoxId.value = ''
      currentLevel.value = 'drawer'
      return
    }

    selectedDrawer.value = drawer
    hoveredSample.value = null
    selectedIndices.value.clear()
    currentLevel.value = 'box'
    if (loc.boxId && drawer.boxes.some((b) => b.id === loc.boxId)) {
      activeBoxId.value = loc.boxId
    } else {
      activeBoxId.value = drawer.boxes[0]?.id || ''
    }
  }

  function handlePositionLeftClick(position: FreezerBoxPosition, box: FreezerBox) {
    if (selectedIndices.value.size > 1) return

    if (position?.sampleId) {
      const sample = strain.records.find((r) => r.id === position.sampleId)
      if (sample) {
        strain.setActiveRecord(sample)
        return
      }
    }

    if (!strain.activeFreezer || !selectedShelf.value || !selectedCabinet.value || !selectedDrawer.value) return
    selectedIndices.value.clear()
    entryPosition.value = {
      freezerId: strain.activeFreezer.id,
      shelfId: selectedShelf.value.id,
      cabinetId: selectedCabinet.value.id,
      drawerId: selectedDrawer.value.id,
      boxId: box.id,
      position: position.label,
    }
    showEntryDialog.value = true
  }

  function handlePositionMouseDown(idx: number, pos: FreezerBoxPosition) {
    if (pos.occupied) return
    isSelecting.value = true
    selectionStartIdx.value = idx
    selectedIndices.value.clear()
    selectedIndices.value.add(idx)
  }

  function handlePositionMouseEnter(idx: number, pos: FreezerBoxPosition) {
    if (!isSelecting.value) {
      handlePositionHover(pos, activeBox.value)
      return
    }
    if (selectionStartIdx.value === null || !activeBox.value || !selectedShelf.value || !selectedCabinet.value || !selectedDrawer.value) return

    const startIdx = selectionStartIdx.value
    const cols = activeBox.value.cols
    const minRow = Math.min(Math.floor(startIdx / cols), Math.floor(idx / cols))
    const maxRow = Math.max(Math.floor(startIdx / cols), Math.floor(idx / cols))
    const minCol = Math.min(startIdx % cols, idx % cols)
    const maxCol = Math.max(startIdx % cols, idx % cols)

    const newSelection = new Set<number>()
    for (let r = minRow; r <= maxRow; r++) {
      for (let c = minCol; c <= maxCol; c++) {
        const currentIdx = r * cols + c
        const currentPos = activeBox.value.positions[currentIdx]
        if (
          currentPos &&
          !isPositionOccupied(
            selectedShelf.value.id,
            selectedCabinet.value.id,
            selectedDrawer.value.id,
            activeBox.value.id,
            currentPos.label
          )
        ) {
          newSelection.add(currentIdx)
        }
      }
    }
    selectedIndices.value = newSelection
  }

  function handleGlobalMouseUp() {
    if (!isSelecting.value) return
    isSelecting.value = false

    if (
      selectedIndices.value.size > 1 &&
      activeBox.value &&
      strain.activeFreezer &&
      selectedShelf.value &&
      selectedCabinet.value &&
      selectedDrawer.value
    ) {
      const positions = Array.from(selectedIndices.value)
        .toSorted((a, b) => a - b)
        .map((idx) => activeBox.value!.positions[idx]?.label)
        .filter((lbl): lbl is string => Boolean(lbl))

      if (positions.length === 0) return
      entryPosition.value = {
        freezerId: strain.activeFreezer.id,
        shelfId: selectedShelf.value.id,
        cabinetId: selectedCabinet.value.id,
        drawerId: selectedDrawer.value.id,
        boxId: activeBox.value.id,
        position: positions[0]!,
        selectedPositions: positions,
      }
      showEntryDialog.value = true
    }
  }

  function clearSelection() {
    selectedIndices.value.clear()
  }

  function getSampleByPosition(
    freezerId: string,
    shelfId: string,
    cabinetId: string,
    drawerId: string,
    boxId: string,
    position: string
  ): StrainRecord | null {
    const targetSlot = normalizeSlotLabel(position)
    if (!targetSlot) return null
    const freezer = strain.freezers.find((f) => f.id === freezerId) || strain.activeFreezer
    const boxName = freezer ? findBoxInFreezer(freezer, boxId)?.name : undefined
    return (
      (strain.records as StrainRecordCompat[]).find((r) => {
        if (!recordMatchesBox(r, freezerId, shelfId, cabinetId, drawerId, boxId, boxName)) {
          return false
        }
        const slots = parseTubeSlotLabels(r.position, r.metadata)
        return slots.some((slot) => normalizeSlotLabel(slot) === targetSlot)
      }) || null
    )
  }

  function updateBoxOccupancy() {
    if (!strain.activeFreezer) return
    const rawFreezer = toRaw(strain.activeFreezer)

    const boxById = new Map<string, FreezerBox>()
    const boxesByName = new Map<
      string,
      Array<{ box: FreezerBox; shelfId: string; cabinetId: string; drawerId: string }>
    >()

    for (const shelf of rawFreezer.shelves) {
      for (const cabinet of shelf.cabinets) {
        for (const drawer of cabinet.drawers) {
          for (const box of drawer.boxes) {
            for (const pos of box.positions) {
              pos.occupied = false
              pos.sampleId = undefined
            }
            const bIdLower = String(box.id || '').trim().toLowerCase()
            if (bIdLower) boxById.set(bIdLower, box)
            const bNameLower = String(box.name || '').trim().toLowerCase()
            if (bNameLower) {
              const list = boxesByName.get(bNameLower) || []
              list.push({ box, shelfId: shelf.id, cabinetId: cabinet.id, drawerId: drawer.id })
              boxesByName.set(bNameLower, list)
            }
          }
        }
      }
    }

    const rawRecords = toRaw(strain.records) as StrainRecordCompat[]
    const freezerIdLower = String(rawFreezer.id || '').trim().toLowerCase()

    for (const record of rawRecords) {
      const recFreezerId = String(record.freezerId || record.freezer_id || '').trim().toLowerCase()
      if (!recFreezerId || recFreezerId !== freezerIdLower) continue

      const slotLabels = parseTubeSlotLabels(record.position, record.metadata)
      if (slotLabels.length === 0) continue

      const rawBoxId = String(record.boxId || record.box_id || '').trim()
      const bIdLower = rawBoxId.toLowerCase()
      let targetBox = bIdLower ? boxById.get(bIdLower) : undefined

      if (!targetBox) {
        const logicalName = extractLogicalBoxName(record.position, rawBoxId, record.metadata).toLowerCase()
        const candidates = logicalName ? boxesByName.get(logicalName) : undefined
        if (candidates && candidates.length > 0) {
          const exact = candidates.find(
            (c) =>
              (!record.shelfId || c.shelfId === record.shelfId) &&
              (!record.cabinetId || c.cabinetId === record.cabinetId) &&
              (!record.drawerId || c.drawerId === record.drawerId),
          )
          targetBox = (exact || candidates[0])?.box
        }
      }

      if (!targetBox) continue

      const posLookup = new Map<string, FreezerBoxPosition>()
      for (const pos of targetBox.positions) {
        const norm = normalizeSlotLabel(pos.label)
        if (norm) posLookup.set(norm, pos)
      }

      for (const slot of slotLabels) {
        const normSlot = normalizeSlotLabel(slot)
        const pos = posLookup.get(normSlot)
        if (pos) {
          pos.occupied = true
          pos.sampleId = record.id
        }
      }
    }

    strain.freezers = [...strain.freezers]
  }

  function handleSampleSaved() {
    updateBoxOccupancy()
  }

  function editFreezer() {
    showEditDialog.value = true
  }

  function handleFreezerUpdated() {
    // Dialog 内已发送全局通知
  }

  function handleOutsideClick(e: MouseEvent) {
    if (selectedIndices.value.size === 0 || isSelecting.value) return
    const target = e.target as HTMLElement
    const gridArea = document.querySelector('.box-grid-area')
    if (gridArea?.contains(target)) return
    const dialog = document.querySelector('.dialog-overlay')
    if (dialog?.contains(target)) return
    clearSelection()
  }

  function addShelf() {
    appStore.showNotification('添加层功能开发中', 'info')
  }

  function startCabinetRename(cabinet: FreezerCabinet) {
    editingCabinetId.value = cabinet.id
    editingCabinetName.value = cabinet.name
  }

  function cancelCabinetRename() {
    editingCabinetId.value = null
    editingCabinetName.value = ''
  }

  function saveCabinetRename(cabinet: FreezerCabinet, ev?: Event) {
    if (ev instanceof KeyboardEvent && !shouldSubmitOnEnter(ev)) return
    if (!strain.activeFreezer || !selectedShelf.value) return
    const clean = editingCabinetName.value.trim()
    if (!clean) return
    if (strain.renameCabinet(strain.activeFreezer.id, selectedShelf.value.id, cabinet.id, clean)) {
      appStore.showNotification(`已更新冻存架名为“${clean}”`, 'success')
      cancelCabinetRename()
    }
  }

  function startBoxRename(box: FreezerBox) {
    editingBoxId.value = box.id
    editingBoxName.value = box.name
  }

  function cancelBoxRename() {
    editingBoxId.value = null
    editingBoxName.value = ''
  }

  function saveBoxRename(box: FreezerBox, ev?: Event) {
    if (ev instanceof KeyboardEvent && !shouldSubmitOnEnter(ev)) return
    if (!strain.activeFreezer || !selectedShelf.value || !selectedCabinet.value || !selectedDrawer.value) return
    const clean = editingBoxName.value.trim()
    if (!clean) return
    if (
      strain.renameBox(
        strain.activeFreezer.id,
        selectedShelf.value.id,
        selectedCabinet.value.id,
        selectedDrawer.value.id,
        box.id,
        clean,
      )
    ) {
      appStore.showNotification(`已更新冻存盒号为“${clean}”`, 'success')
      cancelBoxRename()
    }
  }

  watch(
    () => strain.activeFreezerId,
    () => {
      currentLevel.value = 'shelf'
      selectedShelf.value = null
      selectedCabinet.value = null
      selectedDrawer.value = null
      activeBoxId.value = ''
      selectedIndices.value.clear()
      updateBoxOccupancy()
    }
  )

  watch(
    () => strain.records.length,
    () => {
      updateBoxOccupancy()
    }
  )

  onMounted(() => {
    document.addEventListener('mousedown', handleOutsideClick)
    updateBoxOccupancy()
  })

  onUnmounted(() => {
    document.removeEventListener('mousedown', handleOutsideClick)
  })

  return {
    t,
    strain,
    currentLevel,
    selectedShelf,
    selectedCabinet,
    selectedDrawer,
    activeBoxId,
    showEntryDialog,
    showEditDialog,
    hoveredSample,
    entryPosition,
    isSelecting,
    selectedIndices,
    totalPositions,
    activeBox,
    getTotalCabinets,
    getTotalDrawers,
    getCabinetStats,
    getDrawerCount,
    getShelfUsage,
    getCabinetUsage,
    getDrawerUsage,
    getBoxUsage,
    getBoxUsedCount,
    getSteppedUsage,
    getUsageLevel,
    selectShelf,
    selectCabinet,
    selectDrawer,
    handlePositionHover,
    getFilteredMetadata,
    translateMetadataKey,
    navigateToLevel,
    handlePositionLeftClick,
    handlePositionMouseDown,
    handlePositionMouseEnter,
    handleGlobalMouseUp,
    clearSelection,
    getSampleByPosition,
    handleSampleSaved,
    editFreezer,
    handleFreezerUpdated,
    addShelf,
    focusLocation,
    editingCabinetId,
    editingCabinetName,
    startCabinetRename,
    saveCabinetRename,
    cancelCabinetRename,
    editingBoxId,
    editingBoxName,
    startBoxRename,
    saveBoxRename,
    cancelBoxRename,
  }
}
