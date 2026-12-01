<script setup lang="ts">
/**
 * MatchingMatrixGrid - 二维菌株-噬菌体配型谱热图矩阵组件
 * 支持 6 项指标切换、复孔聚合策略、宿主物种过滤、UPGMA 行/列聚类、行列转置及基因组就绪提示。
 */
import { computed } from 'vue'
import type {
  MatchingAggregation,
  MatchingMatrixCellMeta,
  MatchingMatrixResponse,
  MatchingMetric,
} from '../../../../../bridge/domains/biobankMatching'
import type { NormalizedGenomicSample } from '../composables/useMatchingWorkspace'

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
  (e: 'update:transposed', value: boolean): void
  (e: 'update:hostSpeciesFilter', value: string): void
  (e: 'toggle-phage', phageId: string): void
  (e: 'toggle-all-phages', checked: boolean): void
  (e: 'edit-cell', rowIdx: number, colIdx: number): void
}>()

const METRIC_OPTIONS: Array<{ value: MatchingMetric; label: string }> = [
  { value: 'lysis_score', label: '裂解评分 (0-4)' },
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
      return Math.max(0, Math.min(1, value / 4))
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
      backgroundColor: '#f1f5f9',
      color: '#64748b',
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

function onSpeciesChange(event: Event): void {
  const target = event.target as HTMLSelectElement
  emit('update:hostSpeciesFilter', target.value)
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
        <select
          class="wb-select"
          data-testid="species-filter-select"
          :value="hostSpeciesFilter"
          @change="onSpeciesChange"
        >
          <option value="">全部物种</option>
          <option v-for="sp in availableSpecies" :key="sp" :value="sp">
            {{ sp }}
          </option>
        </select>
      </label>

      <label class="control-check">
        <input
          type="checkbox"
          data-testid="cluster-rows-checkbox"
          :checked="clusterRows"
          @change="onClusterRowsChange"
        />
        <span>行聚类 (UPGMA)</span>
      </label>

      <label class="control-check">
        <input
          type="checkbox"
          data-testid="cluster-cols-checkbox"
          :checked="clusterCols"
          @change="onClusterColsChange"
        />
        <span>列聚类 (UPGMA)</span>
      </label>

      <button
        type="button"
        class="wb-btn-outline"
        data-testid="transpose-btn"
        @click="emit('update:transposed', !transposed)"
      >
        {{ transposed ? '恢复标准视角 (噬菌体为行)' : '行列转置查看' }}
      </button>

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

    <!-- 矩阵表主体 -->
    <div v-if="matrixData && rowCount > 0 && colCount > 0" class="matrix-scroll-area">
      <table
        class="matching-matrix-table"
        data-testid="matching-matrix-table"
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
              v-for="(colLabel, cIdx) in matrixData.col_labels"
              :key="`${matrixData.col_ids[cIdx]}-${cIdx}`"
              class="host-col-header"
              :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
            >
              <div class="header-main">
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                  :data-testid="`readiness-dot-${matrixData.col_ids[cIdx]}`"
                  :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                ></span>
                <span class="header-name">{{ colLabel }}</span>
              </div>
              <div v-if="matrixData.col_groups[cIdx]" class="header-sub">
                {{ matrixData.col_groups[cIdx] }}
              </div>
            </th>
          </tr>
        </thead>

        <thead v-else>
          <tr>
            <th class="corner-cell">宿主菌 \ 噬菌体</th>
            <th
              v-for="(rowLabel, rIdx) in matrixData.row_labels"
              :key="`${matrixData.row_ids[rIdx]}-${rIdx}`"
              class="host-col-header"
              :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
            >
              <div class="header-main">
                <input
                  type="checkbox"
                  :checked="selectedPhageIds.includes(matrixData.row_ids[rIdx] || '')"
                  :aria-label="`选择噬菌体 ${rowLabel}`"
                  @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                />
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                  :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                  :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                ></span>
                <span class="header-name">{{ rowLabel }}</span>
              </div>
            </th>
          </tr>
        </thead>

        <tbody v-if="!transposed">
          <tr v-for="(rowLabel, rIdx) in matrixData.row_labels" :key="`${matrixData.row_ids[rIdx]}-${rIdx}`">
            <th class="phage-row-header">
              <div class="row-header-inner">
                <input
                  type="checkbox"
                  :checked="selectedPhageIds.includes(matrixData.row_ids[rIdx] || '')"
                  :aria-label="`选择噬菌体 ${rowLabel}`"
                  @change="emit('toggle-phage', matrixData.row_ids[rIdx] || '')"
                />
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.row_ids[rIdx] || '')"
                  :data-testid="`readiness-dot-${matrixData.row_ids[rIdx]}`"
                  :title="getReadinessTooltip(matrixData.row_ids[rIdx] || '')"
                ></span>
                <span class="row-name">{{ rowLabel }}</span>
              </div>
            </th>
            <td
              v-for="(_, cIdx) in matrixData.col_labels"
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
          <tr v-for="(colLabel, cIdx) in matrixData.col_labels" :key="`${matrixData.col_ids[cIdx]}-${cIdx}`">
            <th class="phage-row-header">
              <div class="row-header-inner">
                <span
                  class="readiness-dot"
                  :class="getReadinessLevel(matrixData.col_ids[cIdx] || '')"
                  :title="getReadinessTooltip(matrixData.col_ids[cIdx] || '')"
                ></span>
                <span class="row-name">{{ colLabel }}</span>
                <span v-if="matrixData.col_groups[cIdx]" class="header-sub-inline">
                  {{ matrixData.col_groups[cIdx] }}
                </span>
              </div>
            </th>
            <td
              v-for="(_, rIdx) in matrixData.row_labels"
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
  width: 8px;
  height: 8px;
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

.matrix-scroll-area {
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #ffffff;
}

.matching-matrix-table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 0.8rem;
}

