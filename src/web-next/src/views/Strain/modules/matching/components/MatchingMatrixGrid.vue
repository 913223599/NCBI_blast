<script setup lang="ts">
/**
 * MatchingMatrixGrid - 二维菌株-噬菌体配型谱热图矩阵组件
 * 支持 6 项指标切换、复孔聚合策略、宿主物种过滤、UPGMA 行/列聚类、行列转置及基因组就绪提示。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type {
  MatchingAggregation,
  MatchingMatrixCellMeta,
  MatchingMatrixResponse,
  MatchingMetric,
} from '../../../../../bridge/domains/biobankMatching'
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'
import { BioEmptyState } from '../../../../../components/ui'
import SpeciesGenusFilter from '../../../../../components/strain/SpeciesGenusFilter.vue'
import {
  buildSpeciesGroups,
  decodeSpeciesFilter,
  encodeSpeciesFilter,
} from '../../../../../utils/hostSpeciesGroups'
import {
  layoutAlignedTree,
  parseNewick,
  pruneNewickToLeaves,
  type NewickNode,
  type TreeLayoutResult,
} from '../../../../../utils/newickTree'
import MatrixAxisFilterBar from './MatrixAxisFilterBar.vue'
import {
  buildMatrixRangePickerRecords,
  mergeAxisSelection,
  resolveVisibleMatrixIndices,
  type MatrixAxisItem,
} from '../utils/matrixFilter'

type MatrixDensity = 'ultra' | 'compact' | 'comfortable'
const MATRIX_DENSITY_STORAGE_KEY = 'biobank_matching_matrix_density'

const DENSITY_OPTIONS: ReadonlyArray<{ value: MatrixDensity; label: string }> = [
  { value: 'ultra', label: '极简' },
  { value: 'compact', label: '紧凑' },
  { value: 'comfortable', label: '舒适' },
]

function loadSavedDensity(): MatrixDensity {
  try {
    const saved = window.localStorage.getItem(MATRIX_DENSITY_STORAGE_KEY)
    if (saved === 'ultra' || saved === 'compact' || saved === 'comfortable') {
      return saved
    }
  } catch {
    // 忽略无存储环境
  }
  return 'compact'
}

const density = ref<MatrixDensity>(loadSavedDensity())

function setDensity(mode: MatrixDensity): void {
  density.value = mode
  try {
    window.localStorage.setItem(MATRIX_DENSITY_STORAGE_KEY, mode)
  } catch {
    // 忽略持久化受限环境
  }
}

interface Props {
  matrixData: MatchingMatrixResponse | null
  metric: MatchingMetric
  aggregation: MatchingAggregation
  clusterRows: boolean
  clusterCols: boolean
  transposed: boolean
  hostSpeciesFilter: string
  availableSpecies: string[]
  selectedPhageIds: string[]
  selectedHostIds?: string[]
  readinessById: Record<string, NormalizedGenomicSample>
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  selectedHostIds: () => [],
  loading: false,
})

const emit = defineEmits<{
  (e: 'update:metric', value: MatchingMetric): void
  (e: 'update:aggregation', value: MatchingAggregation): void
  (e: 'set-cluster-mode', payload: { rows: boolean; cols: boolean }): void
  (e: 'update:transposed', value: boolean): void
  (e: 'update:hostSpeciesFilter', value: string): void
  (e: 'toggle-phage', phageId: string): void
  (e: 'toggle-all-phages', checked: boolean): void
  (e: 'set-selected-phages', phageIds: string[]): void
  (e: 'toggle-host', hostId: string): void
  (e: 'toggle-all-hosts', checked: boolean): void
  (e: 'set-selected-hosts', hostIds: string[]): void
  (e: 'edit-cell', rowIdx: number, colIdx: number): void
}>()

const METRIC_OPTIONS: Array<{ value: MatchingMetric; label: string }> = [
  { value: 'lysis_score', label: '裂解评分 (0-5)' },
  { value: 'eop', label: '相对成斑率 (EOP)' },
  { value: 'growth_inhibition_pct', label: '液体生长抑制率 (%)' },
  { value: 'auc_ratio', label: 'OD600 AUC 比值' },
  { value: 'plaque_diameter_mm', label: '噬斑直径 (mm)' },
  { value: 'halo_diameter_mm', label: '晕环直径 (mm)' },
]

const AGGREGATION_OPTIONS: Array<{ value: MatchingAggregation; label: string }> = [
  { value: 'mean', label: '均值 (Mean)' },
  { value: 'max', label: '最大值 (Max)' },
  { value: 'median', label: '中位数 (Median)' },
  { value: 'latest', label: '最新测定 (Latest)' },
]

const rowCount = computed(() => props.matrixData?.row_ids.length ?? 0)
const colCount = computed(() => props.matrixData?.col_ids.length ?? 0)

const phageSearchQuery = ref('')
const hostSearchQuery = ref('')
const showSelectedOnly = ref(false)
const batchPickerOpen = ref(false)

const selectedPhageIdSet = computed(() => new Set(props.selectedPhageIds))
const selectedHostIdSet = computed(() => new Set(props.selectedHostIds))

const phageAxisItems = computed<MatrixAxisItem[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  return matrix.row_ids.map((id, index) => ({
    index,
    id,
    label: matrix.row_labels[index] ?? id,
    species: props.readinessById[id]?.species ?? '',
  }))
})

const hostAxisItems = computed<MatrixAxisItem[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  return matrix.col_ids.map((id, index) => ({
    index,
    id,
    label: matrix.col_labels[index] ?? id,
    species: matrix.col_groups[index] ?? props.readinessById[id]?.species ?? '',
  }))
})

const resolvedMatrix = computed(() =>
  resolveVisibleMatrixIndices({
    phageItems: phageAxisItems.value,
    hostItems: hostAxisItems.value,
    phageQuery: phageSearchQuery.value,
    hostQuery: hostSearchQuery.value,
    selectedPhageIds: selectedPhageIdSet.value,
    selectedHostIds: selectedHostIdSet.value,
    showSelectedOnly: showSelectedOnly.value,
  })
)

const phagePickerRecords = computed(() =>
  buildMatrixRangePickerRecords(phageAxisItems.value, props.readinessById)
)
const hostPickerRecords = computed(() =>
  buildMatrixRangePickerRecords(hostAxisItems.value, props.readinessById)
)

const filteredDisplayRowIndices = computed<number[]>(() =>
  props.transposed ? resolvedMatrix.value.visibleHostIndices : resolvedMatrix.value.visiblePhageIndices
)
const filteredDisplayColIndices = computed<number[]>(() =>
  props.transposed ? resolvedMatrix.value.visiblePhageIndices : resolvedMatrix.value.visibleHostIndices
)

const searchedDisplayRowIds = computed<string[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  if (props.transposed) {
    return resolvedMatrix.value.searchedHostIndices.map((idx) => matrix.col_ids[idx] ?? '').filter(Boolean)
  }
  return resolvedMatrix.value.searchedPhageIndices.map((idx) => matrix.row_ids[idx] ?? '').filter(Boolean)
})

const searchedDisplayColIds = computed<string[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  if (props.transposed) {
    return resolvedMatrix.value.searchedPhageIndices.map((idx) => matrix.row_ids[idx] ?? '').filter(Boolean)
  }
  return resolvedMatrix.value.searchedHostIndices.map((idx) => matrix.col_ids[idx] ?? '').filter(Boolean)
})

const filteredDisplayRowIds = computed<string[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  if (props.transposed) {
    return filteredDisplayRowIndices.value.map((idx) => matrix.col_ids[idx] ?? '').filter(Boolean)
  }
  return filteredDisplayRowIndices.value.map((idx) => matrix.row_ids[idx] ?? '').filter(Boolean)
})

const displayRowQuery = computed({
  get: () => (props.transposed ? hostSearchQuery.value : phageSearchQuery.value),
  set: (val: string) => {
    if (props.transposed) hostSearchQuery.value = val
    else phageSearchQuery.value = val
  },
})

const displayColQuery = computed({
  get: () => (props.transposed ? phageSearchQuery.value : hostSearchQuery.value),
  set: (val: string) => {
    if (props.transposed) phageSearchQuery.value = val
    else hostSearchQuery.value = val
  },
})

const displayRowSelectedSet = computed(() =>
  props.transposed ? selectedHostIdSet.value : selectedPhageIdSet.value
)
const displayColSelectedSet = computed(() =>
  props.transposed ? selectedPhageIdSet.value : selectedHostIdSet.value
)

const displayRowSelectedCount = computed(() =>
  props.transposed
    ? resolvedMatrix.value.activeSelectedHostCount
    : resolvedMatrix.value.activeSelectedPhageCount
)
const displayColSelectedCount = computed(() =>
  props.transposed
    ? resolvedMatrix.value.activeSelectedPhageCount
    : resolvedMatrix.value.activeSelectedHostCount
)

const allMatchedDisplayRowsSelected = computed(
  () =>
    searchedDisplayRowIds.value.length > 0 &&
    searchedDisplayRowIds.value.every((id) => displayRowSelectedSet.value.has(id))
)
const allMatchedDisplayColsSelected = computed(
  () =>
    searchedDisplayColIds.value.length > 0 &&
    searchedDisplayColIds.value.every((id) => displayColSelectedSet.value.has(id))
)

const hiddenSelectedBySearchTotal = computed(
  () =>
    resolvedMatrix.value.hiddenSelectedPhageBySearch +
    resolvedMatrix.value.hiddenSelectedHostBySearch
)

const hasVisibleCells = computed(
  () => filteredDisplayRowIndices.value.length > 0 && filteredDisplayColIndices.value.length > 0
)

const DEFAULT_ROW_WINDOW = 30
const DEFAULT_COL_WINDOW = 40
const ROW_WINDOW_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 30, label: '30 行/页' },
  { value: 60, label: '60 行/页' },
  { value: 0, label: '全部行' },
]
const COL_WINDOW_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 40, label: '40 列/页' },
  { value: 80, label: '80 列/页' },
  { value: 0, label: '全部列' },
]

const INLINE_ROW_TREE_WIDTH = 78
const INLINE_COL_TREE_HEIGHT = 62

const scrollAreaRef = ref<HTMLElement | null>(null)
const tableRef = ref<HTMLTableElement | null>(null)
const rowPage = ref(1)
const colPage = ref(1)
const rowWindowSize = ref<number>(DEFAULT_ROW_WINDOW)
const colWindowSize = ref<number>(DEFAULT_COL_WINDOW)
const measuredRowCenters = ref<number[]>([])
const measuredRowSpan = ref<number>(0)
const measuredColCenters = ref<number[]>([])
const measuredColSpan = ref<number>(0)
let axisResizeObserver: ResizeObserver | null = null

type ClusterTreeMode = 'none' | 'both' | 'rows' | 'cols'

const CLUSTER_MODE_LABELS: Record<ClusterTreeMode, string> = {
  none: '聚类树：关闭',
  both: '聚类树：双进化树',
  rows: '聚类树：仅行树',
  cols: '聚类树：仅列树',
}

const currentClusterMode = computed<ClusterTreeMode>(() => {
  if (props.clusterRows && props.clusterCols) return 'both'
  if (props.clusterRows) return 'rows'
  if (props.clusterCols) return 'cols'
  return 'none'
})

const availableClusterModes = computed<ClusterTreeMode[]>(() => {
  const canRows = rowCount.value >= 2
  const canCols = colCount.value >= 2
  const modes: ClusterTreeMode[] = ['none']
  if (canRows && canCols) modes.push('both')
  if (canRows) modes.push('rows')
  if (canCols) modes.push('cols')
  return modes
})

const nextClusterMode = computed<ClusterTreeMode>(() => {
  const modes = availableClusterModes.value
  const idx = modes.indexOf(currentClusterMode.value)
  return modes[(idx + 1) % modes.length] ?? 'none'
})

const activeRowNewick = computed(() => (props.clusterRows ? (props.matrixData?.row_newick ?? null) : null))
const activeColNewick = computed(() => (props.clusterCols ? (props.matrixData?.col_newick ?? null) : null))
const hasComputedTree = computed(() => Boolean(activeRowNewick.value || activeColNewick.value))

/** 当前显示视角下的左侧行树与顶部列树 Newick（转置时自动互换） */
const displayRowNewick = computed(() => (props.transposed ? activeColNewick.value : activeRowNewick.value))
const displayColNewick = computed(() => (props.transposed ? activeRowNewick.value : activeColNewick.value))

