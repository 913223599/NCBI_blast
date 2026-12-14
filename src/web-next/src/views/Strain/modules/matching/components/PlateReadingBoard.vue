<script setup lang="ts">
/**
 * MatchingPlateReading - 单板读数录入
 * 左侧板列表、右侧点位点阵；默认全阴底稿，只改阳性点位，整板一次提交。
 * 键盘：0-5 赋等级、←/→ 或 ↑/↓ 移动点位、空格整板全阴、Ctrl+Enter 提交。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  MatchingPanel,
  MatchingPlateDetail,
  MatchingPlateSummary,
  MatchingPlateWell,
  PlateReadingInput,
} from '../../../../../bridge/domains/biobankMatching'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { createLogger } from '../../../../../utils/logger'
import {
  normalizeSpotGrade,
  scoreToSpotGrade,
  SPOT_GRADE_OPTIONS,
  type SpotGrade,
} from '../../../../../utils/lysisGrading'
import {
  moveVerticalIndex,
  orderPointsForDisplay,
  transformPoints,
  type PlateLayout,
  type PlatePoint,
  type ViewTransform,
} from '../../../../../utils/plateLayout'
import PlateOrderDialog from './PlateOrderDialog.vue'

const logger = createLogger('MatchingPlateReading')

interface Props {
  panelId: string | null
  panel: MatchingPanel | null
}
const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'refresh'): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const plates = ref<MatchingPlateSummary[]>([])
const selectedPlateId = ref<string | null>(null)
const plate = ref<MatchingPlateDetail | null>(null)
const grades = ref<Record<string, SpotGrade>>({})
/** 本板已有读数的原始等级，用于覆盖前提示冲突 */
const originalGrades = ref<Record<string, SpotGrade>>({})
const dirty = ref<Set<string>>(new Set())
/** 本次会话中尚未提交到后端的本地修改点位 */
const unsavedLabels = ref<Set<string>>(new Set())
const activePos = ref(0)
const brushGrade = ref<SpotGrade>('-')
const brushArmed = ref(false)
const loading = ref(false)
const saving = ref(false)
const statusFilter = ref<'all' | 'designed' | 'read'>('all')
const viewTransform = ref<ViewTransform>({ rotate: 0, mirror: false })
const boardRef = ref<HTMLElement | null>(null)
const showPhage = ref(true)
const openPanel = ref<'' | 'wells' | 'reference' | 'edit'>('')
const draftWells = ref<MatchingPlateWell[]>([])
const savingWells = ref(false)
const orderDialogOpen = ref(false)

const GRADE_KEY_MAP: Record<string, SpotGrade> = {
  '5': 'CL',
  '4': '+++',
  '3': '++',
  '2': '+',
  '1': '±',
  '0': '-',
}

const GRADE_SHORT: Record<SpotGrade, string> = {
  CL: 'CL',
  '+++': '+++',
  '++': '++',
  '+': '+',
  '±': '±',
  '-': '-',
}

const GRADE_CLASS: Record<SpotGrade, string> = {
  CL: 'grade-cl',
  '+++': 'grade-ppp',
  '++': 'grade-pp',
  '+': 'grade-p',
  '±': 'grade-pm',
  '-': 'grade-neg',
}

function gradeClass(grade: SpotGrade): string {
  return GRADE_CLASS[grade]
}

const filteredPlates = computed(() => {
  if (statusFilter.value === 'all') return plates.value
  if (statusFilter.value === 'read') return plates.value.filter((p) => p.status === 'read')
  return plates.value.filter((p) => p.status !== 'read' && p.status !== 'void')
})

const platePoints = computed<PlatePoint[]>(() =>
  (plate.value?.wells || []).map((well) => ({
    label: well.well_label,
    index: well.well_index,
    row: well.row,
    col: well.col,
    x: well.pos_x,
    y: well.pos_y,
  }))
)

const layoutForDisplay = computed<PlateLayout>(() => ({
  shape: plate.value?.layout?.shape === 'round' ? 'round' : 'square',
  capacity: platePoints.value.length,
  points: platePoints.value,
  warnings: [],
}))

const displayPoints = computed(() => transformPoints(layoutForDisplay.value, viewTransform.value))

/** 按当前视图的视觉顺序（从左到右、从上到下）排列的点位索引 */
const displayOrder = computed(() => orderPointsForDisplay(layoutForDisplay.value, viewTransform.value))

const wellByLabel = computed(() => {
  const map = new Map<
    string,
    { label: string; phageName: string | null; phageId: string | null; status: string }
  >()
  for (const well of plate.value?.wells || []) {
    map.set(well.well_label, {
      label: well.well_label,
      phageName: well.phage_name,
      phageId: well.phage_sample_id,
      status: well.well_status || 'normal',
    })
  }
  return map
})

const assignedLabels = computed(() =>
  (plate.value?.wells || [])
    .filter((w) => w.phage_sample_id && (w.well_status || 'normal') !== 'void')
    .map((w) => w.well_label)
)

/** 孔位对照表：按点位顺序展示孔位 → 噬菌体 → 当前等级 */
const wellTable = computed(() =>
  [...(plate.value?.wells || [])]
    .sort((a, b) => a.well_index - b.well_index)
    .map((well) => ({
      label: well.well_label,
      phage: well.phage_name,
      status: well.well_status || 'normal',
      grade: grades.value[well.well_label] || '-',
      touched: dirty.value.has(well.well_label),
    }))
)

const GRADE_REFERENCE: ReadonlyArray<{ grade: SpotGrade; title: string; detail: string }> = [
  { grade: 'CL', title: '全裂解', detail: '平板完全透明，无可见菌苔残留' },
  { grade: '+++', title: '强裂解', detail: '透明区大，仅边缘残留薄菌苔' },
  { grade: '++', title: '中等裂解', detail: '明显透亮斑，菌苔仍较完整' },
  { grade: '+', title: '弱裂解', detail: '稀疏噬斑或轻度透亮' },
  { grade: '±', title: '临界', detail: '仅个别噬斑/极弱透亮，建议复点确认' },
  { grade: '-', title: '无裂解', detail: '与对照一致，菌苔完整' },
]

