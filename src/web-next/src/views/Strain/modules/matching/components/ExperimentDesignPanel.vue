<script setup lang="ts">
/**
 * MatchingExperimentDesign - 配型实验设计（紧凑双栏）
 * 左栏：宿主 / 噬菌体范围（支持编号区间、拖拽框选）；右栏：实验信息、板型与排布、规模预演与生成。
 * 布局几何由 utils/plateLayout 统一生成（方皿与圆皿都用行列网格），后端仅校验。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import MatchingPlateOrderDialog from './PlateOrderDialog.vue'
import GenusFilterSelect from './GenusFilterSelect.vue'
import { getBridge } from '../../../../../bridge'
import type { MatchingPanel } from '../../../../../bridge/domains/biobankMatching'
import { useAppStore } from '../../../../../stores/app'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useStrainStore } from '../../../../../stores/strain'
import { createLogger } from '../../../../../utils/logger'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import {
  buildRowCounts,
  estimatePlates,
  generateRowLayout,
  orderPointsForFill,
  PLATE_PRESETS,
  type DishShape,
  type FillOrder,
  type PlateLayout,
  type PlatePoint,
} from '../../../../../utils/plateLayout'

const logger = createLogger('MatchingExperimentDesign')

interface Props {
  panelId: string | null
  panel: MatchingPanel | null
}
const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'generated', plateCount: number): void
  (e: 'go-reading'): void
  (e: 'select-panel', panelId: string): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()
const strainStore = useStrainStore()

const experimentCode = ref('')
const assayDate = ref('')
const operator = ref('')
const newExperimentName = ref('')
const creating = ref(false)
const hostKeyword = ref('')
const phageKeyword = ref('')
const hostGenusSel = ref<string[]>([])
const hostSpeciesSel = ref<string[]>([])
const phageGenusSel = ref<string[]>([])
const phageSpeciesSel = ref<string[]>([])
const hostRange = ref('')
const phageRange = ref('')
const selectedHostIds = ref<string[]>([])
const selectedPhageIds = ref<string[]>([])
const dishShape = ref<DishShape>('square')
const rowCounts = ref<number[]>(buildRowCounts(36))
const rowCount = ref(rowCounts.value.length)
const fillOrder = ref<FillOrder>('row')
const pointOrder = ref<string[] | null>(null)
/** 板图编辑器返回的点位几何（自由摆放/占位孔）；为空时按行列规则生成 */
const layoutOverride = ref<PlatePoint[] | null>(null)
/** 正在从已保存实验回填时，抑制行数 watch 清空自定义顺序 */
let restoringRows = false
const orderDialogOpen = ref(false)
const replicateCount = ref(1)
const generating = ref(false)
const generatedSummary = ref('')

const hostListRef = ref<HTMLElement | null>(null)
const phageListRef = ref<HTMLElement | null>(null)
// 拖拽框选结束后浏览器仍会派发 click，用该标记抑制一次误触切换
let suppressNextClick = false
const dragState = ref<{
  kind: 'host' | 'phage'
  startX: number
  startY: number
  currentX: number
  currentY: number
  /** 起点样本当时是否已选中：已选中则本次拖拽按「取消选择」处理 */
  deselecting: boolean
} | null>(null)

function compareRecordCode(a: RecordLike, b: RecordLike): number {
  const codeA = String(a.sampleCode || a.name || '').trim()
  const codeB = String(b.sampleCode || b.name || '').trim()
  return codeA.localeCompare(codeB, 'zh-Hans-CN', { numeric: true, sensitivity: 'base' })
}

const allHosts = computed(() =>
  strainStore.records.filter((r) => r.sampleType === 'Bacteria').sort(compareRecordCode)
)
const allPhages = computed(() =>
  strainStore.records.filter((r) => r.sampleType === 'Phage').sort(compareRecordCode)
)

interface RecordLike {
  id: string
  name: string
  sampleCode?: string
  species: string
  strain?: string
  accession?: string
}

function filterRecords(records: RecordLike[], keyword: string): RecordLike[] {
  const q = keyword.trim().toLowerCase()
  if (!q) return records
  return records.filter((r) =>
    [r.name, r.sampleCode, r.species, r.strain, r.accession]
      .filter(Boolean)
      .some((v) => String(v).toLowerCase().includes(q))
  )
}

const hostCandidates = computed(() =>
  filterRecords(allHosts.value as RecordLike[], hostKeyword.value).filter((record) =>
    matchesGenusFilter(record, hostGenusSel.value, hostSpeciesSel.value)
  )
)
const phageCandidates = computed(() =>
  filterRecords(allPhages.value as RecordLike[], phageKeyword.value).filter((record) =>
    matchesGenusFilter(record, phageGenusSel.value, phageSpeciesSel.value)
  )
)

/** 属/种筛选：选属=整属，选种=仅该种；都为空=全部 */
function matchesGenusFilter(record: RecordLike, genera: string[], speciesNames: string[]): boolean {
  if (genera.length === 0 && speciesNames.length === 0) return true
  if (genera.includes(genusOf(record))) return true
  return Boolean(record.species && speciesNames.includes(record.species))
}

/** 属码：优先用台账 codeGenus，其次取编号前缀（SMPS0001 → SMPS、HJBV0001 → HJBV） */
function genusOf(record: RecordLike): string {
  const codeGenus = (record as { codeGenus?: string }).codeGenus
  if (codeGenus && String(codeGenus).trim()) return String(codeGenus).trim().toUpperCase()
  const code = (record.sampleCode || record.name || '').toUpperCase()
  const match = code.match(/^([A-Z]{2,6})/)
  return match?.[1] ?? '其他'
}

