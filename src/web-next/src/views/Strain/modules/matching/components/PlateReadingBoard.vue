<script setup lang="ts">
/**
 * MatchingPlateReading - 单板读数录入
 * 左侧板列表、右侧点位点阵；三轮循环录入（0-5 裂解 -> H 晕环 -> T 中心混浊），整板一次提交。
 * 键盘：0-5 赋等级、H/T 或 1 标表型、0 清除、短按空格跳过/长按空格本步全阴、Enter 逐轮跳转、Ctrl+Enter 提交。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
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
import { BioEmptyState, BioStatusBadge, BioTabs, type BioTabItem } from '../../../../../components/ui'
import PlateOrderDialog from './PlateOrderDialog.vue'

const logger = createLogger('MatchingPlateReading')

interface Props {
  panelId: string | null
  panel: MatchingPanel | null
  panels?: MatchingPanel[]
}
const props = withDefaults(defineProps<Props>(), {
  panels: () => [],
})

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'select-panel', panelId: string): void
  (e: 'go-design'): void
  (e: 'create-panel'): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const TIMEPOINT_STORAGE_KEY = 'biobank_plate_read_timepoint'

const READ_TIMEPOINT_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: '', label: '未标注' },
  { value: '24h', label: '18–24h' },
  { value: '48h', label: '48h 复看' },
]

function loadSavedTimepoint(): string {
  try {
    return window.localStorage.getItem(TIMEPOINT_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

function persistTimepoint(val: string): void {
  try {
    if (val) {
      window.localStorage.setItem(TIMEPOINT_STORAGE_KEY, val)
    } else {
      window.localStorage.removeItem(TIMEPOINT_STORAGE_KEY)
    }
  } catch {
    // 忽略隐私模式或受限环境下的存储异常
  }
}

type ReadingPhase = 'grade' | 'halo' | 'turbid'

const READING_PHASE_OPTIONS: ReadonlyArray<{ value: ReadingPhase; step: string; label: string; hint: string }> = [
  { value: 'grade', step: '1', label: '裂解 0-5', hint: '0–5 赋分' },
  { value: 'halo', step: '2', label: '晕环 H', hint: 'H/1 标记 · 0 清' },
  { value: 'turbid', step: '3', label: '混浊 T', hint: 'T/1 标记 · 0 清' },
]

const SPACE_HOLD_MS = 450

const plates = ref<MatchingPlateSummary[]>([])
const selectedPlateId = ref<string | null>(null)
const plate = ref<MatchingPlateDetail | null>(null)
const grades = ref<Record<string, SpotGrade>>({})
/** 单点位可选表型标记（仅阳性孔生效）：H=有晕环，T=中心混浊(疑似温和) */
const haloFlags = ref<Record<string, boolean>>({})
const turbidFlags = ref<Record<string, boolean>>({})
/** 当前键盘三轮录入阶段：裂解 0-5 -> 晕环 H -> 中心混浊 T */
const readingPhase = ref<ReadingPhase>('grade')
const spaceHolding = ref(false)
let spaceHoldTimer: ReturnType<typeof setTimeout> | null = null
let spaceHoldTriggered = false
/** 本板已有读数的原始等级，用于覆盖前提示冲突 */
const originalGrades = ref<Record<string, SpotGrade>>({})
const dirty = ref<Set<string>>(new Set())
/** 本次会话中尚未提交到后端的本地修改点位 */
const unsavedLabels = ref<Set<string>>(new Set())
const activePos = ref(0)
const brushGrade = ref<SpotGrade>('-')
const brushArmed = ref(false)
const activeFlagBrush = ref<'' | 'H' | 'T'>('')
const readTimepoint = ref<string>(loadSavedTimepoint())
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

/** 孔位对照表：按点位顺序展示孔位 → 噬菌体 → 当前等级与 H/T 标记 */
const wellTable = computed(() =>
  [...(plate.value?.wells || [])]
    .sort((a, b) => a.well_index - b.well_index)
    .map((well) => ({
      label: well.well_label,
      phage: well.phage_name,
      status: well.well_status || 'normal',
      grade: grades.value[well.well_label] || '-',
      hasHalo: Boolean(haloFlags.value[well.well_label]),
      isTurbid: Boolean(turbidFlags.value[well.well_label]),
      touched: dirty.value.has(well.well_label),
    }))
)