function shortPhage(well: { phageName: string | null }): string {
  const code = well.phageName || ''
  return code.length > 8 ? `${code.slice(0, 7)}…` : code
}

function togglePanel(panel: 'wells' | 'reference' | 'edit'): void {
  if (panel === 'edit' && openPanel.value !== 'edit') {
    loadDraftWells()
  }
  openPanel.value = openPanel.value === panel ? '' : panel
}

function loadDraftWells(): void {
  draftWells.value = [...(plate.value?.wells || [])]
    .sort((a, b) => a.well_index - b.well_index)
    .map((well) => ({
      ...well,
      well_status: well.well_status || 'normal',
      notes: well.notes ?? '',
    }))
}

/** 单板默认顺序：按当前 well_index */
const plateOrderDefault = computed(() =>
  [...(plate.value?.wells || [])]
    .sort((a, b) => a.well_index - b.well_index)
    .map((well) => well.well_label)
)

const platePhageByLabel = computed(() => {
  const map: Record<string, string | null> = {}
  for (const well of plate.value?.wells || []) {
    map[well.well_label] = well.phage_name
  }
  return map
})

function openPlateOrderDialog(): void {
  if (draftWells.value.length === 0) loadDraftWells()
  orderDialogOpen.value = true
}

/** 板图编辑器应用后：按新顺序重排 draftWells 并保存（单板模式不改点位几何） */
async function applyPlateOrder(payload: { order: string[]; points: PlatePoint[] }): Promise<void> {
  const order = payload.order
  const byLabel = new Map(draftWells.value.map((well) => [well.well_label, well]))
  const next: MatchingPlateWell[] = []
  for (const label of order) {
    const well = byLabel.get(label)
    if (well) next.push(well)
  }
  for (const well of draftWells.value) {
    if (!order.includes(well.well_label)) next.push(well)
  }
  next.forEach((well, idx) => {
    well.well_index = idx
  })
  draftWells.value = next
  orderDialogOpen.value = false
  await saveWellEdits()
}

function toggleWellVoid(index: number): void {
  const well = draftWells.value[index]
  if (!well) return
  well.well_status = (well.well_status || 'normal') === 'void' ? 'normal' : 'void'
  if (well.well_status === 'normal') well.notes = ''
}

async function saveWellEdits(): Promise<void> {
  if (!plate.value) return
  savingWells.value = true
  try {
    const res = await getBridge().updateMatchingPlateWells(
      plate.value.id,
      draftWells.value.map((well, idx) => ({
        well_label: well.well_label,
        well_index: idx,
        row: well.row,
        col: well.col,
        pos_x: well.pos_x,
        pos_y: well.pos_y,
        phage_sample_id: well.phage_sample_id,
        phage_name: well.phage_name,
        well_status: well.well_status || 'normal',
        notes: well.notes || null,
      }))
    )
    if (res?.success === false) {
      appStore.showNotification(res.error || '保存点位失败', 'error')
      return
    }
    appStore.showNotification('点位顺序与异常标记已保存', 'success')
    await loadPlate(plate.value.id)
    await loadPlates()
    emit('refresh')
  } catch (err) {
    logger.error('保存点位失败', err)
    appStore.showNotification('保存点位失败', 'error')
  } finally {
    savingWells.value = false
  }
}

const readCount = computed(() => Object.keys(grades.value).filter((k) => dirty.value.has(k)).length)

const gradeStats = computed(() => {
  const stats: Record<string, number> = {}
  for (const label of assignedLabels.value) {
    const grade = grades.value[label] || '-'
    stats[grade] = (stats[grade] || 0) + 1
  }
  return stats
})

/** 只把已指派噬菌体、且未标记异常的点位纳入录入序列：正面视图遵守 well_index，旋转/镜像时跟随视觉序 */
const navigableOrder = computed(() => {
  const baseOrder = isDefaultView.value
    ? displayPoints.value
        .map((point, idx) => ({ idx, order: point.index }))
        .sort((a, b) => a.order - b.order || a.idx - b.idx)
        .map((item) => item.idx)
    : displayOrder.value
  return baseOrder.filter((idx) => {
    const label = displayPoints.value[idx]?.label
    if (!label) return false
    const well = wellByLabel.value.get(label)
    return Boolean(well?.phageId) && (well?.status || 'normal') !== 'void'
  })
})

const activeRawIndex = computed(() => navigableOrder.value[activePos.value] ?? -1)

const unreadLabels = computed(() => assignedLabels.value.filter((label) => !dirty.value.has(label)))

const plateComplete = computed(() => assignedLabels.value.length > 0 && unreadLabels.value.length === 0)

const nextPlate = computed<MatchingPlateSummary | null>(() => {
  const list = plates.value
  const idx = list.findIndex((item) => item.id === selectedPlateId.value)
  const ordered = idx >= 0 ? [...list.slice(idx + 1), ...list.slice(0, idx)] : [...list]
  return (
    ordered.find(
      (item) => item.id !== selectedPlateId.value && item.status !== 'read' && item.status !== 'void'
    ) ||
    ordered.find((item) => item.id !== selectedPlateId.value && item.status !== 'void') ||
    null
  )
})

/** 视觉左上角的点位编号，作为方位锚提示 */
const anchorLabel = computed(() => {
  const first = displayOrder.value[0]
  return first === undefined ? '' : displayPoints.value[first]?.label ?? ''
})

/** 当前焦点点位编号 */
const currentLabel = computed(() =>
  activeRawIndex.value >= 0 ? displayPoints.value[activeRawIndex.value]?.label ?? '' : ''
)

function gradeOf(label: string): SpotGrade {
  return grades.value[label] || '-'
}

function isTouched(label: string): boolean {
  return dirty.value.has(label)
}