interface GenusSpeciesCount {
  name: string
  count: number
}

interface GenusGroup {
  code: string
  count: number
  species: GenusSpeciesCount[]
}

function buildGenusGroups(records: RecordLike[]): GenusGroup[] {
  const map = new Map<string, GenusGroup>()
  for (const record of records) {
    const code = genusOf(record)
    const entry = map.get(code) ?? { code, count: 0, species: [] }
    entry.count += 1
    const speciesName = (record.species || '').trim()
    if (speciesName) {
      const existing = entry.species.find((item) => item.name === speciesName)
      if (existing) existing.count += 1
      else entry.species.push({ name: speciesName, count: 1 })
    }
    map.set(code, entry)
  }
  for (const group of map.values()) {
    group.species.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
  }
  return [...map.values()].sort((a, b) => a.code.localeCompare(b.code))
}

const hostGenusOptions = computed(() => buildGenusGroups(allHosts.value as RecordLike[]))
const phageGenusOptions = computed(() => buildGenusGroups(allPhages.value as RecordLike[]))

const layout = computed<PlateLayout>(() => {
  const base = generateRowLayout(dishShape.value, rowCounts.value)
  const override = layoutOverride.value
  let result: PlateLayout =
    override && override.length
      ? {
          ...base,
          capacity: override.length,
          points: override.map((point) => ({ ...point })),
        }
      : base
  const custom = pointOrder.value
  if (custom) {
    const labels = new Set(result.points.map((point) => point.label))
    const filtered = custom.filter((label) => labels.has(label))
    if (filtered.length) result = { ...result, point_order: filtered }
  }
  return result
})
const layoutWarnings = computed(() => layout.value.warnings)
const gridSummary = computed(() => {
  const counts = rowCounts.value.filter((count) => count > 0)
  if (counts.length === 0) return '0 行'
  const min = Math.min(...counts)
  const max = Math.max(...counts)
  return min === max ? `${counts.length} 行 × ${min} 列` : `${counts.length} 行（每行 ${min}~${max} 点）`
})

const usableCapacity = computed(() => {
  const placeholders = layout.value.points.filter((point) => point.placeholder).length
  return Math.max(1, layout.value.capacity - placeholders)
})

const preview = computed(() =>
  estimatePlates(
    selectedHostIds.value.length,
    selectedPhageIds.value.length,
    usableCapacity.value,
    replicateCount.value
  )
)

const canGenerate = computed(
  () =>
    Boolean(props.panelId) &&
    selectedHostIds.value.length > 0 &&
    selectedPhageIds.value.length > 0 &&
    layout.value.capacity > 0 &&
    !generating.value
)

const presets = computed(() => PLATE_PRESETS[dishShape.value])

const presetSelectValue = computed<number>({
  get: () => {
    const total = layout.value.capacity
    const matched = presets.value.find((preset) => preset.capacity === total)
    return matched ? matched.capacity : -1
  },
  set: (value: number) => {
    if (value > 0) applyRowCounts(buildRowCounts(value))
  },
})

function applyRowCounts(next: number[]): void {
  rowCounts.value = next.length ? next : [6]
  rowCount.value = rowCounts.value.length
}

/** 从已保存的布局回算逐行点数，支持不等长行。 */
function rowCountsFromLayout(points: Array<{ row: number | null }> | undefined): number[] | null {
  if (!points || points.length === 0) return null
  const buckets = new Map<number, number>()
  for (const point of points) {
    const row = point.row ?? 0
    buckets.set(row, (buckets.get(row) ?? 0) + 1)
  }
  return [...buckets.entries()].sort((a, b) => a[0] - b[0]).map(([, count]) => count)
}

function onRowCountChange(value: number): void {
  const target = Math.max(1, Math.min(26, Math.round(Number(value) || 1)))
  const next = [...rowCounts.value]
  while (next.length < target) next.push(next[next.length - 1] ?? 6)
  rowCounts.value = next.slice(0, target)
  rowCount.value = rowCounts.value.length
}

function onRowPointsChange(index: number, value: number): void {
  const target = Math.max(1, Math.min(26, Math.round(Number(value) || 1)))
  const next = [...rowCounts.value]
  next[index] = target
  rowCounts.value = next
}

function toggleOrderEditor(): void {
  orderDialogOpen.value = true
}

/** 板图编辑器给出的标签顺序与点位几何（含自由摆放/占位孔） */
async function applyPointOrder(payload: { order: string[]; points: PlatePoint[] }): Promise<void> {
  pointOrder.value = payload.order
  layoutOverride.value = payload.points.map((point) => ({ ...point }))
  orderDialogOpen.value = false
  if (!props.panelId) {
    appStore.showNotification('点位顺序已应用', 'success')
    return
  }
  let hasPlates = false
  try {
    const res = await getBridge().listMatchingPlates(props.panelId)
    hasPlates = Array.isArray(res?.items) && res.items.length > 0
  } catch (err) {
    logger.warn('检查当前实验是否已生成实验板失败', err)
    hasPlates = false
  }
  if (!hasPlates) {
    appStore.showNotification('点位顺序已应用，生成实验板后生效', 'success')
    return
  }
  if (!canGenerate.value) {
    appStore.showNotification('顺序已应用；补齐宿主/噬菌体范围后重新生成实验板即可生效', 'info')
    return
  }
  const confirmed = await confirmDialog.confirm({
    title: '让新点位顺序生效',
    message:
      '检测到该实验已经生成过实验板。是否立即按新顺序重新生成？已录入读数的板会保留原顺序，避免读数错位。',
    confirmText: '重新生成',
    cancelText: '稍后手动生成',
  })
  if (!confirmed) {
    appStore.showNotification('顺序已应用；请点击「生成实验板」使其生效', 'info')
    return
  }
  await handleGenerate()
}

