<script setup lang="ts">
/**
 * MatrixAxisFilterBar - 二维配型矩阵行/列搜索、快捷选择与「仅展示已勾选」控制条
 * 内联支持行与列独立搜索（关键词、物种、逗号多词与编号区间）、匹配项一键勾选/取消、
 * 仅展示已勾选子矩阵切换，并按需弹出批量选株器（复用 BioDialog + StrainPhageRangePicker）。
 */
import { computed, ref, watch } from 'vue'
import { BioDialog } from '../../../../../components/ui'
import StrainPhageRangePicker from './StrainPhageRangePicker.vue'
import type { SelectedOnlyScope } from '../utils/matrixFilter'
import type { RangePickerRecord } from '../utils/rangePicker'

let filterBarSeq = 0

interface Props {
  rowRoleLabel: string
  colRoleLabel: string
  rowQuery: string
  colQuery: string
  rowTotal: number
  colTotal: number
  rowMatchedCount: number
  colMatchedCount: number
  rowVisibleCount: number
  colVisibleCount: number
  rowSelectedCount: number
  colSelectedCount: number
  allMatchedRowsSelected: boolean
  allMatchedColsSelected: boolean
  showSelectedOnly: boolean
  selectedOnlyScope: SelectedOnlyScope
  hiddenSelectedBySearch: number
  batchPickerOpen: boolean
  phagePickerRecords: RangePickerRecord[]
  hostPickerRecords: RangePickerRecord[]
  selectedPhageIds: string[]
  selectedHostIds: string[]
}

const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'update:rowQuery', value: string): void
  (e: 'update:colQuery', value: string): void
  (e: 'update:showSelectedOnly', value: boolean): void
  (e: 'update:batchPickerOpen', value: boolean): void
  (e: 'toggle-matched-rows'): void
  (e: 'toggle-matched-cols'): void
  (e: 'clear-row-selection'): void
  (e: 'clear-col-selection'): void
  (e: 'clear-search'): void
  (e: 'reset-filters'): void
  (
    e: 'apply-batch-selection',
    payload: { phageIds: string[]; hostIds: string[]; showSelectedOnly?: boolean }
  ): void
}>()

const instanceId = ++filterBarSeq
const rowSearchInputId = `matrix-row-search-${instanceId}`
const colSearchInputId = `matrix-col-search-${instanceId}`

const draftPhageIds = ref<string[]>([])
const draftHostIds = ref<string[]>([])

watch(
  () => props.batchPickerOpen,
  (isOpen) => {
    if (isOpen) {
      draftPhageIds.value = [...props.selectedPhageIds]
      draftHostIds.value = [...props.selectedHostIds]
    }
  }
)

const hasRowSearch = computed(() => props.rowQuery.trim().length > 0)
const hasColSearch = computed(() => props.colQuery.trim().length > 0)
const hasAnySearch = computed(() => hasRowSearch.value || hasColSearch.value)
const hasActiveFilter = computed(() => hasAnySearch.value || props.showSelectedOnly)

const rowSelectActionLabel = computed(() => {
  if (hasRowSearch.value) {
    return props.allMatchedRowsSelected
      ? `取消匹配 (${props.rowMatchedCount})`
      : `勾选匹配 (${props.rowMatchedCount})`
  }
  return props.allMatchedRowsSelected ? '取消全选' : '全选行'
})

const colSelectActionLabel = computed(() => {
  if (hasColSearch.value) {
    return props.allMatchedColsSelected
      ? `取消匹配 (${props.colMatchedCount})`
      : `勾选匹配 (${props.colMatchedCount})`
  }
  return props.allMatchedColsSelected ? '取消全选' : '全选列'
})

const selectedSummaryBadge = computed(() => {
  const r = props.rowSelectedCount
  const c = props.colSelectedCount
  if (r > 0 && c > 0) return `${r}行 × ${c}列`
  if (r > 0) return `${r}行`
  if (c > 0) return `${c}列`
  return ''
})

const scopeStatusText = computed(() => {
  if (!props.showSelectedOnly) return ''
  if (props.selectedOnlyScope === 'phage_only') {
    return `已按勾选展示噬菌体（宿主菌未勾选，当前显示全部匹配宿主菌）`
  }
  if (props.selectedOnlyScope === 'host_only') {
    return `已按勾选展示宿主菌（噬菌体未勾选，当前显示全部匹配噬菌体）`
  }
  return ''
})