const GRADE_REFERENCE: ReadonlyArray<{ grade: SpotGrade; title: string; detail: string }> = [
  { grade: 'CL', title: '全裂解', detail: '平板完全透明，无可见菌苔残留' },
  { grade: '+++', title: '强裂解', detail: '透明区大，仅边缘残留薄菌苔' },
  { grade: '++', title: '中等裂解', detail: '明显透亮斑，菌苔仍较完整' },
  { grade: '+', title: '弱裂解', detail: '稀疏噬斑或轻度透亮' },
  { grade: '±', title: '临界', detail: '极弱透亮或个别噬斑，注意排除自外裂解，建议稀释复点' },
  { grade: '-', title: '无裂解', detail: '与对照一致，菌苔完整' },
]

const PHENOTYPE_FLAG_REFERENCE: ReadonlyArray<{ code: 'H' | 'T'; title: string; detail: string }> = [
  { code: 'H', title: '有晕环 (Halo)', detail: '透明斑外圈存在半透明扩展环（常见于解聚酶活性，48h 更易观察）' },
  { code: 'T', title: '中心混浊 (Turbid)', detail: '斑中心出现耐受菌回长或雾状混浊，疑似温和倾向，需挑菌诱导验证溶原' },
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

const flagSummary = computed(() => {
  let halo = 0
  let turbid = 0
  for (const label of assignedLabels.value) {
    if (haloFlags.value[label]) halo += 1
    if (turbidFlags.value[label]) turbid += 1
  }
  return { halo, turbid }
})

function hasHalo(label: string): boolean {
  return Boolean(haloFlags.value[label])
}

function isTurbid(label: string): boolean {
  return Boolean(turbidFlags.value[label])
}

function wellTooltip(label: string): string {
  const well = wellByLabel.value.get(label)
  const parts = [`${label} · ${well?.phageName || '空孔（未指派噬菌体）'}`]
  if (well?.status === 'void') parts.push('已标记异常')
  if (haloFlags.value[label]) parts.push('H 有晕环')
  if (turbidFlags.value[label]) parts.push('T 中心混浊')
  return parts.join(' · ')
}

function setGrade(label: string, grade: SpotGrade): void {
  if (!wellByLabel.value.get(label)?.phageId) return
  grades.value = { ...grades.value, [label]: grade }
  if (grade === '-') {
    if (haloFlags.value[label]) {
      haloFlags.value = { ...haloFlags.value, [label]: false }
    }
    if (turbidFlags.value[label]) {
      turbidFlags.value = { ...turbidFlags.value, [label]: false }
    }
  }
  const next = new Set(dirty.value)
  next.add(label)
  dirty.value = next
  const nextUnsaved = new Set(unsavedLabels.value)
  nextUnsaved.add(label)
  unsavedLabels.value = nextUnsaved
}

function setWellFlagValue(label: string, flag: 'H' | 'T', value: boolean): boolean {
  if (!wellByLabel.value.get(label)?.phageId) return false
  if (value && gradeOf(label) === '-') {
    appStore.showNotification('仅阳性裂解孔可标记 H（晕环）或 T（中心混浊）', 'info')
    return false
  }
  const prev = flag === 'H' ? Boolean(haloFlags.value[label]) : Boolean(turbidFlags.value[label])
  if (flag === 'H') {
    haloFlags.value = { ...haloFlags.value, [label]: value }
  } else {
    turbidFlags.value = { ...turbidFlags.value, [label]: value }
  }
  if (prev !== value || value) {
    const next = new Set(dirty.value)
    next.add(label)
    dirty.value = next
    const nextUnsaved = new Set(unsavedLabels.value)
    nextUnsaved.add(label)
    unsavedLabels.value = nextUnsaved
  }
  return true
}

function toggleWellFlag(label: string, flag: 'H' | 'T'): void {
  const current = flag === 'H' ? Boolean(haloFlags.value[label]) : Boolean(turbidFlags.value[label])
  setWellFlagValue(label, flag, !current)
}

function clearAllFlag(flag: 'H' | 'T'): void {
  const targetMap = flag === 'H' ? { ...haloFlags.value } : { ...turbidFlags.value }
  const touched = new Set(dirty.value)
  const nextUnsaved = new Set(unsavedLabels.value)
  for (const label of assignedLabels.value) {
    if (targetMap[label]) {
      targetMap[label] = false
      touched.add(label)
      nextUnsaved.add(label)
    }
  }
  if (flag === 'H') {
    haloFlags.value = targetMap
  } else {
    turbidFlags.value = targetMap
  }
  dirty.value = touched
  unsavedLabels.value = nextUnsaved
}

function setReadingPhase(phase: ReadingPhase, focusBoard = false): void {
  readingPhase.value = phase
  activePos.value = 0
  if (focusBoard) {
    boardRef.value?.focus()
  }
}

function advanceOrCyclePhase(): void {
  const total = navigableOrder.value.length
  if (total === 0) return
  if (activePos.value < total - 1) {
    moveActive(1)
    return
  }
  if (readingPhase.value === 'grade') {
    setReadingPhase('halo')
  } else if (readingPhase.value === 'halo') {
    setReadingPhase('turbid')
  }
}

function cancelSpaceHold(): void {
  if (spaceHoldTimer !== null) {
    clearTimeout(spaceHoldTimer)
    spaceHoldTimer = null
  }
  spaceHolding.value = false
  spaceHoldTriggered = false
}

function executeSpaceHoldNegative(): void {
  if (readingPhase.value === 'grade') {
    fillAll('-')
    setReadingPhase('halo')
    appStore.showNotification('本板裂解等级已全设为阴性（-），进入 H 晕环轮', 'info')
  } else if (readingPhase.value === 'halo') {
    clearAllFlag('H')
    setReadingPhase('turbid')
    appStore.showNotification('本板晕环 H 已全清，进入 T 混浊轮', 'info')
  } else {
    clearAllFlag('T')
    appStore.showNotification('本板中心混浊 T 已全清，按 Enter 保存并进入下一板', 'info')
  }
}

function applyBrush(label: string): void {
  if (activeFlagBrush.value) {
    toggleWellFlag(label, activeFlagBrush.value)
    return
  }
  if (!brushArmed.value) return
  setGrade(label, brushGrade.value)
}

function selectBrushGrade(grade: SpotGrade): void {
  brushGrade.value = grade
  brushArmed.value = true
  activeFlagBrush.value = ''
}

function selectFlagBrush(flag: 'H' | 'T'): void {
  if (activeFlagBrush.value === flag) {
    activeFlagBrush.value = ''
    return
  }
  activeFlagBrush.value = flag
  brushArmed.value = false
}

function onTimepointChange(event: Event): void {
  const val = (event.target as HTMLSelectElement).value
  readTimepoint.value = val
  persistTimepoint(val)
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
  const nextHalo = { ...haloFlags.value }
  const nextTurbid = { ...turbidFlags.value }
  const touched = new Set(dirty.value)
  const nextUnsaved = new Set(unsavedLabels.value)
  for (const label of assignedLabels.value) {
    next[label] = grade
    if (grade === '-') {
      nextHalo[label] = false
      nextTurbid[label] = false
    }
    touched.add(label)
    nextUnsaved.add(label)
  }
  grades.value = next
  haloFlags.value = nextHalo
  turbidFlags.value = nextTurbid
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
  const nextHalo: Record<string, boolean> = {}
  const nextTurbid: Record<string, boolean> = {}
  const touched = new Set<string>()
  const originals: Record<string, SpotGrade> = {}
  let detectedTimepoint = ''
  for (const well of plate.value.wells) {
    next[well.well_label] = '-'
    nextHalo[well.well_label] = false
    nextTurbid[well.well_label] = false
  }
  for (const assay of plate.value.assays) {
    if (!assay.well_label) continue
    const grade =
      normalizeSpotGrade(assay.spot_grade) || scoreToSpotGrade(assay.lysis_score)
    next[assay.well_label] = grade
    originals[assay.well_label] = grade
    const cond = assay.condition && typeof assay.condition === 'object' ? assay.condition : {}
    nextHalo[assay.well_label] = Boolean(cond.has_halo) && grade !== '-'
    nextTurbid[assay.well_label] = Boolean(cond.is_turbid) && grade !== '-'
    if (!detectedTimepoint && typeof cond.read_timepoint === 'string' && cond.read_timepoint.trim()) {
      detectedTimepoint = cond.read_timepoint.trim()
    }
    touched.add(assay.well_label)
  }
  grades.value = next
  haloFlags.value = nextHalo
  turbidFlags.value = nextTurbid
  originalGrades.value = originals
  if (detectedTimepoint) {
    readTimepoint.value = detectedTimepoint
  }
  dirty.value = touched
  unsavedLabels.value = new Set()
}

let platesListSeq = 0
let plateDetailSeq = 0

async function loadPlates(): Promise<void> {
  const seq = ++platesListSeq
  if (!props.panelId) {
    plates.value = []
    plate.value = null
    return
  }
  loading.value = true
  try {
    const res = await getBridge().listMatchingPlates(props.panelId)
    if (seq !== platesListSeq) return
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
    if (seq !== platesListSeq) return
    logger.error('加载实验板列表失败', err)
    appStore.showNotification('加载实验板列表失败', 'error')
  } finally {
    if (seq === platesListSeq) {
      loading.value = false
    }
  }
}

async function loadPlate(plateId: string): Promise<void> {
  const seq = ++plateDetailSeq
  try {
    const res = await getBridge().getMatchingPlate(plateId)
    if (seq !== plateDetailSeq) return
    if (res?.success === false || !res?.item) {
      plate.value = null
      appStore.showNotification(res?.error || '加载实验板失败', 'error')
      return
    }
    plate.value = res.item
    readingPhase.value = 'grade'
    cancelSpaceHold()
    loadGradesFromAssays()
    syncActiveToFirstUnread()
  } catch (err) {
    if (seq !== plateDetailSeq) return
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
    if (readingPhase.value === 'grade') {
      setReadingPhase('halo')
    } else if (readingPhase.value === 'halo') {
      setReadingPhase('turbid')
    } else {
      void goNextPlate()
    }
    return
  }
  if (key === ' ') {
    event.preventDefault()
    if (event.repeat || spaceHoldTimer !== null || spaceHoldTriggered) return
    spaceHolding.value = true
    spaceHoldTriggered = false
    spaceHoldTimer = setTimeout(() => {
      spaceHoldTimer = null
      spaceHolding.value = false
      spaceHoldTriggered = true
      executeSpaceHoldNegative()
    }, SPACE_HOLD_MS)
    return
  }

  const rawIndex = activeRawIndex.value
  const label = rawIndex >= 0 ? displayPoints.value[rawIndex]?.label : undefined
  const noModifier = !event.ctrlKey && !event.metaKey && !event.altKey

  if (readingPhase.value === 'grade' && noModifier && GRADE_KEY_MAP[key]) {
    if (label) {
      event.preventDefault()
      setGrade(label, GRADE_KEY_MAP[key])
      advanceOrCyclePhase()
    }
    return
  }
  if (readingPhase.value === 'halo' && noModifier) {
    if (key === 'h' || key === 'H' || key === '1') {
      if (label) {
        event.preventDefault()
        if (setWellFlagValue(label, 'H', true)) {
          advanceOrCyclePhase()
        }
      }
      return
    }
    if (key === '0') {
      if (label) {
        event.preventDefault()
        setWellFlagValue(label, 'H', false)
        advanceOrCyclePhase()
      }
      return
    }
  }
  if (readingPhase.value === 'turbid' && noModifier) {
    if (key === 't' || key === 'T' || key === '1') {
      if (label) {
        event.preventDefault()
        if (setWellFlagValue(label, 'T', true)) {
          advanceOrCyclePhase()
        }
      }
      return
    }
    if (key === '0') {
      if (label) {
        event.preventDefault()
        setWellFlagValue(label, 'T', false)
        advanceOrCyclePhase()
      }
      return
    }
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
    default:
      break
  }
}

function handleKeyup(event: KeyboardEvent): void {
  if (event.key !== ' ') return
  event.preventDefault()
  const alreadyTriggered = spaceHoldTriggered
  cancelSpaceHold()
  if (!alreadyTriggered && plate.value) {
    advanceOrCyclePhase()
  }
}

function buildPendingReadings(): PlateReadingInput[] {
  return assignedLabels.value
    .filter((label) => dirty.value.has(label))
    .map((label) => {
      const grade = grades.value[label] || '-'
      const isPositive = grade !== '-'
      return {
        well_label: label,
        spot_grade: grade,
        has_halo: isPositive ? Boolean(haloFlags.value[label]) : false,
        is_turbid: isPositive ? Boolean(turbidFlags.value[label]) : false,
        read_timepoint: readTimepoint.value || null,
        assay_date: props.panel?.assay_date || undefined,
        operator: props.panel?.operator || undefined,
      }
    })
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

function statusTone(status: string): string {
  if (status === 'read') return 'completed'
  if (status === 'void') return 'failed'
  if (status === 'spotted') return 'info'
  return 'neutral'
}

const plateFilterTabs: BioTabItem[] = [
  { value: 'all', label: '全部' },
  { value: 'designed', label: '未读' },
  { value: 'read', label: '已读' },
]

function onSelectPlateFilter(val: string): void {
  if (val === 'all' || val === 'designed' || val === 'read') {
    statusFilter.value = val
  }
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

onBeforeUnmount(() => {
  cancelSpaceHold()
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
        <BioTabs
          :model-value="statusFilter"
          :items="plateFilterTabs"
          variant="pill"
          size="sm"
          aria-label="实验板状态筛选"
          @update:model-value="onSelectPlateFilter"
        />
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
            <BioStatusBadge :status="statusTone(item.status)" :label="statusLabel(item.status)" size="sm" />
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

    <section class="board-panel wb-card" :class="{ 'is-empty': !plate }">
      <div v-if="!plate" class="board-empty" data-testid="plate-reading-empty">
        <BioEmptyState
          v-if="loading"
          title="正在加载实验板..."
          :compact="true"
          icon="loader"
        />
        <BioEmptyState
          v-else-if="!panelId"
          title="尚未选择配型实验面板"
          description="板读数按具体实验面板下的实验板录入；请先从下方选择一个已有实验面板，或新建实验面板并生成板位。"
          icon="inbox"
        >
          <template #actions>
            <div class="board-empty-actions-stack">
              <div v-if="props.panels.length > 0" class="empty-panel-picks">
                <button
                  v-for="item in props.panels"
                  :key="item.id"
                  type="button"
                  class="empty-panel-chip"
                  :data-testid="`empty-pick-panel-${item.id}`"
                  @click="emit('select-panel', item.id)"
                >
                  <strong>{{ item.name }}</strong>
                  <small v-if="typeof item.assay_count === 'number'">{{ item.assay_count }} 条测定</small>
                </button>
              </div>
              <div class="empty-actions">
                <button
                  type="button"
                  class="wb-btn-primary"
                  data-testid="empty-go-design-btn"
                  @click="emit('go-design')"
                >
                  前往实验设计
                </button>
                <button
                  type="button"
                  class="wb-btn-outline"
                  data-testid="empty-create-panel-btn"
                  @click="emit('create-panel')"
                >
                  + 新建实验面板
                </button>
              </div>
            </div>
          </template>
        </BioEmptyState>
        <BioEmptyState
          v-else-if="plates.length === 0"
          title="当前面板暂无实验板"
          description="先在「实验设计」中勾选宿主菌与噬菌体并生成实验板，即可回到本页按三轮键盘流（0-5 → H → T）快速录数。"
          icon="inbox"
        >
          <template #actions>
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="empty-go-design-btn"
              @click="emit('go-design')"
            >
              前往实验设计生成板
            </button>
          </template>
        </BioEmptyState>
        <BioEmptyState
          v-else
          title="选择左侧实验板开始读数"
          description="点击左侧列表中的任意实验板，即可进入三轮键盘循环与画笔读数。"
          icon="inbox"
        />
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
            <div class="phase-strip" data-testid="reading-phase-strip">
              <button
                v-for="item in READING_PHASE_OPTIONS"
                :key="item.value"
                type="button"
                class="phase-pill"
                :class="[`phase-${item.value}`, { active: readingPhase === item.value }]"
                :data-testid="`phase-btn-${item.value}`"
                @click="setReadingPhase(item.value, true)"
              >
                <span class="phase-step">{{ item.step }}</span>
                <strong>{{ item.label }}</strong>
                <small>{{ item.hint }}</small>
              </button>
              <span v-if="spaceHolding" class="space-hold-tip">按住清本步…松开跳过</span>
            </div>

            <div
              ref="boardRef"
              class="board-canvas"
              :class="[
                plate.layout?.shape === 'round' ? 'board-round' : 'board-square',
                `canvas-phase-${readingPhase}`,
              ]"
              tabindex="0"
              data-testid="plate-board"
              @keydown="handleKeydown"
              @keyup="handleKeyup"
              @blur="cancelSpaceHold"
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
                :title="wellTooltip(point.label)"
                :data-testid="`board-well-${point.label}`"
                @click="onWellClick(point.label, idx)"
              >
                <span v-if="hasHalo(point.label) || isTurbid(point.label)" class="well-flags">
                  <span
                    v-if="hasHalo(point.label)"
                    class="well-flag flag-h"
                    :data-testid="`well-flag-H-${point.label}`"
                  >
                    H
                  </span>
                  <span
                    v-if="isTurbid(point.label)"
                    class="well-flag flag-t"
                    :data-testid="`well-flag-T-${point.label}`"
                  >
                    T
                  </span>
                </span>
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
              已录 {{ readCount }}/{{ assignedLabels.length }} · 短按 <kbd>空格</kbd> 跳过、长按本步全阴 · <kbd>Enter</kbd> 下一轮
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

            <div class="flag-palette" data-testid="flag-palette">
              <button
                type="button"
                class="flag-brush-btn flag-brush-h"
                :class="{ active: activeFlagBrush === 'H' }"
                data-testid="flag-brush-H"
                @click="selectFlagBrush('H')"
              >
                <span class="flag-dot flag-h">H</span>
                <span>有晕环</span>
                <small v-if="flagSummary.halo > 0">{{ flagSummary.halo }}</small>
              </button>
              <button
                type="button"
                class="flag-brush-btn flag-brush-t"
                :class="{ active: activeFlagBrush === 'T' }"
                data-testid="flag-brush-T"
                @click="selectFlagBrush('T')"
              >
                <span class="flag-dot flag-t">T</span>
                <span>中心混浊</span>
                <small v-if="flagSummary.turbid > 0">{{ flagSummary.turbid }}</small>
              </button>
            </div>

            <p class="keyboard-hint">
              键盘按三轮循环：<kbd>0</kbd>–<kbd>5</kbd> 录完自动回首位进 <kbd>H</kbd> 轮（<kbd>H</kbd>/<kbd>1</kbd> 标、<kbd>0</kbd> 清）再进 <kbd>T</kbd> 轮（<kbd>T</kbd>/<kbd>1</kbd> 标、<kbd>0</kbd> 清）；
              短按 <kbd>空格</kbd> 跳过本孔，长按 <kbd>空格</kbd> 本步全阴；<kbd>Enter</kbd> 逐轮跳转（0-5→H→T→下一板），<kbd>Ctrl</kbd>+<kbd>Enter</kbd> 随时提交。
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
                <span class="well-table-grade">
                  {{ row.grade }}
                  <span v-if="row.hasHalo" class="table-flag flag-h">H</span>
                  <span v-if="row.isTurbid" class="table-flag flag-t">T</span>
                </span>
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
              <p class="panel-title ref-flag-title">可选形态标记（仅阳性孔）</p>
              <div v-for="item in PHENOTYPE_FLAG_REFERENCE" :key="item.code" class="ref-flag-row">
                <span class="ref-swatch" :class="item.code === 'H' ? 'flag-h' : 'flag-t'">{{ item.code }}</span>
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

            <label class="timepoint-bar">
              <span>读板时点</span>
              <select
                :value="readTimepoint"
                class="wb-select timepoint-select"
                data-testid="read-timepoint-select"
                @change="onTimepointChange"
              >
                <option v-for="opt in READ_TIMEPOINT_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>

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

<style scoped src="./PlateReadingBoard.css"></style>