const defaultOrder = computed(() =>
  orderPointsForFill(layout.value, fillOrder.value)
    .map((idx) => layout.value.points[idx]?.label ?? '')
    .filter(Boolean)
)

/** 已选噬菌体编号（按选择顺序），板图编辑器里按「第几位」显示 */
const selectedPhageCodes = computed(() =>
  allPhages.value
    .filter((record) => selectedPhageIds.value.includes(record.id))
    .map((record) => recordLabel(record))
)

function resetOrder(): void {
  pointOrder.value = null
  layoutOverride.value = null
}

watch(
  () => rowCounts.value.join(','),
  () => {
    if (restoringRows) return
    pointOrder.value = null
    layoutOverride.value = null
    orderDialogOpen.value = false
  }
)

const marqueeStyle = computed(() => {
  const drag = dragState.value
  if (!drag) return {}
  const left = Math.min(drag.startX, drag.currentX)
  const top = Math.min(drag.startY, drag.currentY)
  return {
    left: `${left}px`,
    top: `${top}px`,
    width: `${Math.abs(drag.currentX - drag.startX)}px`,
    height: `${Math.abs(drag.currentY - drag.startY)}px`,
  }
})

function defaultCode(): string {
  const now = new Date()
  const mmdd = `${String(now.getMonth() + 1).padStart(2, '0')}${String(now.getDate()).padStart(2, '0')}`
  return `E${mmdd}`
}

function resetFromPanel(): void {
  const panel = props.panel
  restoringRows = true
  experimentCode.value = panel?.experiment_code || defaultCode()
  assayDate.value = panel?.assay_date || new Date().toISOString().slice(0, 10)
  operator.value = panel?.operator || ''
  const scope = (panel?.layout as { scope?: { hosts?: Array<{ id?: string; sample_id?: string }>; phages?: Array<{ id?: string; sample_id?: string }> } } | null)?.scope
  selectedHostIds.value = (scope?.hosts || [])
    .map((h) => h.id || h.sample_id || '')
    .filter(Boolean)
  selectedPhageIds.value = (scope?.phages || [])
    .map((p) => p.id || p.sample_id || '')
    .filter(Boolean)
  if (panel?.dish_shape === 'round' || panel?.dish_shape === 'square') {
    dishShape.value = panel.dish_shape
  }
  const savedRows = rowCountsFromLayout(
    (panel?.layout as { points?: Array<{ row: number | null }> } | null)?.points
  )
  if (savedRows) applyRowCounts(savedRows)
  else if (panel?.plate_capacity) applyRowCounts(buildRowCounts(panel.plate_capacity))
  const savedPoints = (panel?.layout as { points?: PlatePoint[] } | null)?.points
  if (savedPoints && savedPoints.length) {
    layoutOverride.value = savedPoints.map((point) => ({ ...point }))
  } else {
    layoutOverride.value = null
  }
  const savedOrder = (panel?.layout as { point_order?: string[] } | null)?.point_order
  pointOrder.value = savedOrder && savedOrder.length ? [...savedOrder] : null
  orderDialogOpen.value = false
  if (panel?.fill_order === 'row' || panel?.fill_order === 'col' || panel?.fill_order === 'serpentine') {
    fillOrder.value = panel.fill_order
  }
  if (panel?.replicate_count) replicateCount.value = panel.replicate_count
  generatedSummary.value = ''
  void nextTick(() => {
    restoringRows = false
  })
}

function toggleSelection(list: string[], id: string): string[] {
  return list.includes(id) ? list.filter((item) => item !== id) : [...list, id]
}

function onShapeChange(shape: DishShape): void {
  dishShape.value = shape
  pointOrder.value = null
  layoutOverride.value = null
  applyRowCounts(buildRowCounts(PLATE_PRESETS[shape][0]?.capacity ?? 24))
}

function recordLabel(record: { name: string; sampleCode?: string }): string {
  return record.sampleCode || record.name
}

function setListSelection(kind: 'host' | 'phage', ids: string[]): void {
  if (kind === 'host') selectedHostIds.value = ids
  else selectedPhageIds.value = ids
}

function selectAll(kind: 'host' | 'phage'): void {
  const ids = (kind === 'host' ? hostCandidates.value : phageCandidates.value).map((r) => r.id)
  setListSelection(kind, ids)
}

function clearSelection(kind: 'host' | 'phage'): void {
  setListSelection(kind, [])
}

function compareCode(a: string, b: string): number {
  const ma = a.match(/^(.*?)(\d+)$/)
  const mb = b.match(/^(.*?)(\d+)$/)
  if (ma && mb && (ma[1] ?? '').toUpperCase() === (mb[1] ?? '').toUpperCase()) {
    return Number(ma[2] ?? 0) - Number(mb[2] ?? 0)
  }
  return a.localeCompare(b)
}

/** 解析编号区间：优先用 `~`/`～`/`至`/`到` 分隔，其次用 `-`；第二段可只写数字（如 HJBV0001-10）。 */
function parseCodeRange(text: string): { start: string; end: string } | null {
  const cleaned = text.trim()
  if (!cleaned) return null
  const explicitSep = /\s*(?:~|～|至|到)\s*/.test(cleaned)
  const parts = explicitSep
    ? cleaned.split(/\s*(?:~|～|至|到)\s*/).filter(Boolean)
    : cleaned.split(/\s*-\s*/).filter(Boolean)
  const first = parts[0]
  if (!first) return null
  if (parts.length === 1) return { start: first.toUpperCase(), end: first.toUpperCase() }
  if (parts.length !== 2) return null
  const second = parts[1]
  if (!second) return null
  const firstMatch = first.match(/^(.*?)(\d+)$/)
  const secondDigits = second.match(/^(\d+)$/)
  const start = first.toUpperCase()
  let end = second.toUpperCase()
  if (firstMatch && secondDigits && firstMatch[1] !== undefined && firstMatch[2] !== undefined && secondDigits[1] !== undefined) {
    end = `${firstMatch[1]}${secondDigits[1].padStart(firstMatch[2].length, '0')}`.toUpperCase()
  }
  return { start, end }
}