const showStatusLine = computed(
  () =>
    hasAnySearch.value ||
    Boolean(scopeStatusText.value) ||
    (props.showSelectedOnly && props.hiddenSelectedBySearch > 0)
)

function onRowInput(event: Event): void {
  emit('update:rowQuery', (event.target as HTMLInputElement).value)
}

function onColInput(event: Event): void {
  emit('update:colQuery', (event.target as HTMLInputElement).value)
}

function onSearchKeydown(axis: 'row' | 'col', event: KeyboardEvent): void {
  if (event.key !== 'Escape') return
  const current = axis === 'row' ? props.rowQuery : props.colQuery
  if (!current) return
  event.stopPropagation()
  if (axis === 'row') emit('update:rowQuery', '')
  else emit('update:colQuery', '')
}

function closeBatchPicker(): void {
  emit('update:batchPickerOpen', false)
}

function applyBatchSelection(enableSelectedOnly: boolean): void {
  emit('apply-batch-selection', {
    phageIds: [...draftPhageIds.value],
    hostIds: [...draftHostIds.value],
    showSelectedOnly: enableSelectedOnly,
  })
  emit('update:batchPickerOpen', false)
}
</script>

<template>
  <div class="matrix-filter-shell" data-testid="matrix-axis-filter-bar">
    <div class="matrix-filter-row" role="search" aria-label="矩阵行与列搜索及选择">
      <!-- 行搜索与选择 -->
      <div class="axis-filter-group" data-testid="matrix-row-filter-group">
        <label :for="rowSearchInputId" class="axis-tag">行 · {{ rowRoleLabel }}</label>
        <div class="axis-search-wrap">
          <input
            :id="rowSearchInputId"
            type="text"
            class="wb-input axis-search-input"
            data-testid="matrix-row-search-input"
            :value="rowQuery"
            :placeholder="`搜索${rowRoleLabel}编号/名称，支持逗号或区间`"
            @input="onRowInput"
            @keydown="onSearchKeydown('row', $event)"
          />
          <button
            v-if="rowQuery"
            type="button"
            class="axis-clear-input-btn"
            aria-label="清空行搜索词"
            data-testid="matrix-row-search-clear-btn"
            @click="emit('update:rowQuery', '')"
          >
            &times;
          </button>
        </div>

        <button
          type="button"
          class="wb-btn-outline axis-action-btn"
          data-testid="matrix-row-select-matched-btn"
          :disabled="rowMatchedCount === 0"
          :title="hasRowSearch ? `对当前搜索匹配的 ${rowMatchedCount} 项行数据切换勾选` : '全选或取消全选当前行'"
          @click="emit('toggle-matched-rows')"
        >
          {{ rowSelectActionLabel }}
        </button>

        <span
          v-if="rowSelectedCount > 0"
          class="wb-chip info axis-selected-chip"
          data-testid="matrix-row-selected-chip"
        >
          <span>已选 {{ rowSelectedCount }}</span>
          <button
            type="button"
            class="chip-clear-btn"
            :aria-label="`清空已选${rowRoleLabel}`"
            data-testid="matrix-row-clear-selection-btn"
            @click="emit('clear-row-selection')"
          >
            &times;
          </button>
        </span>
      </div>

      <!-- 列搜索与选择 -->
      <div class="axis-filter-group" data-testid="matrix-col-filter-group">
        <label :for="colSearchInputId" class="axis-tag">列 · {{ colRoleLabel }}</label>
        <div class="axis-search-wrap">
          <input
            :id="colSearchInputId"
            type="text"
            class="wb-input axis-search-input"
            data-testid="matrix-col-search-input"
            :value="colQuery"
            :placeholder="`搜索${colRoleLabel}编号/物种，支持逗号或区间`"
            @input="onColInput"
            @keydown="onSearchKeydown('col', $event)"
          />
          <button
            v-if="colQuery"
            type="button"
            class="axis-clear-input-btn"
            aria-label="清空列搜索词"
            data-testid="matrix-col-search-clear-btn"
            @click="emit('update:colQuery', '')"
          >
            &times;
          </button>
        </div>

        <button
          type="button"
          class="wb-btn-outline axis-action-btn"
          data-testid="matrix-col-select-matched-btn"
          :disabled="colMatchedCount === 0"
          :title="hasColSearch ? `对当前搜索匹配的 ${colMatchedCount} 项列数据切换勾选` : '全选或取消全选当前列'"
          @click="emit('toggle-matched-cols')"
        >
          {{ colSelectActionLabel }}
        </button>

        <span
          v-if="colSelectedCount > 0"
          class="wb-chip info axis-selected-chip"
          data-testid="matrix-col-selected-chip"
        >
          <span>已选 {{ colSelectedCount }}</span>
          <button
            type="button"
            class="chip-clear-btn"
            :aria-label="`清空已选${colRoleLabel}`"
            data-testid="matrix-col-clear-selection-btn"
            @click="emit('clear-col-selection')"
          >
            &times;
          </button>
        </span>
      </div>

      <!-- 仅展示已勾选 & 批量选择器 -->
      <div class="selection-mode-group" data-testid="matrix-selection-actions">
        <button
          type="button"
          class="wb-btn-outline selected-only-btn"
          data-testid="matrix-show-selected-only-btn"
          :aria-pressed="showSelectedOnly"
          :title="
            showSelectedOnly
              ? '点击恢复展示全部匹配行与列'
              : '仅展示已勾选的行或列数据（只勾选单轴时另一轴保留全部匹配项）'
          "
          @click="emit('update:showSelectedOnly', !showSelectedOnly)"
        >
          <span>仅展示已勾选</span>
          <span v-if="selectedSummaryBadge" class="selected-summary-pill">
            {{ selectedSummaryBadge }}
          </span>
        </button>

        <button
          type="button"
          class="wb-btn-outline axis-action-btn"
          data-testid="matrix-open-batch-picker-btn"
          @click="emit('update:batchPickerOpen', true)"
        >
          批量筛选
        </button>

        <button
          v-if="hasActiveFilter"
          type="button"
          class="wb-btn-link reset-filter-link"
          data-testid="matrix-reset-filter-btn"
          @click="emit('reset-filters')"
        >
          重置筛选
        </button>
      </div>
    </div>

    <!-- 仅在存在搜索或勾选作用域提示时展示的状态行 -->
    <div v-if="showStatusLine" class="filter-status-strip" role="status">
      <span class="status-count">
        当前视图：行 {{ rowVisibleCount }} / {{ rowTotal }} · 列 {{ colVisibleCount }} / {{ colTotal }}
      </span>
      <span v-if="scopeStatusText" class="status-note">{{ scopeStatusText }}</span>
      <span v-if="showSelectedOnly && hiddenSelectedBySearch > 0" class="status-warn">
        <span>当前搜索词隐藏了 {{ hiddenSelectedBySearch }} 项已勾选数据</span>
        <button
          type="button"
          class="wb-btn-link status-inline-btn"
          data-testid="matrix-clear-search-keep-selected-btn"
          @click="emit('clear-search')"
        >
          清除搜索查看全部已选
        </button>
      </span>
    </div>

    <!-- 批量行/列选择弹窗（复用 BioDialog + StrainPhageRangePicker） -->
    <BioDialog
      :open="batchPickerOpen"
      title="批量筛选与选择行 / 列"
      subtitle="支持按属/种、编号区间与拖拽框选，应用后可一键仅展示已勾选子矩阵"
      size="xl"
      dialog-test-id="matrix-batch-picker-dialog"
      @update:open="emit('update:batchPickerOpen', $event)"
    >
      <StrainPhageRangePicker
        v-if="batchPickerOpen"
        v-model:selected-host-ids="draftHostIds"
        v-model:selected-phage-ids="draftPhageIds"
        :hosts="hostPickerRecords"
        :phages="phagePickerRecords"
        host-title="宿主菌"
        phage-title="噬菌体"
        list-max-height="360px"
      />

      <template #footer>
        <div class="batch-dialog-footer">
          <span class="batch-dialog-stat">
            当前已选：噬菌体 <strong>{{ draftPhageIds.length }}</strong> · 宿主菌
            <strong>{{ draftHostIds.length }}</strong>
          </span>
          <div class="batch-dialog-actions">
            <button type="button" class="wb-btn-outline" @click="closeBatchPicker">取消</button>
            <button
              type="button"
              class="wb-btn-outline"
              data-testid="matrix-batch-apply-btn"
              @click="applyBatchSelection(false)"
            >
              仅应用勾选
            </button>
            <button
              type="button"
              class="wb-btn-primary"
              data-testid="matrix-batch-apply-only-btn"
              @click="applyBatchSelection(true)"
            >
              应用并仅展示已勾选
            </button>
          </div>
        </div>
      </template>
    </BioDialog>
  </div>