const parsedRowTree = computed<NewickNode | null>(() => parseNewick(displayRowNewick.value))
const parsedColTree = computed<NewickNode | null>(() => parseNewick(displayColNewick.value))

const displayRowTotal = computed(() => filteredDisplayRowIndices.value.length)
const displayColTotal = computed(() => filteredDisplayColIndices.value.length)

const needsRowPaging = computed(() => displayRowTotal.value > DEFAULT_ROW_WINDOW)
const needsColPaging = computed(() => displayColTotal.value > DEFAULT_COL_WINDOW)
const needsViewportControls = computed(
  () => hasVisibleCells.value && (needsRowPaging.value || needsColPaging.value)
)

const rowTotalPages = computed(() => {
  if (rowWindowSize.value <= 0 || displayRowTotal.value === 0) return 1
  return Math.max(1, Math.ceil(displayRowTotal.value / rowWindowSize.value))
})

const colTotalPages = computed(() => {
  if (colWindowSize.value <= 0 || displayColTotal.value === 0) return 1
  return Math.max(1, Math.ceil(displayColTotal.value / colWindowSize.value))
})

const visibleDisplayRowIndices = computed<number[]>(() => {
  const indices = filteredDisplayRowIndices.value
  const total = indices.length
  if (total === 0) return []
  if (rowWindowSize.value <= 0) {
    return indices
  }
  const safePage = Math.min(Math.max(1, rowPage.value), rowTotalPages.value)
  const start = (safePage - 1) * rowWindowSize.value
  const end = Math.min(total, start + rowWindowSize.value)
  return indices.slice(start, end)
})

const visibleDisplayColIndices = computed<number[]>(() => {
  const indices = filteredDisplayColIndices.value
  const total = indices.length
  if (total === 0) return []
  if (colWindowSize.value <= 0) {
    return indices
  }
  const safePage = Math.min(Math.max(1, colPage.value), colTotalPages.value)
  const start = (safePage - 1) * colWindowSize.value
  const end = Math.min(total, start + colWindowSize.value)
  return indices.slice(start, end)
})

const rowRangeLabel = computed(() => {
  const total = displayRowTotal.value
  if (total === 0) return '0 / 0'
  const count = visibleDisplayRowIndices.value.length
  const safePage = Math.min(Math.max(1, rowPage.value), rowTotalPages.value)
  const start = rowWindowSize.value <= 0 ? 1 : (safePage - 1) * rowWindowSize.value + 1
  const end = Math.min(total, start + count - 1)
  return `${start}-${end} / ${total}`
})

const colRangeLabel = computed(() => {
  const total = displayColTotal.value
  if (total === 0) return '0 / 0'
  const count = visibleDisplayColIndices.value.length
  const safePage = Math.min(Math.max(1, colPage.value), colTotalPages.value)
  const start = colWindowSize.value <= 0 ? 1 : (safePage - 1) * colWindowSize.value + 1
  const end = Math.min(total, start + count - 1)
  return `${start}-${end} / ${total}`
})

const isShowingAllCells = computed(
  () =>
    (!needsRowPaging.value || rowWindowSize.value === 0) &&
    (!needsColPaging.value || colWindowSize.value === 0)
)

const visibleDisplayRowLabels = computed<string[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  return visibleDisplayRowIndices.value.map((idx) =>
    props.transposed ? (matrix.col_labels[idx] ?? '') : (matrix.row_labels[idx] ?? '')
  )
})

const visibleDisplayColLabels = computed<string[]>(() => {
  const matrix = props.matrixData
  if (!matrix) return []
  return visibleDisplayColIndices.value.map((idx) =>
    props.transposed ? (matrix.row_labels[idx] ?? '') : (matrix.col_labels[idx] ?? '')
  )
})