function isActive(index: number): boolean {
  return activeRawIndex.value === index
}

function setGrade(label: string, grade: SpotGrade): void {
  if (!wellByLabel.value.get(label)?.phageId) return
  grades.value = { ...grades.value, [label]: grade }
  const next = new Set(dirty.value)
  next.add(label)
  dirty.value = next
  const nextUnsaved = new Set(unsavedLabels.value)
  nextUnsaved.add(label)
  unsavedLabels.value = nextUnsaved
}

function applyBrush(label: string): void {
  if (!brushArmed.value) return
  setGrade(label, brushGrade.value)
}

function selectBrushGrade(grade: SpotGrade): void {
  brushGrade.value = grade
  brushArmed.value = true
}

function onWellClick(label: string, index: number): void {
  const pos = navigableOrder.value.indexOf(index)
  if (pos >= 0) activePos.value = pos
  applyBrush(label)
  boardRef.value?.focus()
}

function focusWell(label: string): void {
  const raw = displayPoints.value.findIndex((point) => point.label === label)
  if (raw < 0) return
  const pos = navigableOrder.value.indexOf(raw)
  if (pos >= 0) activePos.value = pos
  boardRef.value?.focus()
}

function syncActiveToFirstUnread(): void {
  if (navigableOrder.value.length === 0) {
    activePos.value = 0
    return
  }
  const firstUnread = navigableOrder.value.find((idx) => {
    const label = displayPoints.value[idx]?.label
    return Boolean(label && !dirty.value.has(label))
  })
  const pos = firstUnread === undefined ? 0 : navigableOrder.value.indexOf(firstUnread)
  activePos.value = Math.max(0, pos)
}

function fillAll(grade: SpotGrade): void {
  const next = { ...grades.value }
  const touched = new Set(dirty.value)
  const nextUnsaved = new Set(unsavedLabels.value)
  for (const label of assignedLabels.value) {
    next[label] = grade
    touched.add(label)
    nextUnsaved.add(label)
  }
  grades.value = next
  dirty.value = touched
  unsavedLabels.value = nextUnsaved
}

function resetBoardDraft(): void {
  loadGradesFromAssays()
  appStore.showNotification('已丢弃本板未保存的读数', 'info')
}

function loadGradesFromAssays(): void {
  if (!plate.value) return
  const next: Record<string, SpotGrade> = {}
  const touched = new Set<string>()
  const originals: Record<string, SpotGrade> = {}
  for (const well of plate.value.wells) {
    next[well.well_label] = '-'
  }
  for (const assay of plate.value.assays) {
    if (!assay.well_label) continue
    const grade =
      normalizeSpotGrade(assay.spot_grade) || scoreToSpotGrade(assay.lysis_score)
    next[assay.well_label] = grade
    originals[assay.well_label] = grade
    touched.add(assay.well_label)
  }
  grades.value = next
  originalGrades.value = originals
  dirty.value = touched
  unsavedLabels.value = new Set()
}

async function loadPlates(): Promise<void> {
  if (!props.panelId) {
    plates.value = []
    plate.value = null
    return
  }
  loading.value = true
  try {
    const res = await getBridge().listMatchingPlates(props.panelId)
    plates.value = Array.isArray(res?.items) ? res.items : []
    const stillExists = plates.value.some((p) => p.id === selectedPlateId.value)
    if (!stillExists) {
      selectedPlateId.value = plates.value[0]?.id ?? null
    }
    if (selectedPlateId.value) {
      await loadPlate(selectedPlateId.value)
    } else {
      plate.value = null
    }
  } catch (err) {
    logger.error('加载实验板列表失败', err)
    appStore.showNotification('加载实验板列表失败', 'error')
  } finally {
    loading.value = false
  }
}

async function loadPlate(plateId: string): Promise<void> {
  try {
    const res = await getBridge().getMatchingPlate(plateId)
    if (res?.success === false || !res?.item) {
      plate.value = null
      appStore.showNotification(res?.error || '加载实验板失败', 'error')
      return
    }
    plate.value = res.item
    loadGradesFromAssays()
    syncActiveToFirstUnread()
  } catch (err) {
    logger.error('加载实验板详情失败', err)
    appStore.showNotification('加载实验板详情失败', 'error')
  }
}

async function selectPlate(plateId: string): Promise<void> {
  selectedPlateId.value = plateId
  await loadPlate(plateId)
}

async function goNextPlate(): Promise<void> {
  const target = nextPlate.value
  if (!target) {
    appStore.showNotification('已经是最后一块实验板了', 'info')
    return
  }
  // 本板还有未提交的本地改动时先保存，再进入下一板，避免「填完按回车，读数丢了」与已读板重复 POST
  const hasPending = assignedLabels.value.some((label) => unsavedLabels.value.has(label))
  if (hasPending) {
    const saved = await submitReadings()
    if (!saved) return
  }
  await selectPlate(target.id)
}

function moveActive(delta: number): void {
  const total = navigableOrder.value.length
  if (total === 0) return
  activePos.value = Math.min(total - 1, Math.max(0, activePos.value + delta))
}

function moveToNextUnread(): void {
  const nextPos = navigableOrder.value.findIndex((idx) => {
    const label = displayPoints.value[idx]?.label
    return Boolean(label && !dirty.value.has(label))
  })
  if (nextPos >= 0) activePos.value = nextPos
}