function applyCodeRange(kind: 'host' | 'phage'): void {
  const raw = kind === 'host' ? hostRange.value : phageRange.value
  const parsed = parseCodeRange(raw)
  if (!parsed) {
    appStore.showNotification('编号区间格式示例：HJBV0001-HJBV0010', 'warning')
    return
  }
  const pool = (kind === 'host' ? allHosts.value : allPhages.value) as RecordLike[]
  const hits = pool.filter((record) => {
    const code = recordLabel(record).toUpperCase()
    return compareCode(code, parsed.start) >= 0 && compareCode(code, parsed.end) <= 0
  })
  setListSelection(kind, hits.map((r) => r.id))
  if (kind === 'host') hostRange.value = ''
  else phageRange.value = ''
  appStore.showNotification(
    hits.length ? `已按编号区间选中 ${hits.length} 个${kind === 'host' ? '宿主' : '噬菌体'}` : '区间内没有匹配编号',
    hits.length ? 'success' : 'info'
  )
}

function listEl(kind: 'host' | 'phage'): HTMLElement | null {
  return kind === 'host' ? hostListRef.value : phageListRef.value
}

function selectGenus(kind: 'host' | 'phage'): void {
  const genera = kind === 'host' ? hostGenusSel.value : phageGenusSel.value
  const speciesNames = kind === 'host' ? hostSpeciesSel.value : phageSpeciesSel.value
  const pool = (kind === 'host' ? allHosts.value : allPhages.value) as RecordLike[]
  if (genera.length === 0 && speciesNames.length === 0) {
    setListSelection(kind, pool.map((record) => record.id))
    appStore.showNotification(`已选中全部 ${pool.length} 个样本`, 'success')
    return
  }
  const ids = pool.filter((record) => matchesGenusFilter(record, genera, speciesNames)).map((record) => record.id)
  const hint = [
    genera.length ? `${genera.join('/')} 属` : '',
    speciesNames.length ? `${speciesNames.join('/')} 种` : '',
  ]
    .filter(Boolean)
    .join(' + ')
  setListSelection(kind, ids)
  appStore.showNotification(`已选中 ${hint} 的 ${ids.length} 个样本`, 'success')
}

function onItemClick(kind: 'host' | 'phage', id: string): void {
  if (suppressNextClick) {
    suppressNextClick = false
    return
  }
  if (kind === 'host') selectedHostIds.value = toggleSelection(selectedHostIds.value, id)
  else selectedPhageIds.value = toggleSelection(selectedPhageIds.value, id)
}

function onListPointerDown(kind: 'host' | 'phage', event: PointerEvent): void {
  if (event.button !== 0) return
  const target = event.target as HTMLElement
  if (target.closest('input, button, textarea, a')) return
  const container = listEl(kind)
  if (!container) return
  suppressNextClick = false
  const origin = target.closest<HTMLElement>('[data-record-id]')
  const originId = origin?.dataset.recordId
  const current = kind === 'host' ? selectedHostIds.value : selectedPhageIds.value
  const rect = container.getBoundingClientRect()
  const x = event.clientX - rect.left
  const y = event.clientY - rect.top
  dragState.value = {
    kind,
    startX: x,
    startY: y,
    currentX: x,
    currentY: y,
    deselecting: Boolean(originId && current.includes(originId)),
  }
  if (typeof container.setPointerCapture === 'function') {
    try {
      container.setPointerCapture(event.pointerId)
    } catch {
      // 指针捕获在部分环境（如测试）不可用，忽略即可
    }
  }
}

function onListPointerMove(event: PointerEvent): void {
  const drag = dragState.value
  if (!drag) return
  const container = listEl(drag.kind)
  if (!container) return
  const rect = container.getBoundingClientRect()
  dragState.value = {
    ...drag,
    currentX: event.clientX - rect.left,
    currentY: event.clientY - rect.top,
  }
}

function onListPointerUp(event: PointerEvent): void {
  void event
  const drag = dragState.value
  dragState.value = null
  if (!drag) return
  const container = listEl(drag.kind)
  if (!container) return
  const rect = container.getBoundingClientRect()
  const left = Math.min(drag.startX, drag.currentX) + rect.left
  const right = Math.max(drag.startX, drag.currentX) + rect.left
  const top = Math.min(drag.startY, drag.currentY) + rect.top
  const bottom = Math.max(drag.startY, drag.currentY) + rect.top
  // 位移太小视作普通点击，交给复选框处理
  if (right - left < 4 && bottom - top < 4) return
  suppressNextClick = true

  const hits: string[] = []
  container.querySelectorAll<HTMLElement>('[data-record-id]').forEach((node) => {
    const itemRect = node.getBoundingClientRect()
    const intersects =
      itemRect.left < right && itemRect.right > left && itemRect.top < bottom && itemRect.bottom > top
    if (intersects) {
      const id = node.dataset.recordId
      if (id) hits.push(id)
    }
  })
  if (hits.length === 0) return
  const current = drag.kind === 'host' ? selectedHostIds.value : selectedPhageIds.value
  const hitSet = new Set(hits)
  const next = drag.deselecting
    ? current.filter((id) => !hitSet.has(id))
    : Array.from(new Set([...current, ...hits]))
  setListSelection(drag.kind, next)
}