const inlineRowTreeRoot = computed<NewickNode | null>(() => {
  const root = parsedRowTree.value
  const labels = visibleDisplayRowLabels.value
  if (!root || labels.length < 2) return null
  return pruneNewickToLeaves(root, new Set(labels))
})

const inlineColTreeRoot = computed<NewickNode | null>(() => {
  const root = parsedColTree.value
  const labels = visibleDisplayColLabels.value
  if (!root || labels.length < 2) return null
  return pruneNewickToLeaves(root, new Set(labels))
})

const hasInlineRowTree = computed(() => Boolean(inlineRowTreeRoot.value))
const hasInlineColTree = computed(() => Boolean(inlineColTreeRoot.value))

function fallbackCellStep(): { rowH: number; colW: number } {
  if (density.value === 'ultra') return { rowH: 25, colW: 27 }
  if (density.value === 'comfortable') return { rowH: 35, colW: 67 }
  return { rowH: 29, colW: 35 }
}

const inlineRowTreeLayout = computed<TreeLayoutResult | null>(() => {
  const root = inlineRowTreeRoot.value
  const labels = visibleDisplayRowLabels.value
  if (!root || labels.length < 2) return null
  const { rowH } = fallbackCellStep()
  const useMeasured = measuredRowCenters.value.length === labels.length && measuredRowSpan.value > 0
  const centersMap = new Map<string, number>()
  labels.forEach((lbl, idx) => {
    const center = useMeasured ? measuredRowCenters.value[idx]! : rowH * (idx + 0.5)
    centersMap.set(lbl, center)
  })
  const spanSize = useMeasured ? measuredRowSpan.value : rowH * labels.length
  return layoutAlignedTree(root, {
    orientation: 'left',
    leafCentersByName: centersMap,
    spanSize,
    depthSize: INLINE_ROW_TREE_WIDTH,
    depthStartPad: 8,
    depthEndPad: 2,
    minLeafStem: 7,
  })
})

const inlineColTreeLayout = computed<TreeLayoutResult | null>(() => {
  const root = inlineColTreeRoot.value
  const labels = visibleDisplayColLabels.value
  if (!root || labels.length < 2) return null
  const { colW } = fallbackCellStep()
  const useMeasured = measuredColCenters.value.length === labels.length && measuredColSpan.value > 0
  const centersMap = new Map<string, number>()
  labels.forEach((lbl, idx) => {
    const center = useMeasured ? measuredColCenters.value[idx]! : colW * (idx + 0.5)
    centersMap.set(lbl, center)
  })
  const spanSize = useMeasured ? measuredColSpan.value : colW * labels.length
  return layoutAlignedTree(root, {
    orientation: 'top',
    leafCentersByName: centersMap,
    spanSize,
    depthSize: INLINE_COL_TREE_HEIGHT,
    depthStartPad: 6,
    depthEndPad: 2,
    minLeafStem: 7,
  })
})

function measureTableAxes(): void {
  const table = tableRef.value
  if (!table) return
  const tbody = table.querySelector('tbody')
  if (tbody) {
    const tbodyRect = tbody.getBoundingClientRect()
    const rows = Array.from(tbody.querySelectorAll(':scope > tr'))
    if (tbodyRect.height > 0 && rows.length > 0) {
      measuredRowSpan.value = tbodyRect.height
      measuredRowCenters.value = rows.map((tr) => {
        const rect = tr.getBoundingClientRect()
        return rect.top - tbodyRect.top + rect.height / 2
      })
    } else {
      measuredRowSpan.value = 0
      measuredRowCenters.value = []
    }
  }
  const colHeaders = Array.from(table.querySelectorAll('thead tr.header-labels-row th.host-col-header'))
  if (colHeaders.length > 0) {
    const firstRect = colHeaders[0]!.getBoundingClientRect()
    const lastRect = colHeaders[colHeaders.length - 1]!.getBoundingClientRect()
    const totalW = lastRect.right - firstRect.left
    if (totalW > 0) {
      measuredColSpan.value = totalW
      measuredColCenters.value = colHeaders.map((th) => {
        const rect = th.getBoundingClientRect()
        return rect.left - firstRect.left + rect.width / 2
      })
    } else {
      measuredColSpan.value = 0
      measuredColCenters.value = []
    }
  }
}

watch(
  () => props.matrixData?.panel_id,
  (nextId, prevId) => {
    if (prevId !== undefined && nextId !== prevId) {
      phageSearchQuery.value = ''
      hostSearchQuery.value = ''
      showSelectedOnly.value = false
      batchPickerOpen.value = false
    }
  }
)

watch(
  () => [
    rowCount.value,
    colCount.value,
    props.transposed,
    phageSearchQuery.value,
    hostSearchQuery.value,
    showSelectedOnly.value,
  ],
  () => {
    rowPage.value = 1
    colPage.value = 1
  }
)

watch(rowTotalPages, (maxPage) => {
  if (rowPage.value > maxPage) rowPage.value = maxPage
})

watch(colTotalPages, (maxPage) => {
  if (colPage.value > maxPage) colPage.value = maxPage
})

watch(
  [
    () => props.matrixData,
    () => props.transposed,
    () => props.clusterRows,
    () => props.clusterCols,
    visibleDisplayRowIndices,
    visibleDisplayColIndices,
    density,
  ],
  () => {
    void nextTick(() => {
      measureTableAxes()
    })
  },
  { immediate: true }
)

watch(tableRef, (tableEl) => {
  axisResizeObserver?.disconnect()
  axisResizeObserver = null
  if (typeof ResizeObserver !== 'undefined' && tableEl) {
    axisResizeObserver = new ResizeObserver(() => {
      measureTableAxes()
    })
    axisResizeObserver.observe(tableEl)
  }
})

onMounted(() => {
  void nextTick(() => {
    measureTableAxes()
  })
})

onBeforeUnmount(() => {
  axisResizeObserver?.disconnect()
  axisResizeObserver = null
})

function handleCycleClusterMode(): void {
  const target = nextClusterMode.value
  emit('set-cluster-mode', {
    rows: target === 'both' || target === 'rows',
    cols: target === 'both' || target === 'cols',
  })
}

function downloadNewick(content: string | null, filename: string): void {
  if (!content) return
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => {
    URL.revokeObjectURL(url)
  }, 1000)
}

watch(rowWindowSize, () => {
  rowPage.value = 1
})

watch(colWindowSize, () => {
  colPage.value = 1
})

function prevRowPage(): void {
  if (rowPage.value > 1) {
    rowPage.value -= 1
    if (scrollAreaRef.value) scrollAreaRef.value.scrollTop = 0
  }
}

function nextRowPage(): void {
  if (rowPage.value < rowTotalPages.value) {
    rowPage.value += 1
    if (scrollAreaRef.value) scrollAreaRef.value.scrollTop = 0
  }
}

function prevColPage(): void {
  if (colPage.value > 1) {
    colPage.value -= 1
    if (scrollAreaRef.value) scrollAreaRef.value.scrollLeft = 0
  }
}

function nextColPage(): void {
  if (colPage.value < colTotalPages.value) {
    colPage.value += 1
    if (scrollAreaRef.value) scrollAreaRef.value.scrollLeft = 0
  }
}

function toggleShowAllWindow(): void {
  if (isShowingAllCells.value) {
    rowWindowSize.value = DEFAULT_ROW_WINDOW
    colWindowSize.value = DEFAULT_COL_WINDOW
  } else {
    rowWindowSize.value = 0
    colWindowSize.value = 0
  }
  rowPage.value = 1
  colPage.value = 1
}

const selectedSpecies = computed(() => decodeSpeciesFilter(props.hostSpeciesFilter))
const speciesGroups = computed(() =>
  buildSpeciesGroups(
    props.matrixData?.available_species ?? props.availableSpecies,
    props.matrixData?.species_genera,
    props.matrixData?.species_host_counts
  )
)
const speciesTotal = computed(() => speciesGroups.value.reduce((sum, group) => sum + group.count, 0))