</template>

<style scoped>
.matrix-filter-shell {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 12px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-card);
  box-shadow: var(--shadow-xs);
}

.matrix-filter-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
}

.axis-filter-group {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 280px;
  min-width: 0;
}

.axis-tag {
  font-size: 0.76rem;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  flex-shrink: 0;
}

.axis-search-wrap {
  position: relative;
  flex: 1 1 150px;
  min-width: 120px;
  max-width: 260px;
  display: flex;
  align-items: center;
}

.axis-search-input {
  width: 100%;
  min-width: 0;
  padding: 4px 24px 4px 9px;
  font-size: 0.76rem;
  min-block-size: 28px;
}

.axis-clear-input-btn {
  position: absolute;
  right: 4px;
  top: 50%;
  transform: translateY(-50%);
  border: none;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  font-size: 0.9rem;
  line-height: 1;
  min-inline-size: 20px;
  min-block-size: 20px;
  border-radius: var(--radius-xs);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.axis-clear-input-btn:hover {
  background: var(--bg-hover);
  color: var(--text-strong);
}

.axis-clear-input-btn:focus-visible,
.chip-clear-btn:focus-visible,
.selected-only-btn:focus-visible,
.axis-action-btn:focus-visible {
  outline: 2px solid var(--accent-blue);
  outline-offset: 2px;
}

.axis-action-btn {
  padding: 4px 9px;
  font-size: 0.74rem;
  min-block-size: 28px;
  white-space: nowrap;
  flex-shrink: 0;
}

.axis-selected-chip {
  padding: 2px 4px 2px 8px;
  font-size: 0.72rem;
  white-space: nowrap;
  flex-shrink: 0;
}

.chip-clear-btn {
  border: none;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font-size: 0.85rem;
  line-height: 1;
  padding: 0 3px;
  border-radius: var(--radius-xs);
}

.chip-clear-btn:hover {
  background: var(--tone-info-border);
}

.selection-mode-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.selected-only-btn {
  padding: 4px 10px;
  font-size: 0.76rem;
  min-block-size: 28px;
  white-space: nowrap;
}

.selected-only-btn[aria-pressed='true'] {
  background: var(--accent-blue);
  border-color: var(--accent-blue);
  color: var(--bio-white);
  box-shadow: var(--shadow-primary-btn);
}

.selected-only-btn[aria-pressed='true']:hover {
  background: var(--accent-blue-hover);
  border-color: var(--accent-blue-hover);
  color: var(--bio-white);
}

.selected-summary-pill {
  padding: 0 6px;
  border-radius: var(--radius-pill);
  font-size: 0.7rem;
  font-weight: 700;
  background: var(--tone-info-bg);
  color: var(--accent-blue);
}

.selected-only-btn[aria-pressed='true'] .selected-summary-pill {
  background: rgba(255, 255, 255, 0.22);
  color: var(--bio-white);
}

.reset-filter-link {
  font-size: 0.74rem;
  white-space: nowrap;
}

.filter-status-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  padding-top: 6px;
  border-top: 1px solid var(--border-light);
  font-size: 0.74rem;
  color: var(--text-secondary);
}

.status-count {
  font-weight: 600;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.status-note {
  color: var(--text-muted);
}

.status-warn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 1px 8px;
  border-radius: var(--radius-sm);
  background: var(--tone-warning-bg);
  border: 1px solid var(--tone-warning-border);
  color: var(--tone-warning-fg);
}

.status-inline-btn {
  font-size: 0.74rem;
}

.batch-dialog-footer {
  width: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.batch-dialog-stat {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.batch-dialog-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
</style>