function onEnterCreateExperiment(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void createExperiment()
}

function onEnterApplyRange(kind: 'host' | 'phage', event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  applyCodeRange(kind)
}

async function createExperiment(): Promise<void> {
  const name = newExperimentName.value.trim()
  if (!name) return
  creating.value = true
  try {
    const res = await getBridge().createMatchingPanel({ name, assay_method: 'spot' })
    if (res?.success === false || !res?.item) {
      appStore.showNotification(res?.error || '创建实验失败', 'error')
      return
    }
    appStore.showNotification(`已创建配型实验「${res.item.name}」`, 'success')
    newExperimentName.value = ''
    emit('select-panel', res.item.id)
  } catch (err) {
    logger.error('创建实验异常', err)
    appStore.showNotification('创建实验失败', 'error')
  } finally {
    creating.value = false
  }
}

async function handleGenerate(): Promise<void> {
  if (!props.panelId || !canGenerate.value) return
  // 其他设备可能只加载了部分台账：先核对已选 ID 是否都能在本地记录中找到，避免静默少生成板
  const missingHosts = selectedHostIds.value.filter((id) => !allHosts.value.some((record) => record.id === id))
  const missingPhages = selectedPhageIds.value.filter((id) => !allPhages.value.some((record) => record.id === id))
  if (missingHosts.length > 0 || missingPhages.length > 0) {
    appStore.showNotification(
      `有 ${missingHosts.length} 个宿主、${missingPhages.length} 个噬菌体尚未加载，正在重新拉取台账…`,
      'warning'
    )
    await strainStore.initFromDatabase?.(true)
    await nextTick()
    const stillMissingHosts = selectedHostIds.value.filter((id) => !allHosts.value.some((record) => record.id === id))
    const stillMissingPhages = selectedPhageIds.value.filter((id) => !allPhages.value.some((record) => record.id === id))
    if (stillMissingHosts.length > 0 || stillMissingPhages.length > 0) {
      appStore.showNotification(
        `已选样本仍有 ${stillMissingHosts.length} 个宿主、${stillMissingPhages.length} 个噬菌体未找到，已取消生成；请刷新台账后重试`,
        'error'
      )
      return
    }
  }
  const hostRecords = allHosts.value.filter((r) => selectedHostIds.value.includes(r.id))
  const phageRecords = allPhages.value.filter((r) => selectedPhageIds.value.includes(r.id))
  generating.value = true
  try {
    const res = await getBridge().generateMatchingPlates(props.panelId, {
      hosts: hostRecords.map((r) => ({
        sample_id: r.id,
        name: recordLabel(r),
        species: r.species,
      })),
      phages: phageRecords.map((r) => ({
        sample_id: r.id,
        name: recordLabel(r),
        species: r.species,
      })),
      layout: layout.value,
      fill_order: fillOrder.value,
      replicate_count: replicateCount.value,
      experiment_code: experimentCode.value.trim() || undefined,
      operator: operator.value.trim() || undefined,
      assay_date: assayDate.value || undefined,
    })
    if (res?.success === false) {
      appStore.showNotification(res.error || '生成实验板失败', 'error')
      return
    }
    if (res?.warning) {
      appStore.showNotification(res.warning, 'warning')
    }
    const plateCount = Number(res?.generated_plates || res?.plates?.length || 0)
    generatedSummary.value = `已生成 ${plateCount} 块板 · 实验短码 ${res?.experiment_code || experimentCode.value}`
    appStore.showNotification(`实验设计已保存，共 ${plateCount} 块板`, 'success')
    emit('generated', plateCount)
  } catch (err) {
    logger.error('生成实验板异常', err)
    appStore.showNotification('生成实验板失败', 'error')
  } finally {
    generating.value = false
  }
}

onMounted(() => {
  resetFromPanel()
  if (!strainStore.isInitialized) {
    void strainStore.initFromDatabase?.(true)
  }
})

watch(
  () => props.panel?.id,
  () => resetFromPanel()
)
</script>