const allVisibleRowsSelected = computed(() => {
  const ids = filteredDisplayRowIds.value
  return ids.length > 0 && ids.every((id) => displayRowSelectedSet.value.has(id))
})

const someVisibleRowsSelected = computed(() => {
  const ids = filteredDisplayRowIds.value
  if (ids.length === 0 || allVisibleRowsSelected.value) return false
  return ids.some((id) => displayRowSelectedSet.value.has(id))
})

function toggleMatchedDisplayRows(): void {
  const targetIds = searchedDisplayRowIds.value
  if (targetIds.length === 0) return
  if (props.transposed) {
    emit('set-selected-hosts', mergeAxisSelection(props.selectedHostIds, targetIds, 'toggle_all'))
  } else {
    emit('set-selected-phages', mergeAxisSelection(props.selectedPhageIds, targetIds, 'toggle_all'))
  }
}

function toggleMatchedDisplayCols(): void {
  const targetIds = searchedDisplayColIds.value
  if (targetIds.length === 0) return
  if (props.transposed) {
    emit('set-selected-phages', mergeAxisSelection(props.selectedPhageIds, targetIds, 'toggle_all'))
  } else {
    emit('set-selected-hosts', mergeAxisSelection(props.selectedHostIds, targetIds, 'toggle_all'))
  }
}

function clearDisplayRowSelection(): void {
  if (props.transposed) emit('set-selected-hosts', [])
  else emit('set-selected-phages', [])
}

function clearDisplayColSelection(): void {
  if (props.transposed) emit('set-selected-phages', [])
  else emit('set-selected-hosts', [])
}

function clearSearchQueries(): void {
  phageSearchQuery.value = ''
  hostSearchQuery.value = ''
}

function resetAxisFilters(): void {
  phageSearchQuery.value = ''
  hostSearchQuery.value = ''
  showSelectedOnly.value = false
}

function handleApplyBatchSelection(payload: {
  phageIds: string[]
  hostIds: string[]
  showSelectedOnly?: boolean
}): void {
  emit('set-selected-phages', payload.phageIds)
  emit('set-selected-hosts', payload.hostIds)
  if (payload.showSelectedOnly) {
    phageSearchQuery.value = ''
    hostSearchQuery.value = ''
    showSelectedOnly.value = true
  }
}

function getReadinessInfo(sampleId: string): NormalizedGenomicSample | undefined {
  return props.readinessById[sampleId]
}

function getReadinessLevel(sampleId: string): 'full' | 'sequence_only' | 'unsequenced' {
  return getReadinessInfo(sampleId)?.readinessLevel ?? 'unsequenced'
}

function getReadinessTooltip(sampleId: string): string {
  const info = getReadinessInfo(sampleId)
  if (!info) return '未建档 / 未测序'
  const levelText =
    info.readinessLevel === 'full'
      ? 'WGS+注释'
      : info.readinessLevel === 'sequence_only'
        ? '仅序列'
        : '未测序'
  const parts = [`测序状态: ${levelText}`]
  if (info.seqLen !== null && info.seqLen > 0) {
    parts.push(`序列长度: ${info.seqLen} bp`)
  }
  if (info.phageMorphotype) {
    parts.push(`尾部形态: ${info.phageMorphotype}`)
  }
  if (info.defenseCount !== null) {
    parts.push(`防御系统数: ${info.defenseCount}`)
  }
  return parts.join(' | ')
}

function computeNormalizedIntensity(value: number | null): number | null {
  if (value === null || !Number.isFinite(value)) return null
  switch (props.metric) {
    case 'lysis_score':
      return Math.max(0, Math.min(1, value / 5))
    case 'eop': {
      if (value <= 0) return 0
      const logVal = Math.log10(Math.max(1e-6, value))
      return Math.max(0.08, Math.min(1, (logVal + 6) / 6))
    }
    case 'growth_inhibition_pct':
      return Math.max(0, Math.min(1, value / 100))
    case 'auc_ratio':
      return Math.max(0, Math.min(1, 1 - value))
    case 'plaque_diameter_mm':
      return Math.max(0, Math.min(1, value / 6))
    case 'halo_diameter_mm':
      return Math.max(0, Math.min(1, value / 12))
    default:
      return 0
  }
}

function getCellStyle(value: number | null): Record<string, string> {
  const intensity = computeNormalizedIntensity(value)
  if (intensity === null) {
    return {
      backgroundColor: '#f8fafc',
      color: '#94a3b8',
    }
  }
  if (intensity <= 0.01) {
    return {
      backgroundColor: '#f8fafc',
      color: '#94a3b8',
      borderColor: '#e2e8f0',
    }
  }
  // 真实梯度：从浅青蓝过渡到深钴蓝，高值切换浅色字体保证对比度
  const alpha = (0.14 + intensity * 0.78).toFixed(2)
  return {
    backgroundColor: `rgba(37, 99, 235, ${alpha})`,
    color: intensity >= 0.6 ? '#ffffff' : '#0f172a',
  }
}

function formatCellValue(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '-'
  if (props.metric === 'lysis_score') {
    return Number.isInteger(value) ? String(value) : value.toFixed(1)
  }
  if (props.metric === 'eop') {
    if (value === 0) return '0'
    if (value < 0.01) return value.toExponential(1)
    return value.toFixed(2)
  }
  if (props.metric === 'growth_inhibition_pct') {
    return `${value.toFixed(1)}%`
  }
  return value.toFixed(2)
}

function getCellMeta(rIdx: number, cIdx: number): MatchingMatrixCellMeta | null | undefined {
  return props.matrixData?.cell_meta?.[rIdx]?.[cIdx]
}

function hasOdBadge(meta: MatchingMatrixCellMeta | null | undefined): boolean {
  if (!meta) return false
  return Boolean(meta.has_od_curve || meta.auc_ratio !== null || meta.growth_inhibition_pct !== null)
}

function hasHaloBadge(meta: MatchingMatrixCellMeta | null | undefined): boolean {
  if (!meta) return false
  return Boolean(meta.has_halo || (meta.halo_diameter_mm !== null && meta.halo_diameter_mm !== undefined))
}

function hasTurbidBadge(meta: MatchingMatrixCellMeta | null | undefined): boolean {
  if (!meta) return false
  return Boolean(meta.is_turbid)
}

function buildCellTooltip(rIdx: number, cIdx: number): string {
  const matrix = props.matrixData
  if (!matrix) return ''
  const phage = matrix.row_labels[rIdx] ?? ''
  const host = matrix.col_labels[cIdx] ?? ''
  const meta = getCellMeta(rIdx, cIdx)
  if (!meta || meta.count === 0) return `${phage} x ${host}: 尚未测定（点击录入）`
  const parts = [`${phage} x ${host}`]
  if (meta.spot_grade) parts.push(`点滴等级: ${meta.spot_grade}`)
  if (meta.lysis_score !== null) parts.push(`裂解分: ${meta.lysis_score}`)
  if (meta.eop !== null) parts.push(`EOP: ${meta.eop}`)
  if (meta.growth_inhibition_pct !== null) parts.push(`抑制率: ${meta.growth_inhibition_pct}%`)
  if (meta.halo_diameter_mm !== null && meta.halo_diameter_mm !== undefined) {
    parts.push(`晕环: ${meta.halo_diameter_mm} mm`)
  } else if (meta.has_halo) {
    parts.push('有晕环(H)')
  }
  if (meta.is_turbid) {
    parts.push('中心混浊/疑似温和(T)')
  }
  if (meta.has_conflict) {
    parts.push('存在复孔读数分歧')
  }
  if (meta.count > 1) parts.push(`复孔数: ${meta.count}`)
  return parts.join(' | ')
}

function onMetricChange(event: Event): void {
  const target = event.target as HTMLSelectElement
  emit('update:metric', target.value as MatchingMetric)
}

function onAggregationChange(event: Event): void {
  const target = event.target as HTMLSelectElement
  emit('update:aggregation', target.value as MatchingAggregation)
}

function onSpeciesChange(values: string[]): void {
  emit('update:hostSpeciesFilter', encodeSpeciesFilter(values))
}