.corner-cell,
.host-col-header,
.phage-row-header {
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  border-right: 1px solid #e2e8f0;
  padding: 8px 10px;
  text-align: left;
  vertical-align: middle;
}

.corner-cell {
  min-width: 170px;
  position: sticky;
  left: 0;
  z-index: 2;
  color: #334155;
  font-weight: 700;
}

.corner-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.host-col-header {
  min-width: 96px;
  text-align: center;
}

.header-main {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  font-weight: 700;
  color: #0f172a;
}

.header-sub {
  margin-top: 2px;
  font-size: 0.7rem;
  font-weight: 500;
  color: #64748b;
  font-style: italic;
}

.header-sub-inline {
  font-size: 0.7rem;
  color: #64748b;
  font-style: italic;
}

.phage-row-header {
  position: sticky;
  left: 0;
  z-index: 1;
  min-width: 170px;
}

.row-header-inner {
  display: flex;
  align-items: center;
  gap: 6px;
}

.row-name {
  font-weight: 600;
  color: #0f172a;
  white-space: nowrap;
}

.matrix-cell-td {
  padding: 2px;
  border-bottom: 1px solid #f1f5f9;
  border-right: 1px solid #f1f5f9;
}

.matrix-cell-btn {
  position: relative;
  width: 100%;
  min-width: 82px;
  height: 44px;
  border: 1px solid transparent;
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: transform 0.12s ease, border-color 0.12s ease;
}

.matrix-cell-btn:hover {
  border-color: #1d4ed8;
  transform: scale(1.02);
}

.cell-val {
  font-weight: 700;
  font-size: 0.84rem;
  line-height: 1.1;
}

.cell-badges {
  display: inline-flex;
  gap: 3px;
  margin-top: 2px;
}

.micro-badge {
  font-size: 0.62rem;
  font-weight: 700;
  padding: 0 4px;
  border-radius: 4px;
  line-height: 1.3;
}

.micro-badge.od {
  background: rgba(15, 23, 42, 0.75);
  color: #ffffff;
}

.micro-badge.halo {
  background: rgba(14, 116, 144, 0.85);
  color: #ffffff;
}

.loading-hint {
  font-size: 0.8rem;
  color: #64748b;
}
</style>