<template>
  <div class="experiment-design">
    <section v-if="!panelId" class="wb-card create-card" data-testid="create-experiment-card">
      <span class="step-badge">Step 0</span>
      <input
        v-model="newExperimentName"
        class="wb-input create-name-input"
        data-testid="new-experiment-name-input"
        placeholder="命名本次配型实验，例如 2026-12 肺炎克雷伯菌宿主谱"
        @keydown.enter="onEnterCreateExperiment"
      />
      <button
        type="button"
        class="wb-btn-primary"
        data-testid="create-experiment-btn"
        :disabled="creating || !newExperimentName.trim()"
        @click="createExperiment"
      >
        {{ creating ? '创建中...' : '创建实验' }}
      </button>
    </section>

    <div class="design-grid">
      <!-- 左栏：范围选择 -->
      <section class="wb-card step-card scope-card">
        <header class="step-header">
          <span class="step-badge">Step 2</span>
          <h3>菌株 / 噬菌体范围</h3>
          <span class="step-hint">一板一宿主；支持编号区间与拖拽框选</span>
        </header>

        <div class="scope-grid">
          <div class="scope-column">
            <div class="scope-toolbar">
              <strong>宿主菌</strong>
              <span class="scope-count">{{ selectedHostIds.length }}/{{ allHosts.length }}</span>
              <span class="scope-actions">
                <button type="button" class="mini-btn" @click="selectAll('host')">全选筛选</button>
                <button type="button" class="mini-btn" @click="clearSelection('host')">清空</button>
              </span>
            </div>
            <div class="genus-row">
              <GenusFilterSelect
                v-model="hostGenusSel"
                v-model:species-value="hostSpeciesSel"
                :genera="hostGenusOptions"
                :total="allHosts.length"
                testid="host-genus-select"
              />
              <button
                type="button"
                class="mini-btn"
                data-testid="select-host-genus-btn"
                @click="selectGenus('host')"
              >
                整属选中
              </button>
            </div>
            <div class="range-row">
              <input
                v-model="hostRange"
                class="wb-input range-input"
                data-testid="host-range-input"
                placeholder="编号区间：HJBV0001-HJBV0012 回车选中"
                @keydown.enter="onEnterApplyRange('host', $event)"
              />
              <button type="button" class="mini-btn" @click="applyCodeRange('host')">应用</button>
            </div>
            <input v-model="hostKeyword" class="wb-input" placeholder="按编号 / 名称 / 物种检索" />
            <div
              ref="hostListRef"
              class="list-shell"
              @pointerdown="onListPointerDown('host', $event)"
              @pointermove="onListPointerMove($event)"
              @pointerup="onListPointerUp($event)"
              @pointercancel="dragState = null"
            >
              <ul class="record-list" data-testid="host-candidate-list">
                <li
                  v-for="record in hostCandidates"
                  :key="record.id"
                  :data-record-id="record.id"
                  class="record-item"
                  :class="{ selected: selectedHostIds.includes(record.id) }"
                  @click="onItemClick('host', record.id)"
                >
                  <input
                    type="checkbox"
                    :checked="selectedHostIds.includes(record.id)"
                    @click.stop
                    @change="selectedHostIds = toggleSelection(selectedHostIds, record.id)"
                  />
                  <span class="record-code">{{ recordLabel(record) }}</span>
                  <span class="record-genus">{{ genusOf(record) }}</span>
                  <span class="record-species">{{ record.species }}</span>
                </li>
                <li v-if="hostCandidates.length === 0" class="record-empty">没有匹配的宿主菌株</li>
              </ul>
              <div v-if="dragState?.kind === 'host'" class="list-marquee" :style="marqueeStyle" />
            </div>
          </div>

          <div class="scope-column">
            <div class="scope-toolbar">
              <strong>噬菌体</strong>
              <span class="scope-count">{{ selectedPhageIds.length }}/{{ allPhages.length }}</span>
              <span class="scope-actions">
                <button type="button" class="mini-btn" @click="selectAll('phage')">全选筛选</button>
                <button type="button" class="mini-btn" @click="clearSelection('phage')">清空</button>
              </span>
            </div>
            <div class="genus-row">
              <GenusFilterSelect
                v-model="phageGenusSel"
                v-model:species-value="phageSpeciesSel"
                :genera="phageGenusOptions"
                :total="allPhages.length"
                testid="phage-genus-select"
              />
              <button
                type="button"
                class="mini-btn"
                data-testid="select-phage-genus-btn"
                @click="selectGenus('phage')"
              >
                整属选中
              </button>
            </div>
            <div class="range-row">
              <input
                v-model="phageRange"
                class="wb-input range-input"
                data-testid="phage-range-input"
                placeholder="编号区间：HJV0001-HJV0030 回车选中"
                @keydown.enter="onEnterApplyRange('phage', $event)"
              />
              <button type="button" class="mini-btn" @click="applyCodeRange('phage')">应用</button>
            </div>
            <input v-model="phageKeyword" class="wb-input" placeholder="按编号 / 名称 / 物种检索" />
            <div
              ref="phageListRef"
              class="list-shell"
              @pointerdown="onListPointerDown('phage', $event)"
              @pointermove="onListPointerMove($event)"
              @pointerup="onListPointerUp($event)"
              @pointercancel="dragState = null"
            >
              <ul class="record-list" data-testid="phage-candidate-list">
                <li
                  v-for="record in phageCandidates"
                  :key="record.id"
                  :data-record-id="record.id"
                  class="record-item"
                  :class="{ selected: selectedPhageIds.includes(record.id) }"
                  @click="onItemClick('phage', record.id)"
                >
                  <input
                    type="checkbox"
                    :checked="selectedPhageIds.includes(record.id)"
                    @click.stop
                    @change="selectedPhageIds = toggleSelection(selectedPhageIds, record.id)"
                  />
                  <span class="record-code">{{ recordLabel(record) }}</span>
                  <span class="record-genus">{{ genusOf(record) }}</span>
                  <span class="record-species">{{ record.species }}</span>
                </li>
                <li v-if="phageCandidates.length === 0" class="record-empty">没有匹配的噬菌体</li>
              </ul>
              <div v-if="dragState?.kind === 'phage'" class="list-marquee" :style="marqueeStyle" />
            </div>
          </div>
        </div>
      </section>

      <!-- 右栏：实验信息 / 板型 / 预演 -->
      <div class="meta-column">
        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 1</span>
            <h3>实验信息</h3>
          </header>
          <div class="form-grid compact-3">
            <label class="field">
              <span>实验短码</span>
              <input v-model="experimentCode" class="wb-input" data-testid="experiment-code-input" />
            </label>
            <label class="field">
              <span>实验日期</span>
              <input v-model="assayDate" type="date" class="wb-input" data-testid="experiment-date-input" />
            </label>
            <label class="field">
              <span>操作员</span>
              <input v-model="operator" class="wb-input" data-testid="experiment-operator-input" />
            </label>
          </div>
        </section>

        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 3</span>
            <h3>板型与排布</h3>
            <span class="step-hint">圆皿同样按行列布点</span>
          </header>
          <div class="form-grid compact-2">
            <label class="field">
              <span>平板类型</span>
              <select
                class="wb-select"
                data-testid="dish-shape-select"
                :value="dishShape"
                @change="onShapeChange(($event.target as HTMLSelectElement).value as DishShape)"
              >
                <option value="square">方皿</option>
                <option value="round">圆皿</option>
              </select>
            </label>
            <label class="field">
              <span>每板点样数（预设）</span>
              <select v-model="presetSelectValue" class="wb-select" data-testid="plate-capacity-select">
                <option v-for="preset in presets" :key="preset.capacity" :value="preset.capacity">
                  {{ preset.label }}
                </option>
                <option :value="-1">自定义点数 / 逐行调整</option>
              </select>
            </label>
            <label class="field">
              <span>行数</span>
              <input
                :value="rowCount"
                type="number"
                min="1"
                max="26"
                step="1"
                class="wb-input"
                data-testid="row-count-input"
                @input="onRowCountChange(($event.target as HTMLInputElement).valueAsNumber)"
              />
            </label>
            <label class="field">
              <span>填充顺序</span>
              <select v-model="fillOrder" class="wb-select" data-testid="fill-order-select">
                <option value="row">行优先</option>
                <option value="col">列优先</option>
                <option value="serpentine">蛇形（往返）</option>
              </select>
            </label>
            <label class="field">
              <span>复孔数</span>
              <select v-model.number="replicateCount" class="wb-select" data-testid="replicate-select">
                <option :value="1">1（默认）</option>
                <option :value="2">2（复孔）</option>
                <option :value="3">3（三复孔）</option>
              </select>
            </label>
          </div>

          <div class="row-points-box">
            <span class="row-points-label">每行点数</span>
            <div class="row-points-grid" data-testid="row-points-grid">
              <label v-for="(count, index) in rowCounts" :key="index" class="row-point-item">
                <span>行{{ index + 1 }}</span>
                <input
                  :value="count"
                  type="number"
                  min="1"
                  max="26"
                  step="1"
                  class="wb-input row-point-input"
                  :data-testid="`row-points-input-${index}`"
                  @input="onRowPointsChange(index, ($event.target as HTMLInputElement).valueAsNumber)"
                />
              </label>
            </div>
          </div>

          <div class="order-box">
            <button
              type="button"
              class="mini-btn"
              data-testid="open-order-dialog"
              @click="toggleOrderEditor"
            >
              在板图上拖拽调整点位顺序
            </button>
            <button
              v-if="pointOrder"
              type="button"
              class="mini-btn"
              data-testid="reset-order-btn"
              @click="resetOrder"
            >
              恢复默认顺序
            </button>
            <span v-if="pointOrder" class="hint-text">已自定义 {{ pointOrder.length }} 个点位顺序</span>
          </div>

          <div class="layout-preview-row">
            <div class="layout-preview" :class="`shape-${dishShape}`">
              <span
                v-for="point in layout.points"
                :key="point.label"
                class="preview-dot"
                :style="{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }"
                :title="point.label"
              />
              <span class="preview-notch">方位锚</span>
            </div>
            <div class="preview-meta">
              <p class="preview-strong">
                每板 {{ layout.capacity }} 点 · {{ gridSummary }}
              </p>
              <p v-if="layoutWarnings.length" class="warning-text">{{ layoutWarnings.join('；') }}</p>
              <p class="hint-text">视图旋转/镜像只影响显示，不改变落库坐标。</p>
            </div>
          </div>
        </section>

        <section class="wb-card step-card">
          <header class="step-header">
            <span class="step-badge">Step 4</span>
            <h3>规模预演</h3>
          </header>
          <div class="summary-strip" data-testid="experiment-summary">
            <div class="summary-item">
              <span class="summary-label">平板总数</span>
              <strong>{{ preview.totalPlates }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">点位总数</span>
              <strong>{{ preview.totalWells }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">每宿主分段</span>
              <strong>{{ preview.blocks }}</strong>
            </div>
            <div class="summary-item">
              <span class="summary-label">末板点样数</span>
              <strong>{{ preview.lastFill }}</strong>
            </div>
          </div>
          <p class="hint-text">
            {{ selectedHostIds.length }} 宿主 × {{ selectedPhageIds.length }} 噬菌体 ÷ 每板
            {{ layout.capacity }} 点<span v-if="replicateCount > 1"> × {{ replicateCount }} 复孔</span>
          </p>
          <div class="generate-row">
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="generate-plates-btn"
              :disabled="!canGenerate"
              @click="handleGenerate"
            >
              {{ generating ? '生成中...' : '生成实验板' }}
            </button>
            <button
              v-if="generatedSummary"
              type="button"
              class="wb-btn-outline"
              data-testid="goto-reading-btn"
              @click="emit('go-reading')"
            >
              去录入读数
            </button>
            <span v-if="!panelId" class="warning-text">请先创建或选择配型实验面板</span>
          </div>
          <p v-if="generatedSummary" class="generated-summary" data-testid="generate-result">
            {{ generatedSummary }}
          </p>
        </section>
      </div>
    </div>

    <MatchingPlateOrderDialog
      :open="orderDialogOpen"
      :layout="layout"
      :default-order="defaultOrder"
      :current-order="pointOrder"
      :phage-sequence="selectedPhageCodes"
      :allow-layout-editing="true"
      title="板布局与点位顺序"
      @close="orderDialogOpen = false"
      @apply="applyPointOrder"
    />
  </div>
</template>

<style scoped>
.experiment-design {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.create-card {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  min-height: 0;
  flex-wrap: wrap;
}

.create-name-input {
  flex: 1;
  min-width: 240px;
}

.design-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(360px, 0.9fr);
  gap: 10px;
  align-items: start;
}

.meta-column {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.step-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
}

.scope-card {
  min-height: 100%;
}

.step-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.step-header h3 {
  margin: 0;
  font-size: 0.86rem;
  color: #0f172a;
}

.step-badge {
  font-size: 0.66rem;
  font-weight: 700;
  color: #1d4ed8;
  background: #dbeafe;
  border-radius: 999px;
  padding: 1px 7px;
}

.step-hint {
  font-size: 0.72rem;
  color: #64748b;
}

.form-grid {
  display: grid;
  gap: 8px;
}

.compact-3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.compact-2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 0.72rem;
  font-weight: 600;
  color: #475569;
  min-width: 0;
}

.scope-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.scope-column {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.scope-toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.76rem;
  color: #334155;
}

.scope-count {
  font-size: 0.7rem;
  color: #1d4ed8;
  background: #eff6ff;
  border-radius: 999px;
  padding: 0 6px;
}

.scope-actions {
  margin-left: auto;
  display: inline-flex;
  gap: 4px;
}

.mini-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 5px;
  padding: 2px 7px;
  font-size: 0.7rem;
  color: #475569;
  cursor: pointer;
}