function onCornerSelectAllChange(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  const isFiltered =
    phageSearchQuery.value.trim().length > 0 ||
    hostSearchQuery.value.trim().length > 0 ||
    showSelectedOnly.value

  if (!isFiltered) {
    if (props.transposed) emit('toggle-all-hosts', checked)
    else emit('toggle-all-phages', checked)
    return
  }

  const targetIds = filteredDisplayRowIds.value
  const mode = checked ? 'add' : 'remove'
  if (props.transposed) {
    emit('set-selected-hosts', mergeAxisSelection(props.selectedHostIds, targetIds, mode))
  } else {
    emit('set-selected-phages', mergeAxisSelection(props.selectedPhageIds, targetIds, mode))
  }
}
</script>

<template>
  <div class="matching-grid-wrapper">
    <!-- 矩阵控件栏 -->
    <div class="wb-surface-muted matrix-controls-bar">
      <label class="control-item">
        <span class="control-label">热图指标</span>
        <select
          class="wb-select"
          data-testid="metric-select"
          :value="metric"
          @change="onMetricChange"
        >
          <option v-for="opt in METRIC_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </label>

      <label class="control-item">
        <span class="control-label">复孔聚合</span>
        <select
          class="wb-select"
          data-testid="aggregation-select"
          :value="aggregation"
          @change="onAggregationChange"
        >
          <option v-for="opt in AGGREGATION_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </label>

      <label class="control-item">
        <span class="control-label">宿主物种</span>
        <SpeciesGenusFilter
          :groups="speciesGroups"
          :model-value="selectedSpecies"
          :total="speciesTotal"
          testid="species-filter-select"
          @update:model-value="onSpeciesChange"
        />
      </label>

      <button
        type="button"
        class="wb-btn-outline dual-tree-trigger-btn"
        :class="{ active: currentClusterMode !== 'none' }"
        data-testid="cluster-tree-cycle-btn"
        :disabled="loading || availableClusterModes.length <= 1"
        :title="`点击切换至：${CLUSTER_MODE_LABELS[nextClusterMode]}（UPGMA）`"
        @click="handleCycleClusterMode"
      >
        {{ CLUSTER_MODE_LABELS[currentClusterMode] }}
      </button>

      <div v-if="hasComputedTree" class="nwk-export-inline">
        <button
          v-if="activeRowNewick"
          type="button"
          class="inline-nwk-link"
          data-testid="export-row-nwk-btn"
          @click="downloadNewick(activeRowNewick, 'phage_row_upgma.nwk')"
        >
          行树.nwk
        </button>
        <button
          v-if="activeColNewick"
          type="button"
          class="inline-nwk-link"
          data-testid="export-col-nwk-btn"
          @click="downloadNewick(activeColNewick, 'host_col_upgma.nwk')"
        >
          列树.nwk
        </button>
      </div>

      <button
        type="button"
        class="wb-btn-outline"
        data-testid="transpose-btn"
        @click="emit('update:transposed', !transposed)"
      >
        {{ transposed ? '恢复标准视角 (噬菌体为行)' : '行列转置查看' }}
      </button>

      <div class="density-switcher" role="group" aria-label="矩阵密度" data-testid="density-switcher">
        <button
          v-for="opt in DENSITY_OPTIONS"
          :key="opt.value"
          type="button"
          class="density-btn"
          :class="{ active: density === opt.value }"
          :aria-pressed="density === opt.value"
          :data-testid="`density-btn-${opt.value}`"
          @click="setDensity(opt.value)"
        >
          {{ opt.label }}
        </button>
      </div>

      <div class="legend-strip">
        <span class="legend-item">
          <span class="readiness-dot full"></span>
          <span>WGS+注释</span>
        </span>
        <span class="legend-item">
          <span class="readiness-dot sequence_only"></span>
          <span>仅序列</span>
        </span>
        <span class="legend-item">
          <span class="readiness-dot unsequenced"></span>
          <span>未测序</span>
        </span>
      </div>
    </div>

    <!-- 行/列搜索、选择与仅展示已勾选条 -->
    <MatrixAxisFilterBar
      v-if="matrixData && rowCount > 0 && colCount > 0"
      v-model:row-query="displayRowQuery"
      v-model:col-query="displayColQuery"
      v-model:show-selected-only="showSelectedOnly"
      v-model:batch-picker-open="batchPickerOpen"
      :row-role-label="transposed ? '宿主菌' : '噬菌体'"
      :col-role-label="transposed ? '噬菌体' : '宿主菌'"
      :row-total="transposed ? colCount : rowCount"
      :col-total="transposed ? rowCount : colCount"
      :row-matched-count="searchedDisplayRowIds.length"
      :col-matched-count="searchedDisplayColIds.length"
      :row-visible-count="displayRowTotal"
      :col-visible-count="displayColTotal"
      :row-selected-count="displayRowSelectedCount"
      :col-selected-count="displayColSelectedCount"
      :all-matched-rows-selected="allMatchedDisplayRowsSelected"
      :all-matched-cols-selected="allMatchedDisplayColsSelected"
      :selected-only-scope="resolvedMatrix.selectedOnlyScope"
      :hidden-selected-by-search="hiddenSelectedBySearchTotal"
      :phage-picker-records="phagePickerRecords"
      :host-picker-records="hostPickerRecords"
      :selected-phage-ids="selectedPhageIds"
      :selected-host-ids="selectedHostIds"
      @toggle-matched-rows="toggleMatchedDisplayRows"
      @toggle-matched-cols="toggleMatchedDisplayCols"
      @clear-row-selection="clearDisplayRowSelection"
      @clear-col-selection="clearDisplayColSelection"
      @clear-search="clearSearchQueries"
      @reset-filters="resetAxisFilters"
      @apply-batch-selection="handleApplyBatchSelection"
    />

    <!-- 大矩阵按需视窗分页栏 -->
    <div
      v-if="matrixData && needsViewportControls"
      class="matrix-viewport-bar"
      data-testid="matrix-viewport-bar"
    >
      <span class="viewport-summary">
        按需视窗 · 行 {{ rowRangeLabel }} · 列 {{ colRangeLabel }}
      </span>
      <div class="viewport-controls">
        <div v-if="needsRowPaging" class="viewport-axis-group">
          <select
            v-model.number="rowWindowSize"
            class="wb-select viewport-select"
            aria-label="每页显示行数"
            data-testid="matrix-row-size-select"
          >
            <option v-for="opt in ROW_WINDOW_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
          <button
            type="button"
            class="wb-btn-outline viewport-btn"
            data-testid="matrix-row-prev"
            :disabled="rowPage <= 1 || rowWindowSize === 0"
            @click="prevRowPage"
          >
            上一行页
          </button>
          <span class="viewport-page-tag">{{ rowPage }}/{{ rowTotalPages }}</span>
          <button
            type="button"
            class="wb-btn-outline viewport-btn"
            data-testid="matrix-row-next"
            :disabled="rowPage >= rowTotalPages || rowWindowSize === 0"
            @click="nextRowPage"
          >
            下一行页
          </button>
        </div>

        <div v-if="needsColPaging" class="viewport-axis-group">
          <select
            v-model.number="colWindowSize"
            class="wb-select viewport-select"
            aria-label="每页显示列数"
            data-testid="matrix-col-size-select"
          >
            <option v-for="opt in COL_WINDOW_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
          <button
            type="button"
            class="wb-btn-outline viewport-btn"
            data-testid="matrix-col-prev"
            :disabled="colPage <= 1 || colWindowSize === 0"
            @click="prevColPage"
          >
            上一列页
          </button>
          <span class="viewport-page-tag">{{ colPage }}/{{ colTotalPages }}</span>
          <button
            type="button"
            class="wb-btn-outline viewport-btn"
            data-testid="matrix-col-next"
            :disabled="colPage >= colTotalPages || colWindowSize === 0"
            @click="nextColPage"
          >
            下一列页
          </button>
        </div>

        <button
          type="button"
          class="wb-btn-outline viewport-btn"
          data-testid="matrix-show-all-btn"
          @click="toggleShowAllWindow"
        >
          {{ isShowingAllCells ? '恢复按需窗口' : '展开全部单元格' }}
        </button>
      </div>
    </div>

    <!-- 筛选后空态引导（复用 BioEmptyState） -->
    <div
      v-if="matrixData && rowCount > 0 && colCount > 0 && !hasVisibleCells"
      class="wb-card matrix-empty-shell"
      data-testid="matrix-filter-empty-state"
    >
      <BioEmptyState
        v-if="resolvedMatrix.emptyReason === 'no_selection'"
        icon="inbox"
        title="尚未勾选任何行或列数据"
        description="请关闭「仅展示已勾选」后在表头/行头勾选目标项，或使用批量筛选器一次挑选。"
      >
        <template #actions>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="matrix-empty-exit-selected-btn"
            @click="showSelectedOnly = false"
          >
            关闭仅展示已勾选
          </button>
          <button
            type="button"
            class="wb-btn-primary"
            data-testid="matrix-empty-open-picker-btn"
            @click="batchPickerOpen = true"
          >
            打开批量筛选
          </button>
        </template>
      </BioEmptyState>

      <BioEmptyState
        v-else-if="resolvedMatrix.emptyReason === 'selection_search_mismatch'"
        icon="search"
        title="当前搜索条件与已勾选数据无交集"
        description="已勾选的数据被当前搜索词过滤掉了，可清除搜索词查看全部已勾选数据。"
      >
        <template #actions>
          <button
            type="button"
            class="wb-btn-primary"
            data-testid="matrix-empty-clear-search-btn"
            @click="clearSearchQueries"
          >
            清除搜索词
          </button>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="matrix-empty-reset-btn"
            @click="resetAxisFilters"
          >
            重置全部筛选
          </button>
        </template>
      </BioEmptyState>

      <BioEmptyState
        v-else
        icon="search"
        title="未匹配到符合条件的行或列"
        description="请调整行/列编号、名称或物种关键词，或一键重置筛选条件。"
      >
        <template #actions>
          <button
            type="button"
            class="wb-btn-outline"
            data-testid="matrix-empty-reset-btn"
            @click="resetAxisFilters"
          >
            重置筛选
          </button>
        </template>
      </BioEmptyState>
    </div>

    <!-- 矩阵表主体（双进化树直接嵌于左侧行与顶部列） -->
    <div
      v-else-if="matrixData && rowCount > 0 && colCount > 0"
      ref="scrollAreaRef"
      tabindex="0"
      role="region"
      aria-label="二维配型矩阵数据表"
      class="matrix-scroll-area"
    >
      <table
        ref="tableRef"
        class="matching-matrix-table"
        :class="[`density-${density}`, { 'has-row-tree': hasInlineRowTree }]"
        data-testid="matching-matrix-table"
        :data-density="density"
        :data-header-orientation="density === 'comfortable' ? 'horizontal' : 'vertical'"
        :data-transposed="String(transposed)"
      >
        <thead v-if="!transposed">
          <tr v-if="hasInlineColTree && inlineColTreeLayout" class="inline-col-tree-row">
            <th :colspan="hasInlineRowTree ? 2 : 1" class="tree-corner-spacer" aria-hidden="true"></th>
            <th :colspan="visibleDisplayColIndices.length" class="inline-col-tree-cell">
              <div class="inline-col-tree-stage">
                <svg
                  class="inline-tree-svg col-tree-svg"
                  data-testid="inline-col-tree-svg"
                  :width="inlineColTreeLayout.width"
                  :height="inlineColTreeLayout.height"
                  :data-leaf-count="inlineColTreeLayout.leaves.length"
                >
                  <line
                    v-for="(seg, idx) in inlineColTreeLayout.segments"
                    :key="`c-seg-${idx}`"
                    :x1="seg.x1"
                    :y1="seg.y1"
                    :x2="seg.x2"
                    :y2="seg.y2"
                    class="inline-tree-line"
                  />
                </svg>
              </div>
            </th>
          </tr>
          <tr class="header-labels-row">
            <th v-if="hasInlineRowTree" class="row-tree-head-cell" aria-hidden="true"></th>
            <th class="corner-cell" scope="col">
              <label class="corner-check">
                <input
                  type="checkbox"
                  class="axis-checkbox"
                  aria-label="全选噬菌体"
                  :checked="allVisibleRowsSelected"
                  :indeterminate.prop="someVisibleRowsSelected"
                  @change="onCornerSelectAllChange"
                />
                <span>噬菌体 \ 宿主菌</span>
              </label>
            </th>
            <th
              v-for="cIdx in visibleDisplayColIndices"
              :key="`${matrixData.col_ids[cIdx]}-${cIdx}`"
              scope="col"
              class="host-col-header"
              :class="{ 'is-selected': selectedHostIdSet.has(matrixData.col_ids[cIdx] || '') }"
              :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
            >
              <div class="col-header-stack">
                <label class="header-main">
                  <input
                    type="checkbox"
                    class="axis-checkbox"
                    :checked="selectedHostIdSet.has(matrixData.col_ids[cIdx] || '')"
                    :aria-label="`选择宿主菌 ${matrixData.col_labels[cIdx]}`"
                    :data-testid="`col-check-${matrixData.col_ids[cIdx]}`"
                    @change="emit('toggle-host', matrixData.col_ids[cIdx] || '')"
                  />
                  <span
                    class="readiness-dot"
                    :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                    :data-testid="`readiness-dot-${matrixData.col_ids[cIdx]}`"
                    :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                  ></span>
                  <span class="header-name">{{ matrixData.col_labels[cIdx] }}</span>
                </label>
                <div v-if="matrixData.col_groups[cIdx]" class="header-sub">
                  {{ matrixData.col_groups[cIdx] }}
                </div>
              </div>
            </th>
          </tr>
        </thead>

        <thead v-else>
          <tr v-if="hasInlineColTree && inlineColTreeLayout" class="inline-col-tree-row">
            <th :colspan="hasInlineRowTree ? 2 : 1" class="tree-corner-spacer" aria-hidden="true"></th>
            <th :colspan="visibleDisplayColIndices.length" class="inline-col-tree-cell">
              <div class="inline-col-tree-stage">
                <svg
                  class="inline-tree-svg col-tree-svg"
                  data-testid="inline-col-tree-svg"
                  :width="inlineColTreeLayout.width"
                  :height="inlineColTreeLayout.height"
                  :data-leaf-count="inlineColTreeLayout.leaves.length"
                >
                  <line
                    v-for="(seg, idx) in inlineColTreeLayout.segments"
                    :key="`tc-seg-${idx}`"
                    :x1="seg.x1"
                    :y1="seg.y1"
                    :x2="seg.x2"
                    :y2="seg.y2"
                    class="inline-tree-line"
                  />
                </svg>
              </div>
            </th>
          </tr>
          <tr class="header-labels-row">
            <th v-if="hasInlineRowTree" class="row-tree-head-cell" aria-hidden="true"></th>
            <th class="corner-cell" scope="col">
              <label class="corner-check">
                <input
                  type="checkbox"
                  class="axis-checkbox"
                  aria-label="全选宿主菌"
                  :checked="allVisibleRowsSelected"
                  :indeterminate.prop="someVisibleRowsSelected"
                  @change="onCornerSelectAllChange"
                />
                <span>宿主菌 \ 噬菌体</span>
              </label>
            </th>
            <th
              v-for="rIdx in visibleDisplayColIndices"
              :key="`${matrixData.row_ids[rIdx]}-${rIdx}`"
              scope="col"
              class="host-col-header"
              :class="{ 'is-selected': selectedPhageIdSet.has(matrixData.row_ids[rIdx] || '') }"
              :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
            >
              <div class="col-header-stack">
                <label class="header-main">
                  <input
                    type="checkbox"
                    class="axis-checkbox"
                    :checked="selectedPhageIdSet.has(matrixData.row_ids[rIdx] || '')"
                    :aria-label="`选择噬菌体 ${matrixData.row_labels[rIdx]}`"
                    :data-testid="`col-check-${matrixData.row_ids[rIdx]}`"
                    @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                  />
                  <span
                    class="readiness-dot"
                    :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                    :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                    :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                  ></span>
                  <span class="header-name">{{ matrixData.row_labels[rIdx] }}</span>
                </label>
              </div>
            </th>
          </tr>
        </thead>

        <tbody v-if="!transposed">
          <tr
            v-for="(rIdx, rPos) in visibleDisplayRowIndices"
            :key="`${matrixData.row_ids[rIdx]}-${rIdx}`"
          >
            <td
              v-if="hasInlineRowTree && rPos === 0 && inlineRowTreeLayout"
              :rowspan="visibleDisplayRowIndices.length"
              class="inline-row-tree-cell"
            >
              <svg
                class="inline-tree-svg row-tree-svg"
                data-testid="inline-row-tree-svg"
                :width="inlineRowTreeLayout.width"
                :height="inlineRowTreeLayout.height"
                :data-leaf-count="inlineRowTreeLayout.leaves.length"
              >
                <line
                  v-for="(seg, idx) in inlineRowTreeLayout.segments"
                  :key="`r-seg-${idx}`"
                  :x1="seg.x1"
                  :y1="seg.y1"
                  :x2="seg.x2"
                  :y2="seg.y2"
                  class="inline-tree-line"
                />
              </svg>
            </td>
            <th
              scope="row"
              class="phage-row-header"
              :class="{ 'is-selected': selectedPhageIdSet.has(matrixData.row_ids[rIdx] || '') }"
            >
              <label class="row-header-inner">
                <input
                  type="checkbox"
                  class="axis-checkbox"
                  :checked="selectedPhageIdSet.has(matrixData.row_ids[rIdx] || '')"
                  :aria-label="`选择噬菌体 ${matrixData.row_labels[rIdx]}`"
                  :data-testid="`row-check-${matrixData.row_ids[rIdx]}`"
                  @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                />
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                  :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                  :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                ></span>
                <span class="row-name">{{ matrixData.row_labels[rIdx] }}</span>
              </label>
            </th>
            <td
              v-for="cIdx in visibleDisplayColIndices"
              :key="`${rIdx}-${cIdx}`"
              class="matrix-cell-td"
            >
              <button
                type="button"
                class="matrix-cell-btn"
                :data-testid="`matrix-cell-${rIdx}-${cIdx}`"
                :style="getCellStyle(matrixData.values[rIdx]?.[cIdx] ?? null)"
                :title="buildCellTooltip(rIdx, cIdx)"
                @click="emit('edit-cell', rIdx, cIdx)"
              >
                <span class="cell-val">{{ formatCellValue(matrixData.values[rIdx]?.[cIdx] ?? null) }}</span>
                <span class="cell-badges">
                  <span v-if="hasOdBadge(getCellMeta(rIdx, cIdx))" class="micro-badge od">OD</span>
                  <span v-if="hasHaloBadge(getCellMeta(rIdx, cIdx))" class="micro-badge halo">H</span>
                  <span v-if="hasTurbidBadge(getCellMeta(rIdx, cIdx))" class="micro-badge turbid">T</span>
                </span>
              </button>
            </td>
          </tr>
        </tbody>

        <tbody v-else>
          <tr
            v-for="(cIdx, rPos) in visibleDisplayRowIndices"
            :key="`${matrixData.col_ids[cIdx]}-${cIdx}`"
          >
            <td
              v-if="hasInlineRowTree && rPos === 0 && inlineRowTreeLayout"
              :rowspan="visibleDisplayRowIndices.length"
              class="inline-row-tree-cell"
            >
              <svg
                class="inline-tree-svg row-tree-svg"
                data-testid="inline-row-tree-svg"
                :width="inlineRowTreeLayout.width"
                :height="inlineRowTreeLayout.height"
                :data-leaf-count="inlineRowTreeLayout.leaves.length"
              >
                <line
                  v-for="(seg, idx) in inlineRowTreeLayout.segments"
                  :key="`tr-seg-${idx}`"
                  :x1="seg.x1"
                  :y1="seg.y1"
                  :x2="seg.x2"
                  :y2="seg.y2"
                  class="inline-tree-line"
                />
              </svg>
            </td>
            <th
              scope="row"
              class="phage-row-header"
              :class="{ 'is-selected': selectedHostIdSet.has(matrixData.col_ids[cIdx] || '') }"
            >
              <label class="row-header-inner">
                <input
                  type="checkbox"
                  class="axis-checkbox"
                  :checked="selectedHostIdSet.has(matrixData.col_ids[cIdx] || '')"
                  :aria-label="`选择宿主菌 ${matrixData.col_labels[cIdx]}`"
                  :data-testid="`row-check-${matrixData.col_ids[cIdx]}`"
                  @change="emit('toggle-host', matrixData.col_ids[cIdx] || '')"
                />
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                  :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                ></span>
                <span class="row-name">{{ matrixData.col_labels[cIdx] }}</span>
                <span v-if="matrixData.col_groups[cIdx]" class="header-sub-inline">
                  {{ matrixData.col_groups[cIdx] }}
                </span>
              </label>
            </th>
            <td
              v-for="rIdx in visibleDisplayColIndices"
              :key="`t-${cIdx}-${rIdx}`"
              class="matrix-cell-td"
            >
              <button
                type="button"
                class="matrix-cell-btn"
                :data-testid="`matrix-cell-${rIdx}-${cIdx}`"
                :style="getCellStyle(matrixData.values[rIdx]?.[cIdx] ?? null)"
                :title="buildCellTooltip(rIdx, cIdx)"
                @click="emit('edit-cell', rIdx, cIdx)"
              >
                <span class="cell-val">{{ formatCellValue(matrixData.values[rIdx]?.[cIdx] ?? null) }}</span>
                <span class="cell-badges">
                  <span v-if="hasOdBadge(getCellMeta(rIdx, cIdx))" class="micro-badge od">OD</span>
                  <span v-if="hasHaloBadge(getCellMeta(rIdx, cIdx))" class="micro-badge halo">H</span>
                  <span v-if="hasTurbidBadge(getCellMeta(rIdx, cIdx))" class="micro-badge turbid">T</span>
                </span>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="loading" class="loading-hint">正在更新配型矩阵...</div>
  </div>