function handleKeydown(event: KeyboardEvent): void {
  if (!plate.value) return
  const key = event.key
  if (key === 'Enter' && (event.ctrlKey || event.metaKey)) {
    event.preventDefault()
    void submitReadings()
    return
  }
  if (key === 'Enter') {
    event.preventDefault()
    if (plateComplete.value) {
      void goNextPlate()
    } else {
      moveToNextUnread()
    }
    return
  }
  if (GRADE_KEY_MAP[key]) {
    const rawIndex = activeRawIndex.value
    const label = rawIndex >= 0 ? displayPoints.value[rawIndex]?.label : undefined
    if (label) {
      event.preventDefault()
      setGrade(label, GRADE_KEY_MAP[key])
      // 录到本板最后一个点位就停住，不再向后跳空孔
      if (activePos.value < navigableOrder.value.length - 1) moveActive(1)
    }
    return
  }
  switch (key) {
    case 'ArrowRight':
    case 'Tab':
      event.preventDefault()
      moveActive(1)
      break
    case 'ArrowLeft':
      event.preventDefault()
      moveActive(-1)
      break
    case 'ArrowDown':
    case 'ArrowUp': {
      event.preventDefault()
      const delta = key === 'ArrowDown' ? 1 : -1
      const target = moveVerticalIndex(displayPoints.value, activeRawIndex.value, delta)
      const pos = target === null ? -1 : navigableOrder.value.indexOf(target)
      if (pos >= 0) activePos.value = pos
      else moveActive(delta)
      break
    }
    case ' ':
      event.preventDefault()
      fillAll('-')
      break
    default:
      break
  }
}

function buildPendingReadings(): PlateReadingInput[] {
  return assignedLabels.value
    .filter((label) => dirty.value.has(label))
    .map((label) => ({
      well_label: label,
      spot_grade: grades.value[label] || '-',
      assay_date: props.panel?.assay_date || undefined,
      operator: props.panel?.operator || undefined,
    }))
}

/** 与已有读数不同、即将被覆盖的点位 */
function collectOverwriteConflicts(readings: PlateReadingInput[]): Array<{
  well: string
  phage: string
  oldGrade: SpotGrade
  newGrade: SpotGrade
}> {
  const conflicts: Array<{ well: string; phage: string; oldGrade: SpotGrade; newGrade: SpotGrade }> = []
  for (const reading of readings) {
    const oldGrade = originalGrades.value[reading.well_label]
    if (oldGrade === undefined) continue
    const newGrade = normalizeSpotGrade(reading.spot_grade) || '-'
    if (oldGrade === newGrade) continue
    conflicts.push({
      well: reading.well_label,
      phage: wellByLabel.value.get(reading.well_label)?.phageName || '空孔',
      oldGrade,
      newGrade,
    })
  }
  return conflicts
}

async function submitReadings(): Promise<boolean> {
  if (!plate.value) return false
  const readings = buildPendingReadings()
  if (readings.length === 0) {
    appStore.showNotification('本板没有新的读数需要提交', 'info')
    return true
  }
  const conflicts = collectOverwriteConflicts(readings)
  if (conflicts.length > 0) {
    const lines = conflicts
      .slice(0, 12)
      .map((item) => `${item.well} · ${item.phage}：${item.oldGrade} → ${item.newGrade}`)
    if (conflicts.length > 12) lines.push(`… 共 ${conflicts.length} 个点位`)
    const confirmed = await confirmDialog.confirm({
      title: '覆盖已有读数',
      message: `以下点位已有不同读数，保存后将用新值覆盖旧值：\n${lines.join('\n')}`,
      confirmText: '覆盖保存',
      cancelText: '取消',
      danger: true,
    })
    if (!confirmed) return false
  }
  return await performSubmit(readings)
}

async function performSubmit(readings: PlateReadingInput[]): Promise<boolean> {
  if (!plate.value) return false
  saving.value = true
  try {
    const res = await getBridge().submitMatchingPlateReadings(plate.value.id, readings)
    if (res?.success === false) {
      appStore.showNotification(res.error || '整板读数提交失败', 'error')
      return false
    }
    appStore.showNotification(
      `已提交 ${readings.length} 个点位：新增 ${res?.inserted_count ?? 0} 条、更新 ${res?.updated_count ?? 0} 条`,
      'success'
    )
    await loadPlates()
    emit('refresh')
    return true
  } catch (err) {
    logger.error('整板读数提交异常', err)
    appStore.showNotification('整板读数提交失败', 'error')
    return false
  } finally {
    saving.value = false
  }
}

async function voidPlate(): Promise<void> {
  if (!plate.value) return
  const confirmed = await confirmDialog.confirm({
    title: '作废实验板',
    message: `确定将「${plate.value.plate_no}」整板作废吗？该板读数会保留，但不再参与配型矩阵与覆盖率统计。`,
    danger: true,
  })
  if (!confirmed) return
  try {
    const res = await getBridge().voidMatchingPlate(plate.value.id)
    if (res?.success === false) {
      appStore.showNotification(res.error || '作废实验板失败', 'error')
      return
    }
    appStore.showNotification('实验板已作废', 'success')
    await loadPlates()
    emit('refresh')
  } catch (err) {
    logger.error('作废实验板异常', err)
    appStore.showNotification('作废实验板失败', 'error')
  }
}

function rotateView(): void {
  const next = (viewTransform.value.rotate + 90) % 360
  viewTransform.value = { ...viewTransform.value, rotate: next as ViewTransform['rotate'] }
}

function mirrorView(): void {
  viewTransform.value = { ...viewTransform.value, mirror: !viewTransform.value.mirror }
}

/** 重置回正面 0°，避免多次旋转后找不到初始方位 */
function resetView(): void {
  viewTransform.value = { rotate: 0, mirror: false }
}

const isDefaultView = computed(
  () => viewTransform.value.rotate === 0 && !viewTransform.value.mirror
)

function statusLabel(status: string): string {
  if (status === 'read') return '已读数'
  if (status === 'void') return '已作废'
  if (status === 'spotted') return '已点样'
  return '待读数'
}

watch(
  () => props.panelId,
  () => {
    void loadPlates()
  }
)

onMounted(() => {
  void loadPlates()
})
</script>