.mini-btn:hover {
  border-color: #93c5fd;
  color: #1d4ed8;
}

.range-row {
  display: flex;
  gap: 4px;
}

.genus-row {
  display: flex;
  gap: 4px;
}

.genus-select {
  flex: 1;
  min-width: 0;
  font-size: 0.72rem;
  padding: 2px 4px;
}

.row-points-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.row-points-label {
  font-size: 0.72rem;
  font-weight: 600;
  color: #475569;
}

.row-points-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(76px, 1fr));
  gap: 4px;
  max-height: 116px;
  overflow-y: auto;
}

.row-point-item {
  display: flex;
  align-items: center;
  gap: 3px;
  font-size: 0.66rem;
  color: #64748b;
}

.row-point-input {
  width: 100%;
  min-width: 0;
  padding: 2px 4px;
  font-size: 0.72rem;
}

.order-box {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.range-input {
  flex: 1;
  min-width: 0;
}

.list-shell {
  position: relative;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
  overflow: hidden;
  touch-action: none;
}

.record-list {
  list-style: none;
  margin: 0;
  padding: 4px;
  max-height: clamp(280px, calc(100vh - 480px), 760px);
  overflow-y: auto;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 0 6px;
  user-select: none;
}

.record-item {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 0.72rem;
  color: #1e293b;
  padding: 1px 3px;
  border-radius: 4px;
  cursor: pointer;
  height: 20px;
}

.record-item:hover {
  background: #eef2ff;
}

.record-item.selected {
  background: #dbeafe;
}

.record-item input[type='checkbox'] {
  width: 12px;
  height: 12px;
  margin: 0;
}

.record-code {
  font-weight: 600;
  white-space: nowrap;
  font-size: 0.7rem;
}

.record-species {
  color: #64748b;
  font-style: italic;
  font-size: 0.66rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.record-genus {
  font-size: 0.58rem;
  color: #64748b;
  border: 1px solid #e2e8f0;
  border-radius: 3px;
  padding: 0 3px;
  line-height: 1.3;
  flex-shrink: 0;
}

.record-empty {
  font-size: 0.74rem;
  color: #94a3b8;
  padding: 6px;
  grid-column: 1 / -1;
}

.list-marquee {
  position: absolute;
  border: 1px dashed #1d4ed8;
  background: rgba(37, 99, 235, 0.12);
  pointer-events: none;
}

.layout-preview-row {
  display: flex;
  gap: 12px;
  align-items: center;
}

.layout-preview {
  position: relative;
  width: 116px;
  height: 116px;
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  flex-shrink: 0;
}

.layout-preview.shape-round {
  border-radius: 50%;
}

.preview-dot {
  position: absolute;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #2563eb;
  transform: translate(-50%, -50%);
}

.preview-notch {
  position: absolute;
  font-size: 0.56rem;
  color: #94a3b8;
  bottom: 1px;
  right: 3px;
}

.preview-meta {
  flex: 1;
  min-width: 0;
  font-size: 0.74rem;
  color: #334155;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.preview-meta p {
  margin: 0;
}

.preview-strong {
  font-weight: 700;
  color: #1d4ed8;
}

.warning-text {
  color: #b45309;
  font-size: 0.72rem;
}

.hint-text {
  color: #64748b;
  font-size: 0.72rem;
  margin: 0;
}

.summary-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}

.summary-item {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 6px 8px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
}

.summary-label {
  font-size: 0.68rem;
  color: #64748b;
}

.summary-item strong {
  font-size: 1rem;
  color: #1d4ed8;
}

.generate-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.generated-summary {
  margin: 0;
  font-size: 0.76rem;
  color: #15803d;
}

@media (min-width: 1600px) {
  .design-grid {
    grid-template-columns: minmax(0, 1.55fr) minmax(420px, 0.85fr);
  }

  .record-list {
    grid-template-columns: repeat(auto-fill, minmax(138px, 1fr));
  }

  .layout-preview {
    width: 132px;
    height: 132px;
  }
}

@media (max-width: 1180px) {
  .design-grid {
    grid-template-columns: 1fr;
  }

  .record-list {
    max-height: 240px;
  }
}

@media (max-width: 720px) {
  .scope-grid {
    grid-template-columns: 1fr;
  }

  .compact-3,
  .compact-2 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .summary-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