</template>

<style scoped>
.matching-grid-wrapper {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.matrix-controls-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.control-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.8rem;
  color: #334155;
}

.control-label {
  font-weight: 600;
  white-space: nowrap;
}

.control-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 0.8rem;
  color: #334155;
  cursor: pointer;
}

.cluster-applied {
  padding: 1px 6px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-size: 0.66rem;
  font-weight: 700;
}

.dual-tree-trigger-btn.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 600;
}

.nwk-export-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.inline-nwk-link {
  border: none;
  background: transparent;
  padding: 0;
  color: #2563eb;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
}

.inline-nwk-link:hover {
  text-decoration: underline;
}

.density-switcher {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  overflow: hidden;
}

.density-btn {
  padding: 4px 9px;
  border: none;
  border-right: 1px solid var(--border-color);
  background: transparent;
  color: var(--text-secondary);
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
}

.density-btn:last-child {
  border-right: none;
}

.density-btn[aria-pressed='true'],
.density-btn.active {
  background: var(--accent-blue);
  color: var(--bio-white);
}

.density-btn:focus-visible {
  outline: 2px solid var(--accent-blue);
  outline-offset: -2px;
}

.legend-strip {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-size: 0.75rem;
  color: #64748b;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.readiness-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
  flex-shrink: 0;
}

