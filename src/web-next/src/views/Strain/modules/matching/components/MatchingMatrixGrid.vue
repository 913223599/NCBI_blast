<script setup lang="ts">
/**
 * MatchingMatrixGrid - 二维菌株-噬菌体配型谱热图矩阵组件
 * 支持 6 项指标切换、复孔聚合策略、宿主物种过滤、UPGMA 行/列聚类、行列转置及基因组就绪提示。
 */
import { computed, ref, watch } from 'vue'
import type {
  MatchingAggregation,
  MatchingMatrixCellMeta,
  MatchingMatrixResponse,
  MatchingMetric,
} from '../../../../../bridge/domains/biobankMatching'
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'
import SpeciesGenusFilter from '../../../../../components/strain/SpeciesGenusFilter.vue'
import MatchingDualTreePanel from './MatchingDualTreePanel.vue'
import {
  buildSpeciesGroups,
  decodeSpeciesFilter,
  encodeSpeciesFilter,
} from '../../../../../utils/hostSpeciesGroups'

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
  readinessById: Record<string, NormalizedGenomicSample>
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  loading: false,
})

const emit = defineEmits<{
  (e: 'update:metric', value: MatchingMetric): void
  (e: 'update:aggregation', value: MatchingAggregation): void
  (e: 'update:clusterRows', value: boolean): void
  (e: 'update:clusterCols', value: boolean): void
  (e: 'toggle-dual-tree', value: boolean): void
  (e: 'update:transposed', value: boolean): void
  (e: 'update:hostSpeciesFilter', value: string): void
  (e: 'toggle-phage', phageId: string): void
  (e: 'toggle-all-phages', checked: boolean): void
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

const scrollAreaRef = ref<HTMLElement | null>(null)
const rowPage = ref(1)
const colPage = ref(1)
const rowWindowSize = ref<number>(DEFAULT_ROW_WINDOW)
const colWindowSize = ref<number>(DEFAULT_COL_WINDOW)
const showDualTreePanel = ref<boolean>(true)
const focusedRowIdx = ref<number | null>(null)
const focusedColIdx = ref<number | null>(null)

const isDualTreeActive = computed(() => props.clusterRows && props.clusterCols)
const activeRowNewick = computed(() => (props.clusterRows ? (props.matrixData?.row_newick ?? null) : null))
const activeColNewick = computed(() => (props.clusterCols ? (props.matrixData?.col_newick ?? null) : null))
const hasComputedTree = computed(() => Boolean(activeRowNewick.value || activeColNewick.value))
const activeRowLabel = computed(() =>
  focusedRowIdx.value !== null ? (props.matrixData?.row_labels[focusedRowIdx.value] ?? null) : null
)
const activeColLabel = computed(() =>
  focusedColIdx.value !== null ? (props.matrixData?.col_labels[focusedColIdx.value] ?? null) : null
)

const displayRowTotal = computed(() => (props.transposed ? colCount.value : rowCount.value))
const displayColTotal = computed(() => (props.transposed ? rowCount.value : colCount.value))

const needsRowPaging = computed(() => displayRowTotal.value > DEFAULT_ROW_WINDOW)
const needsColPaging = computed(() => displayColTotal.value > DEFAULT_COL_WINDOW)
const needsViewportControls = computed(() => needsRowPaging.value || needsColPaging.value)

const rowTotalPages = computed(() => {
  if (rowWindowSize.value <= 0 || displayRowTotal.value === 0) return 1
  return Math.max(1, Math.ceil(displayRowTotal.value / rowWindowSize.value))
})

const colTotalPages = computed(() => {
  if (colWindowSize.value <= 0 || displayColTotal.value === 0) return 1
  return Math.max(1, Math.ceil(displayColTotal.value / colWindowSize.value))
})

const visibleDisplayRowIndices = computed<number[]>(() => {
  const total = displayRowTotal.value
  if (total === 0) return []
  if (rowWindowSize.value <= 0) {
    return Array.from({ length: total }, (_, idx) => idx)
  }
  const safePage = Math.min(Math.max(1, rowPage.value), rowTotalPages.value)
  const start = (safePage - 1) * rowWindowSize.value
  const end = Math.min(total, start + rowWindowSize.value)
  return Array.from({ length: end - start }, (_, idx) => start + idx)
})

const visibleDisplayColIndices = computed<number[]>(() => {
  const total = displayColTotal.value
  if (total === 0) return []
  if (colWindowSize.value <= 0) {
    return Array.from({ length: total }, (_, idx) => idx)
  }
  const safePage = Math.min(Math.max(1, colPage.value), colTotalPages.value)
  const start = (safePage - 1) * colWindowSize.value
  const end = Math.min(total, start + colWindowSize.value)
  return Array.from({ length: end - start }, (_, idx) => start + idx)
})

const rowRangeLabel = computed(() => {
  const indices = visibleDisplayRowIndices.value
  if (indices.length === 0) return '0 / 0'
  return `${indices[0]! + 1}-${indices[indices.length - 1]! + 1} / ${displayRowTotal.value}`
})

const colRangeLabel = computed(() => {
  const indices = visibleDisplayColIndices.value
  if (indices.length === 0) return '0 / 0'
  return `${indices[0]! + 1}-${indices[indices.length - 1]! + 1} / ${displayColTotal.value}`
})

const isShowingAllCells = computed(
  () =>
    (!needsRowPaging.value || rowWindowSize.value === 0) &&
    (!needsColPaging.value || colWindowSize.value === 0)
)

watch(
  () => [rowCount.value, colCount.value, props.transposed],
  () => {
    rowPage.value = 1
    colPage.value = 1
    focusedRowIdx.value = null
    focusedColIdx.value = null
  }
)

watch(
  () => [props.clusterRows, props.clusterCols],
  ([r, c]) => {
    if (r || c) {
      showDualTreePanel.value = true
    }
  }
)

function handleToggleDualTree(): void {
  const next = !isDualTreeActive.value
  if (next) {
    showDualTreePanel.value = true
  }
  emit('toggle-dual-tree', next)
}

function jumpToRowByLabel(label: string): void {
  const labels = props.matrixData?.row_labels ?? []
  const idx = labels.indexOf(label)
  if (idx < 0) return
  focusedRowIdx.value = idx
  if (!props.transposed) {
    if (rowWindowSize.value > 0) {
      rowPage.value = Math.floor(idx / rowWindowSize.value) + 1
    }
  } else if (colWindowSize.value > 0) {
    colPage.value = Math.floor(idx / colWindowSize.value) + 1
  }
}

function jumpToColByLabel(label: string): void {
  const labels = props.matrixData?.col_labels ?? []
  const idx = labels.indexOf(label)
  if (idx < 0) return
  focusedColIdx.value = idx
  if (!props.transposed) {
    if (colWindowSize.value > 0) {
      colPage.value = Math.floor(idx / colWindowSize.value) + 1
    }
  } else if (rowWindowSize.value > 0) {
    rowPage.value = Math.floor(idx / rowWindowSize.value) + 1
  }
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

const allPhagesSelected = computed(() => {
  const ids = props.matrixData?.row_ids ?? []
  return ids.length > 0 && ids.every((id) => props.selectedPhageIds.includes(id))
})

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

function getCellMeta(rIdx: number, cIdx: number): MatchingMatrixCellMeta | undefined {
  return props.matrixData?.cell_meta?.[rIdx]?.[cIdx]
}

function hasOdBadge(meta: MatchingMatrixCellMeta | undefined): boolean {
  if (!meta) return false
  return Boolean(meta.has_od_curve || meta.auc_ratio !== null || meta.growth_inhibition_pct !== null)
}

function hasHaloBadge(meta: MatchingMatrixCellMeta | undefined): boolean {
  if (!meta) return false
  return meta.halo_diameter_mm !== null && meta.halo_diameter_mm !== undefined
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

function onClusterRowsChange(event: Event): void {
  const target = event.target as HTMLInputElement
  emit('update:clusterRows', target.checked)
}

function onClusterColsChange(event: Event): void {
  const target = event.target as HTMLInputElement
  emit('update:clusterCols', target.checked)
}

function onSelectAllPhagesChange(event: Event): void {
  const target = event.target as HTMLInputElement
  emit('toggle-all-phages', target.checked)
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

      <label class="control-check">
        <input
          type="checkbox"
          data-testid="cluster-rows-checkbox"
          :checked="clusterRows"
          @change="onClusterRowsChange"
        />
        <span>行聚类 (UPGMA)</span>
        <span
          v-if="clusterRows && matrixData?.row_newick"
          class="cluster-applied"
          data-testid="row-cluster-applied"
        >
          已聚类
        </span>
      </label>

      <label class="control-check">
        <input
          type="checkbox"
          data-testid="cluster-cols-checkbox"
          :checked="clusterCols"
          @change="onClusterColsChange"
        />
        <span>列聚类 (UPGMA)</span>
        <span
          v-if="clusterCols && matrixData?.col_newick"
          class="cluster-applied"
          data-testid="col-cluster-applied"
        >
          已聚类
        </span>
      </label>

      <button
        type="button"
        class="wb-btn-outline dual-tree-trigger-btn"
        :class="{ active: isDualTreeActive }"
        data-testid="dual-tree-btn"
        :disabled="loading || rowCount < 2 || colCount < 2"
        @click="handleToggleDualTree"
      >
        {{ isDualTreeActive ? '关闭双进化树' : '双进化树 (UPGMA)' }}
      </button>

      <button
        v-if="hasComputedTree && !showDualTreePanel"
        type="button"
        class="wb-btn-outline"
        data-testid="dual-tree-expand-btn"
        @click="showDualTreePanel = true"
      >
        展开树图
      </button>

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

    <!-- 即时双进化树（UPGMA 聚类）面板 -->
    <MatchingDualTreePanel
      v-if="hasComputedTree && showDualTreePanel"
      :row-newick="activeRowNewick"
      :col-newick="activeColNewick"
      :active-row-label="activeRowLabel"
      :active-col-label="activeColLabel"
      :loading="loading"
      @select-row="jumpToRowByLabel"
      @select-col="jumpToColByLabel"
      @close="showDualTreePanel = false"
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

    <!-- 矩阵表主体 -->
    <div
      v-if="matrixData && rowCount > 0 && colCount > 0"
      ref="scrollAreaRef"
      class="matrix-scroll-area"
    >
      <table
        class="matching-matrix-table"
        :class="`density-${density}`"
        data-testid="matching-matrix-table"
        :data-density="density"
        :data-header-orientation="density === 'comfortable' ? 'horizontal' : 'vertical'"
        :data-transposed="String(transposed)"
      >
        <thead v-if="!transposed">
          <tr>
            <th class="corner-cell">
              <label class="corner-check">
                <input
                  type="checkbox"
                  aria-label="全选噬菌体"
                  :checked="allPhagesSelected"
                  @change="onSelectAllPhagesChange"
                />
                <span>噬菌体 \ 宿主菌</span>
              </label>
            </th>
            <th
              v-for="cIdx in visibleDisplayColIndices"
              :key="`${matrixData.col_ids[cIdx]}-${cIdx}`"
              class="host-col-header"
              :class="{ 'focused-axis': focusedColIdx === cIdx }"
              :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
            >
              <div class="col-header-stack">
                <div class="header-main">
                  <span
                    class="readiness-dot"
                    :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                    :data-testid="`readiness-dot-${matrixData.col_ids[cIdx]}`"
                    :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                  ></span>
                  <span class="header-name">{{ matrixData.col_labels[cIdx] }}</span>
                </div>
                <div v-if="matrixData.col_groups[cIdx]" class="header-sub">
                  {{ matrixData.col_groups[cIdx] }}
                </div>
              </div>
            </th>
          </tr>
        </thead>

        <thead v-else>
          <tr>
            <th class="corner-cell">宿主菌 \ 噬菌体</th>
            <th
              v-for="rIdx in visibleDisplayColIndices"
              :key="`${matrixData.row_ids[rIdx]}-${rIdx}`"
              class="host-col-header"
              :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
            >
              <div class="col-header-stack">
                <div class="header-main">
                  <input
                    type="checkbox"
                    :checked="selectedPhageIds.includes(matrixData.row_ids[rIdx] || '')"
                    :aria-label="`选择噬菌体 ${matrixData.row_labels[rIdx]}`"
                    @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                  />
                  <span
                    class="readiness-dot"
                    :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                    :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                    :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                  ></span>
                  <span class="header-name">{{ matrixData.row_labels[rIdx] }}</span>
                </div>
              </div>
            </th>
          </tr>
        </thead>

        <tbody v-if="!transposed">
          <tr
            v-for="rIdx in visibleDisplayRowIndices"
            :key="`${matrixData.row_ids[rIdx]}-${rIdx}`"
            :class="{ 'focused-row': focusedRowIdx === rIdx }"
          >
            <th class="phage-row-header" :class="{ 'focused-axis': focusedRowIdx === rIdx }">
              <div class="row-header-inner">
                <input
                  type="checkbox"
                  :checked="selectedPhageIds.includes(matrixData.row_ids[rIdx] || '')"
                  :aria-label="`选择噬菌体 ${matrixData.row_labels[rIdx]}`"
                  @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                />
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                  :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                  :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                ></span>
                <span class="row-name">{{ matrixData.row_labels[rIdx] }}</span>
              </div>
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
                </span>
              </button>
            </td>
          </tr>
        </tbody>

        <tbody v-else>
          <tr
            v-for="cIdx in visibleDisplayRowIndices"
            :key="`${matrixData.col_ids[cIdx]}-${cIdx}`"
          >
            <th class="phage-row-header">
              <div class="row-header-inner">
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                  :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                ></span>
                <span class="row-name">{{ matrixData.col_labels[cIdx] }}</span>
                <span v-if="matrixData.col_groups[cIdx]" class="header-sub-inline">
                  {{ matrixData.col_groups[cIdx] }}
                </span>
              </div>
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

.focused-axis {
  background: #fef3c7 !important;
  box-shadow: inset 0 0 0 1px #f59e0b;
}

.focused-row .matrix-cell-td {
  background: rgba(254, 243, 199, 0.35);
}

.density-switcher {
  display: inline-flex;
  align-items: center;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  overflow: hidden;
}

.density-btn {
  padding: 4px 9px;
  border: none;
  border-right: 1px solid #e2e8f0;
  background: transparent;
  color: #475569;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
}

.density-btn:last-child {
  border-right: none;
}

.density-btn.active {
  background: #2563eb;
  color: #ffffff;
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
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
  font-size: 0.76rem;
  color: #475569;
}

.viewport-summary {
  font-weight: 600;
  color: #334155;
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

.matrix-scroll-area {
  overflow: auto;
  max-height: calc(100vh - 290px);
  min-height: 240px;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #ffffff;
}

.matching-matrix-table tbody tr {
  contain: layout style;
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
.phage-row-header {
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  border-right: 1px solid #e2e8f0;
  text-align: left;
  vertical-align: middle;
}

.matching-matrix-table thead th {
  position: sticky;
  top: 0;
  z-index: 3;
}

.corner-cell {
  position: sticky;
  top: 0;
  left: 0;
  z-index: 5 !important;
  color: #334155;
  font-weight: 700;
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
  color: #0f172a;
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
}

.row-name {
  font-weight: 600;
  color: #0f172a;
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
  min-height: 68px;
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