<template>
  <div class="plate-reading">
    <aside class="plate-sidebar wb-card">
      <div class="sidebar-head">
        <h3>实验板</h3>
        <span class="sidebar-count">{{ plates.length }} 块</span>
      </div>
      <div class="filter-tabs">
        <button
          type="button"
          :class="{ active: statusFilter === 'all' }"
          @click="statusFilter = 'all'"
        >
          全部
        </button>
        <button
          type="button"
          :class="{ active: statusFilter === 'designed' }"
          @click="statusFilter = 'designed'"
        >
          未读
        </button>
        <button
          type="button"
          :class="{ active: statusFilter === 'read' }"
          @click="statusFilter = 'read'"
        >
          已读
        </button>
      </div>
      <ul class="plate-list" data-testid="plate-list">
        <li
          v-for="item in filteredPlates"
          :key="item.id"
          class="plate-item"
          :class="{ active: item.id === selectedPlateId, voided: item.status === 'void' }"
          :data-testid="`plate-item-${item.plate_no}`"
          @click="selectPlate(item.id)"
        >
          <div class="plate-item-head">
            <strong>{{ item.plate_no }}</strong>
            <span class="status-chip" :class="`status-${item.status}`">{{ statusLabel(item.status) }}</span>
          </div>
          <div class="plate-item-sub">
            {{ item.host_name }}
            <span v-if="item.host_species" class="species">{{ item.host_species }}</span>
          </div>
          <div class="plate-item-progress">
            <span class="progress-track">
              <span
                class="progress-fill"
                :style="{ width: `${item.assigned_count ? (item.read_count / item.assigned_count) * 100 : 0}%` }"
              />
            </span>
            <span class="progress-text">{{ item.read_count }}/{{ item.assigned_count }}</span>
          </div>
        </li>
        <li v-if="filteredPlates.length === 0" class="plate-empty">
          {{ panelId ? '还没有实验板，请先在「实验设计」中生成' : '请先选择配型实验面板' }}
        </li>
      </ul>
    </aside>

    <section class="board-panel wb-card">
      <div v-if="!plate" class="board-empty">
        <p>{{ loading ? '正在加载...' : '选择左侧实验板开始读数' }}</p>
      </div>

      <template v-else>
        <header class="board-head">
          <div>
            <h3>{{ plate.plate_no }}</h3>
            <p class="board-sub">
              宿主：{{ plate.host_name }}
              <span v-if="plate.host_species">（{{ plate.host_species }}）</span>
              · 点位 {{ plate.assigned_count }}/{{ plate.well_count }} · 已录 {{ readCount }}
            </p>
            <p class="view-strip" data-testid="view-strip">
              视向：<strong>{{ viewTransform.mirror ? '反面' : '正面' }}</strong>
              · {{ viewTransform.rotate }}°
              · 左上锚点 <strong>{{ anchorLabel }}</strong>
              <span v-if="currentLabel" class="focus-chip">当前 {{ currentLabel }}</span>
            </p>
          </div>
          <div class="board-head-actions">
            <button type="button" class="wb-btn-outline" data-testid="rotate-view-btn" @click="rotateView">
              旋转 90°
            </button>
            <button type="button" class="wb-btn-outline" data-testid="mirror-view-btn" @click="mirrorView">
              {{ viewTransform.mirror ? '翻回正面' : '翻到反面' }}
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="reset-view-btn"
              :disabled="isDefaultView"
              @click="resetView"
            >
              重置回正面
            </button>
            <button type="button" class="wb-btn-outline danger" data-testid="void-plate-btn" @click="voidPlate">
              整板作废
            </button>
          </div>
        </header>

        <div class="board-body">
          <div class="board-stage">
            <div
              ref="boardRef"
              class="board-canvas"
              :class="plate.layout?.shape === 'round' ? 'board-round' : 'board-square'"
              tabindex="0"
              data-testid="plate-board"
              @keydown="handleKeydown"
            >
              <span class="board-corner" data-testid="board-corner">左上 {{ anchorLabel }}</span>
              <span class="board-up">↑ 上</span>
              <button
                v-for="(point, idx) in displayPoints"
                :key="point.label"
                type="button"
                class="board-well"
                :class="[
                  gradeClass(gradeOf(point.label)),
                  {
                    active: isActive(idx),
                    touched: isTouched(point.label),
                    empty: !wellByLabel.get(point.label)?.phageId,
                    voided: wellByLabel.get(point.label)?.status === 'void',
                  },
                ]"
                :style="{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }"
                :title="`${point.label} · ${wellByLabel.get(point.label)?.phageName || '空孔（未指派噬菌体）'}${
                  wellByLabel.get(point.label)?.status === 'void' ? ' · 已标记异常' : ''
                }`"
                :data-testid="`board-well-${point.label}`"
                @click="onWellClick(point.label, idx)"
              >
                <span class="well-grade">{{ GRADE_SHORT[gradeOf(point.label)] }}</span>
                <span v-if="showPhage && wellByLabel.get(point.label)?.phageName" class="well-phage">
                  {{ shortPhage({ phageName: wellByLabel.get(point.label)?.phageName ?? null }) }}
                </span>
                <span class="well-label">{{ point.label }}</span>
                <span v-if="wellByLabel.get(point.label)?.status === 'void'" class="well-void">异常</span>
              </button>
            </div>

            <div v-if="plateComplete" class="plate-done-hint" data-testid="plate-done-hint">
              <span>本板 {{ assignedLabels.length }} 个点位已录完</span>
              <button
                v-if="nextPlate"
                type="button"
                class="wb-btn-primary"
                data-testid="next-plate-btn"
                @click="goNextPlate"
              >
                保存并进入下一板 · {{ nextPlate.plate_no }}
              </button>
              <span v-else class="hint-muted">已是最后一块板</span>
            </div>
            <p v-else class="board-progress-hint">
              已录 {{ readCount }}/{{ assignedLabels.length }} · 下一个未读点位按 <kbd>Enter</kbd> 跳转
            </p>
          </div>

          <div class="board-side">
            <div class="palette" data-testid="grade-palette">
              <button
                v-for="option in SPOT_GRADE_OPTIONS"
                :key="option.value"
                type="button"
                class="palette-btn"
                :class="[gradeClass(option.value), { active: brushGrade === option.value && brushArmed }]"
                :data-testid="`palette-${option.value}`"
                @click="selectBrushGrade(option.value)"
              >
                {{ GRADE_SHORT[option.value] }}
                <small>{{ option.score }} 分</small>
              </button>
            </div>

            <p class="keyboard-hint">
              点选等级后点击点位即可打点；也可用键盘 <kbd>0</kbd>–<kbd>5</kbd> 给当前点位赋值并自动跳到下一个未读点位，
              <kbd>Enter</kbd> 跳到下一未读点位（本板录完后 <kbd>Enter</kbd> 保存并进入下一板），<kbd>空格</kbd> 整板全阴，
              <kbd>Ctrl</kbd>+<kbd>Enter</kbd> 提交。
            </p>

            <div class="quick-actions">
              <button type="button" class="wb-btn-outline" data-testid="fill-all-negative-btn" @click="fillAll('-')">
                整板全阴
              </button>
              <button type="button" class="wb-btn-outline" @click="resetBoardDraft">丢弃未保存</button>
            </div>

            <div class="grade-summary">
              <span v-for="option in SPOT_GRADE_OPTIONS" :key="option.value" class="summary-cell">
                <strong>{{ gradeStats[option.value] || 0 }}</strong>
                <small>{{ GRADE_SHORT[option.value] }}</small>
              </span>
            </div>

            <div class="side-tools">
              <button
                type="button"
                class="side-tool"
                :class="{ active: openPanel === 'wells' }"
                data-testid="toggle-well-table"
                @click="togglePanel('wells')"
              >
                孔位对照
              </button>
              <button
                type="button"
                class="side-tool"
                :class="{ active: openPanel === 'reference' }"
                data-testid="toggle-reference-panel"
                @click="togglePanel('reference')"
              >
                判读参照
              </button>
              <button
                type="button"
                class="side-tool"
                :class="{ active: openPanel === 'edit' }"
                data-testid="toggle-well-editor"
                :disabled="plate.status === 'void'"
                @click="togglePanel('edit')"
              >
                点位编辑
              </button>
              <button
                type="button"
                class="side-tool"
                :class="{ active: showPhage }"
                data-testid="toggle-phage-label"
                @click="showPhage = !showPhage"
              >
                显示噬菌体
              </button>
            </div>

            <div v-if="openPanel === 'wells'" class="side-panel" data-testid="well-table-panel">
              <div v-for="row in wellTable" :key="row.label" class="well-table-row">
                <button type="button" class="well-table-jump" @click="focusWell(row.label)">
                  {{ row.label }}
                </button>
                <span class="well-table-phage">{{ row.phage || '空孔' }}</span>
                <span class="well-table-grade">{{ row.grade }}</span>
                <span v-if="row.status === 'void'" class="well-table-void">异常</span>
              </div>
            </div>

            <div v-if="openPanel === 'reference'" class="side-panel" data-testid="reference-panel">
              <p class="panel-title">判读参照（按菌苔透亮程度分级）</p>
              <div v-for="item in GRADE_REFERENCE" :key="item.grade" class="ref-row">
                <span class="ref-swatch" :class="gradeClass(item.grade)">{{ GRADE_SHORT[item.grade] }}</span>
                <div class="ref-text">
                  <strong>{{ item.title }}</strong>
                  <small>{{ item.detail }}</small>
                </div>
              </div>
            </div>

            <div v-if="openPanel === 'edit'" class="side-panel" data-testid="well-editor-panel">
              <p class="panel-title">点位顺序与异常标记（保存后本板生效）</p>
              <button
                type="button"
                class="wb-btn-outline order-open-btn"
                data-testid="open-plate-order-dialog"
                @click="openPlateOrderDialog"
              >
                在板图上拖拽调整顺序
              </button>
              <div v-for="(well, idx) in draftWells" :key="well.well_label" class="edit-row">
                <span class="edit-label">{{ well.well_label }}</span>
                <span class="edit-phage">{{ well.phage_name || '空孔' }}</span>
                <label class="edit-void">
                  <input
                    type="checkbox"
                    :checked="well.well_status === 'void'"
                    :data-testid="`well-void-${well.well_label}`"
                    @change="toggleWellVoid(idx)"
                  />
                  异常
                </label>
                <input
                  v-if="well.well_status === 'void'"
                  v-model="well.notes"
                  class="wb-input edit-note"
                  placeholder="异常原因（污染/双斑等）"
                  :data-testid="`well-note-${well.well_label}`"
                />
              </div>
              <button
                type="button"
                class="wb-btn-primary save-wells-btn"
                data-testid="save-well-edits-btn"
                :disabled="savingWells"
                @click="saveWellEdits"
              >
                {{ savingWells ? '保存中...' : '保存点位' }}
              </button>
            </div>

            <button
              type="button"
              class="wb-btn-primary submit-btn"
              data-testid="submit-plate-readings-btn"
              :disabled="saving || readCount === 0"
              @click="submitReadings"
            >
              {{ saving ? '提交中...' : `提交本板读数（${readCount}）` }}
            </button>
            <p class="submit-hint">提交按点位覆盖写入，空孔与作废板会自动跳过；提交后仍可继续修改。</p>
          </div>
        </div>
      </template>
    </section>

    <PlateOrderDialog
      :open="orderDialogOpen"
      :layout="layoutForDisplay"
      :default-order="plateOrderDefault"
      :phage-by-label="platePhageByLabel"
      title="单板点位顺序"
      confirm-text="应用并保存"
      @close="orderDialogOpen = false"
      @apply="applyPlateOrder"
    />
  </div>
</template>

<style scoped>
.plate-reading {
  display: grid;
  grid-template-columns: 244px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}

.plate-sidebar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  max-height: calc(100vh - 250px);
  min-height: 260px;
  overflow: hidden;
}

.sidebar-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex: 0 0 auto;
}

.sidebar-head h3 {
  margin: 0;
  font-size: 0.84rem;
  color: #0f172a;
}

.sidebar-count {
  font-size: 0.7rem;
  color: #64748b;
}

.filter-tabs {
  display: flex;
  flex: 0 0 auto;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  overflow: hidden;
  background: #ffffff;
}

.filter-tabs button {
  flex: 1;
  padding: 3px 6px;
  border: none;
  background: transparent;
  font-size: 0.72rem;
  color: #475569;
  cursor: pointer;
  border-right: 1px solid #e2e8f0;
  line-height: 1.6;
}

.filter-tabs button:last-child {
  border-right: none;
}

.filter-tabs button.active {
  background: #2563eb;
  color: #ffffff;
}

.plate-list {
  list-style: none;
  margin: 0;
  padding: 0;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.plate-item {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px 8px;
  cursor: pointer;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 0 0 auto;
}

.plate-item:hover {
  border-color: #93c5fd;
}

.plate-item.active {
  border-color: #2563eb;
  background: #eff6ff;
}

.plate-item.voided {
  opacity: 0.55;
}

.plate-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 0.74rem;
  color: #0f172a;
}

.plate-item-sub {
  font-size: 0.68rem;
  color: #475569;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plate-item-sub .species {
  font-style: italic;
  color: #64748b;
}

.status-chip {
  font-size: 0.62rem;
  padding: 0 5px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #475569;
  white-space: nowrap;
}

.status-chip.status-read {
  background: #dcfce7;
  color: #15803d;
}

.status-chip.status-void {
  background: #fee2e2;
  color: #b91c1c;
}

.plate-item-progress {
  display: flex;
  align-items: center;
  gap: 5px;
}

.progress-track {
  flex: 1;
  height: 3px;
  border-radius: 999px;
  background: #e2e8f0;
  overflow: hidden;
}

.progress-fill {
  display: block;
  height: 100%;
  background: #2563eb;
}

.progress-text {
  font-size: 0.62rem;
  color: #64748b;
  min-width: 34px;
  text-align: right;
}

.plate-empty {
  font-size: 0.74rem;
  color: #94a3b8;
  text-align: center;
  padding: 12px 6px;
}

.board-panel {
  padding: 10px 12px;
  min-height: 300px;
  min-width: 0;
  width: fit-content;
  max-width: 100%;
  justify-self: center;
}

.board-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 240px;
  color: #94a3b8;
  font-size: 0.82rem;
}

.board-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.board-head h3 {
  margin: 0;
  font-size: 0.86rem;
  color: #0f172a;
}

.board-sub {
  margin: 2px 0 0;
  font-size: 0.72rem;
  color: #64748b;
}

.board-head-actions {
  display: inline-flex;
  gap: 4px;
  flex-wrap: wrap;
}

.board-head-actions .wb-btn-outline {
  padding: 2px 8px;
  font-size: 0.72rem;
}

.board-body {
  display: grid;
  grid-template-columns: minmax(0, 500px) 236px;
  gap: 12px;
  margin-top: 8px;
  align-items: start;
}

.board-stage {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.view-strip {
  margin: 0;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 0.72rem;
  color: #64748b;
}

.view-strip strong {
  color: #1d4ed8;
}

.focus-chip {
  background: #e0e7ff;
  color: #312e81;
  border-radius: 999px;
  padding: 0 7px;
  font-size: 0.68rem;
  font-weight: 600;
}

.board-canvas {
  position: relative;
  width: 100%;
  max-width: min(500px, 100%);
  aspect-ratio: 1 / 1;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  outline: none;
  justify-self: center;
}

.board-corner {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 4;
  font-size: 0.62rem;
  font-weight: 700;
  color: #1d4ed8;
  background: #eff6ff;
  border-right: 1px solid #bfdbfe;
  border-bottom: 1px solid #bfdbfe;
  border-radius: 0 0 6px 0;
  padding: 1px 6px;
  pointer-events: none;
}

.board-up {
  position: absolute;
  top: 2px;
  right: 8px;
  z-index: 4;
  font-size: 0.64rem;
  color: #94a3b8;
  pointer-events: none;
}

.plate-done-hint {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 5px 8px;
  border: 1px solid #86efac;
  background: #f0fdf4;
  border-radius: 6px;
  font-size: 0.75rem;
  color: #166534;
}

.plate-done-hint .wb-btn-primary {
  padding: 3px 10px;
  font-size: 0.74rem;
}

.hint-muted {
  color: #64748b;
  font-size: 0.72rem;
}

.board-progress-hint {
  margin: 0;
  font-size: 0.72rem;
  color: #64748b;
}

.board-progress-hint kbd {
  border: 1px solid #cbd5e1;
  border-radius: 3px;
  padding: 0 3px;
  background: #f8fafc;
  font-size: 0.66rem;
}

.board-canvas.board-round {
  border-radius: 50%;
}

.board-canvas:focus-visible {
  box-shadow: 0 0 0 2px #93c5fd;
}

.board-well {
  position: absolute;
  transform: translate(-50%, -50%);
  width: clamp(30px, 3vw, 42px);
  height: clamp(30px, 3vw, 42px);
  border-radius: 50%;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  cursor: pointer;
  color: #334155;
  transition: transform 0.08s ease, box-shadow 0.08s ease;
}

.board-well:hover {
  transform: translate(-50%, -50%) scale(1.08);
  z-index: 2;
}

.board-well.active {
  box-shadow: 0 0 0 2px #1d4ed8;
  z-index: 3;
}

.board-well.empty {
  background: #f1f5f9;
  border-style: dashed;
  color: #94a3b8;
}

.well-grade {
  font-size: 0.68rem;
  font-weight: 700;
  line-height: 1;
}

.well-phage {
  font-size: 0.48rem;
  font-weight: 600;
  color: #475569;
  line-height: 1;
  max-width: 36px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.well-label {
  font-size: 0.48rem;
  font-weight: 600;
  color: #94a3b8;
  line-height: 1;
}

.well-void {
  position: absolute;
  top: -5px;
  left: 50%;
  transform: translateX(-50%);
  font-size: 0.48rem;
  font-weight: 700;
  color: #b91c1c;
  background: #fee2e2;
  border-radius: 3px;
  padding: 0 3px;
  line-height: 1.2;
}

.board-well.voided {
  opacity: 0.5;
  border-style: dashed;
  border-color: #f87171;
}

.board-well.grade-cl {
  background: #bbf7d0;
  border-color: #16a34a;
  color: #14532d;
}

.board-well.grade-ppp {
  background: #93c5fd;
  border-color: #2563eb;
  color: #1e3a8a;
}

.board-well.grade-pp {
  background: #c7d2fe;
  border-color: #4f46e5;
  color: #312e81;
}

.board-well.grade-p {
  background: #fde68a;
  border-color: #d97706;
  color: #78350f;
}

.board-well.grade-pm {
  background: #fed7aa;
  border-color: #ea580c;
  color: #7c2d12;
}

.board-well.grade-neg {
  background: #ffffff;
  color: #94a3b8;
}

.board-side {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.palette {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 4px;
}

.palette-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0;
  padding: 4px 2px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 0.74rem;
  font-weight: 700;
  color: #334155;
  cursor: pointer;
  line-height: 1.2;
}

.palette-btn small {
  font-size: 0.6rem;
  font-weight: 500;
  color: #64748b;
}

.palette-btn.active {
  border-color: #1d4ed8;
  box-shadow: 0 0 0 2px #bfdbfe;
}

.palette-btn.grade-cl {
  background: #dcfce7;
}

.palette-btn.grade-ppp {
  background: #dbeafe;
}

.palette-btn.grade-pp {
  background: #e0e7ff;
}

.palette-btn.grade-p {
  background: #fef3c7;
}

.palette-btn.grade-pm {
  background: #ffedd5;
}

.keyboard-hint {
  margin: 0;
  font-size: 0.68rem;
  color: #64748b;
  line-height: 1.4;
}

.keyboard-hint kbd {
  border: 1px solid #cbd5e1;
  border-radius: 3px;
  padding: 0 3px;
  background: #f8fafc;
  font-size: 0.64rem;
}

.quick-actions {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.quick-actions .wb-btn-outline {
  padding: 2px 8px;
  font-size: 0.72rem;
}

.grade-summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 3px;
}

.summary-cell {
  display: flex;
  align-items: baseline;
  justify-content: center;
  gap: 3px;
  border: 1px solid #e2e8f0;
  border-radius: 5px;
  padding: 2px;
  background: #f8fafc;
}

.summary-cell strong {
  font-size: 0.76rem;
  color: #1e293b;
}

.summary-cell small {
  font-size: 0.58rem;
  color: #64748b;
}

.side-tools {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
}

.side-tool {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 5px;
  padding: 2px 4px;
  font-size: 0.68rem;
  color: #475569;
  cursor: pointer;
}

.side-tool.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
}

.side-tool:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.side-panel {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px;
  max-height: 210px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: #f8fafc;
}

.panel-title {
  margin: 0 0 2px;
  font-size: 0.66rem;
  color: #64748b;
}

.well-table-row {
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) 22px 26px;
  align-items: center;
  gap: 4px;
  font-size: 0.68rem;
  color: #334155;
}

.well-table-jump {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 4px;
  font-size: 0.66rem;
  padding: 0 2px;
  cursor: pointer;
  color: #1d4ed8;
}

.well-table-phage {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.well-table-grade {
  font-weight: 700;
  color: #0f172a;
  text-align: center;
}

.well-table-void {
  font-size: 0.58rem;
  color: #b91c1c;
  background: #fee2e2;
  border-radius: 3px;
  padding: 0 3px;
  text-align: center;
}

.ref-row {
  display: flex;
  gap: 6px;
  align-items: center;
}

.ref-swatch {
  width: 30px;
  height: 22px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.62rem;
  font-weight: 700;
  border: 1px solid #cbd5e1;
  flex-shrink: 0;
}

.ref-text {
  display: flex;
  flex-direction: column;
  font-size: 0.66rem;
  color: #334155;
  min-width: 0;
}

.ref-text small {
  font-size: 0.6rem;
  color: #64748b;
}

.edit-row {
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr) auto;
  gap: 3px;
  align-items: center;
  font-size: 0.66rem;
  color: #334155;
}

.order-open-btn {
  width: 100%;
  padding: 2px 6px;
  font-size: 0.7rem;
}

.edit-label {
  font-weight: 700;
  color: #1d4ed8;
}

.edit-phage {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mini-icon-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 3px;
  font-size: 0.62rem;
  line-height: 1.3;
  padding: 0;
  cursor: pointer;
}

.mini-icon-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.edit-void {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 0.62rem;
  color: #b91c1c;
  white-space: nowrap;
}

.edit-note {
  grid-column: 1 / -1;
  font-size: 0.66rem;
  padding: 2px 4px;
}

.save-wells-btn {
  padding: 3px 8px;
  font-size: 0.72rem;
}

.submit-btn {
  width: 100%;
  padding: 6px 10px;
  font-size: 0.8rem;
}

.submit-hint {
  margin: 0;
  font-size: 0.66rem;
  color: #94a3b8;
  line-height: 1.4;
}

@media (max-width: 1180px) {
  .plate-reading {
    grid-template-columns: 1fr;
  }

  .board-panel {
    width: auto;
    justify-self: stretch;
  }

  .board-body {
    grid-template-columns: 1fr;
  }

  .plate-sidebar {
    max-height: 200px;
    min-height: 0;
  }

  .plate-list {
    flex-direction: row;
    overflow-x: auto;
    overflow-y: hidden;
    gap: 6px;
  }

  .plate-item {
    min-width: 168px;
  }

  .palette {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }

  .board-side {
    max-width: 560px;
  }
}

@media (max-width: 640px) {
  .palette {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
</style>