.readiness-dot.full {
  background: #16a34a;
}

.readiness-dot.sequence_only {
  background: #2563eb;
}

.readiness-dot.unsequenced {
  background: #94a3b8;
}

.matrix-viewport-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 6px 12px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  font-size: 0.76rem;
  color: var(--text-secondary);
}

.viewport-summary {
  font-weight: 600;
  color: var(--text-primary);
}

.viewport-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.viewport-axis-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.viewport-select {
  min-width: 84px;
  padding: 2px 6px;
  font-size: 0.74rem;
}

.viewport-btn {
  padding: 2px 8px;
  font-size: 0.74rem;
}

.viewport-page-tag {
  min-width: 34px;
  text-align: center;
  font-weight: 600;
  color: #0f172a;
}

.matrix-empty-shell {
  padding: 20px 16px;
}

.matrix-scroll-area {
  overflow: auto;
  max-height: calc(100vh - 320px);
  min-height: 240px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
}

.matrix-scroll-area:focus-visible {
  outline: 2px solid var(--accent-blue);
  outline-offset: 2px;
}

.axis-checkbox {
  margin: 0;
  width: 13px;
  height: 13px;
  flex-shrink: 0;
  accent-color: var(--accent-blue);
  cursor: pointer;
}

.host-col-header.is-selected {
  background: var(--tone-info-bg);
  box-shadow: inset 0 2px 0 var(--accent-blue);
}

.phage-row-header.is-selected {
  background: var(--tone-info-bg);
  box-shadow: inset 3px 0 0 var(--accent-blue);
}

.matching-matrix-table {
  width: max-content;
  min-width: 0;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 0.76rem;
}

.corner-cell,
.host-col-header,
.phage-row-header,
.row-tree-head-cell {
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-color);
  border-right: 1px solid var(--border-color);
  text-align: left;
  vertical-align: middle;
}

.matching-matrix-table thead tr.header-labels-row th {
  position: sticky;
  top: 0;
  z-index: 3;
}

.row-tree-head-cell {
  position: sticky;
  top: 0;
  left: 0;
  z-index: 6 !important;
  width: 78px;
  min-width: 78px;
  max-width: 78px;
  background: #ffffff;
  border-right: none;
  border-bottom: 1px solid #f1f5f9;
}

.inline-col-tree-row .tree-corner-spacer {
  position: sticky;
  left: 0;
  z-index: 4;
  background: #ffffff;
  border: none;
}

.inline-col-tree-cell {
  padding: 0;
  background: #ffffff;
  border: none;
  vertical-align: bottom;
  line-height: 0;
}

.inline-col-tree-stage {
  position: relative;
  height: 62px;
  width: 100%;
  overflow: visible;
}

.inline-col-tree-stage .col-tree-svg {
  position: absolute;
  left: 0;
  bottom: 0;
  pointer-events: none;
}

.inline-row-tree-cell {
  padding: 0;
  position: sticky;
  left: 0;
  z-index: 3;
  width: 78px;
  min-width: 78px;
  max-width: 78px;
  background: #ffffff;
  border: none;
  vertical-align: top;
  line-height: 0;
}

.inline-row-tree-cell .row-tree-svg {
  position: absolute;
  top: 0;
  right: 0;
  pointer-events: none;
}

.inline-tree-svg {
  display: block;
}

.inline-tree-line {
  stroke: #64748b;
  stroke-opacity: 0.78;
  stroke-width: 1.1;
  stroke-linecap: round;
  stroke-linejoin: round;
  fill: none;
}

.corner-cell {
  position: sticky;
  top: 0;
  left: 0;
  z-index: 5 !important;
  color: #334155;
  font-weight: 700;
}

.matching-matrix-table.has-row-tree .corner-cell,
.matching-matrix-table.has-row-tree .phage-row-header {
  left: 78px;
  border-left: 1px solid #f1f5f9;
}

.corner-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
}

.host-col-header {
  text-align: center;
}

.col-header-stack {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}

.header-main {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  font-weight: 700;
  color: var(--text-strong);
  cursor: pointer;
  user-select: none;
}

.header-name {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 72px;
}

.header-sub {
  margin-top: 1px;
  font-size: 0.66rem;
  font-weight: 500;
  color: #64748b;
  font-style: italic;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 72px;
}

.header-sub-inline {
  font-size: 0.68rem;
  color: #64748b;
  font-style: italic;
}

.phage-row-header {
  position: sticky;
  left: 0;
  z-index: 2;
}

.row-header-inner {
  display: flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  user-select: none;
}

.row-name {
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.matrix-cell-td {
  padding: 1px;
  border-bottom: 1px solid #f1f5f9;
  border-right: 1px solid #f1f5f9;
  contain: layout style;
}

.matrix-cell-btn {
  position: relative;
  width: 100%;
  border: 1px solid transparent;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: transform 0.1s ease, border-color 0.1s ease;
}

.matrix-cell-btn:hover {
  border-color: #1d4ed8;
  transform: scale(1.04);
  z-index: 1;
}

.cell-val {
  font-weight: 700;
  line-height: 1;
}

.cell-badges {
  position: absolute;
  top: 1px;
  right: 2px;
  display: inline-flex;
  gap: 1px;
  pointer-events: none;
}

.micro-badge {
  font-size: 0.54rem;
  font-weight: 700;
  padding: 0 2px;
  border-radius: 3px;
  line-height: 1.15;
}

.micro-badge.od {
  background: rgba(15, 23, 42, 0.78);
  color: #ffffff;
}

.micro-badge.halo {
  background: rgba(14, 116, 144, 0.85);
  color: #ffffff;
}

.micro-badge.turbid {
  background: rgba(217, 119, 6, 0.9);
  color: #ffffff;
}

/* 三档密度样式（极简与紧凑采用竖排表头以贴合窄列宽并完整展示编号） */
.matching-matrix-table[data-header-orientation='vertical'] .host-col-header {
  vertical-align: bottom;
}
.matching-matrix-table[data-header-orientation='vertical'] .col-header-stack {
  flex-direction: row;
  align-items: flex-end;
  justify-content: center;
  gap: 2px;
  min-height: 76px;
}
.matching-matrix-table[data-header-orientation='vertical'] .header-main {
  flex-direction: column;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
}
.matching-matrix-table[data-header-orientation='vertical'] .header-name {
  writing-mode: vertical-rl;
  text-orientation: mixed;
  max-width: none;
  max-height: 112px;
  line-height: 1.15;
}
.matching-matrix-table[data-header-orientation='vertical'] .header-sub {
  margin-top: 0;
  writing-mode: vertical-rl;
  text-orientation: mixed;
  max-width: none;
  max-height: 92px;
  line-height: 1.1;
}

.density-compact .corner-cell,
.density-compact .phage-row-header {
  min-width: 118px;
  max-width: 168px;
  padding: 3px 8px;
}
.density-compact .host-col-header {
  min-width: 34px;
  max-width: 44px;
  padding: 6px 2px 5px;
  font-size: 0.72rem;
}
.density-compact .matrix-cell-btn {
  min-width: 32px;
  height: 26px;
  border-radius: 3px;
}
.density-compact .cell-val {
  font-size: 0.75rem;
}

.density-ultra .corner-cell,
.density-ultra .phage-row-header {
  min-width: 100px;
  max-width: 148px;
  padding: 2px 6px;
}
.density-ultra .host-col-header {
  min-width: 26px;
  max-width: 32px;
  padding: 5px 1px 4px;
  font-size: 0.68rem;
}
.density-ultra .col-header-stack {
  min-height: 82px;
}
.density-ultra .axis-checkbox {
  width: 12px;
  height: 12px;
}
.density-ultra .header-name {
  max-height: 96px;
}
.density-ultra .header-sub {
  display: none;
}
.density-ultra .matrix-cell-btn {
  min-width: 24px;
  width: 24px;
  height: 22px;
  border-radius: 2px;
}
.density-ultra .cell-val {
  font-size: 0.68rem;
}
.density-ultra .cell-badges {
  display: none;
}

.density-comfortable .corner-cell,
.density-comfortable .phage-row-header {
  min-width: 140px;
  max-width: 196px;
  padding: 5px 10px;
}
.density-comfortable .host-col-header {
  min-width: 66px;
  max-width: 96px;
  padding: 5px 6px;
}
.density-comfortable .header-name,
.density-comfortable .header-sub {
  max-width: 92px;
}
.density-comfortable .matrix-cell-btn {
  min-width: 60px;
  height: 32px;
  border-radius: 4px;
}
.density-comfortable .cell-val {
  font-size: 0.82rem;
}

.loading-hint {
  font-size: 0.8rem;
  color: #64748b;
}
</style>
