<script setup lang="ts">
/**
 * BioPagination - 全站统一表格与列表分页栏原语
 * 支持总数摘要、每页条数切换（含 -1 全部展开选项）、页码省略号跳转、紧凑模式与测试锚点透传。
 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    total: number
    page: number
    pageSize: number
    pageSizeOptions?: number[]
    showFirstLast?: boolean
    showPageNumbers?: boolean
    summaryText?: string
    loading?: boolean
    compact?: boolean
    prevLabel?: string
    nextLabel?: string
    indicatorText?: string
    barTestId?: string
    infoTestId?: string
    sizeSelectTestId?: string
    indicatorTestId?: string
    prevTestId?: string
    nextTestId?: string
  }>(),
  {
    pageSizeOptions: () => [10, 20, 50],
    showFirstLast: true,
    showPageNumbers: true,
    summaryText: '',
    loading: false,
    compact: false,
    prevLabel: '上一页',
    nextLabel: '下一页',
    indicatorText: '',
    barTestId: undefined,
    infoTestId: undefined,
    sizeSelectTestId: undefined,
    indicatorTestId: undefined,
    prevTestId: undefined,
    nextTestId: undefined,
  }
)

const emit = defineEmits<{
  (e: 'update:page', value: number): void
  (e: 'update:pageSize', value: number): void
  (e: 'change', payload: { page: number; pageSize: number }): void
}>()

const showAllMode = computed(() => props.pageSize <= 0)

const totalPages = computed(() => {
  if (showAllMode.value) return 1
  return Math.max(1, Math.ceil((props.total || 0) / Math.max(1, props.pageSize || 10)))
})

const safePage = computed(() => Math.min(Math.max(1, props.page || 1), totalPages.value))

const visiblePages = computed<Array<number | '...'>>(() => {
  const tp = totalPages.value
  const cur = safePage.value
  if (tp <= 7) {
    return Array.from({ length: tp }, (_, i) => i + 1)
  }
  const pages: Array<number | '...'> = [1]
  const left = Math.max(2, cur - 1)
  const right = Math.min(tp - 1, cur + 1)
  if (left > 2) pages.push('...')
  for (let p = left; p <= right; p += 1) {
    pages.push(p)
  }
  if (right < tp - 1) pages.push('...')
  pages.push(tp)
  return pages
})

function goPage(nextPage: number): void {
  if (props.loading) return
  const clamped = Math.min(Math.max(1, nextPage), totalPages.value)
  if (clamped === safePage.value) return
  emit('update:page', clamped)
  emit('change', { page: clamped, pageSize: props.pageSize })
}

function handleSizeChange(ev: Event): void {
  const raw = Number((ev.target as HTMLSelectElement).value)
  const nextSize = Number.isFinite(raw) ? raw : 10
  emit('update:pageSize', nextSize)
  emit('update:page', 1)
  emit('change', { page: 1, pageSize: nextSize })
}
</script>

<template>
  <nav
    class="bio-pagination"
    :class="{ 'is-compact': compact }"
    :data-testid="barTestId"
    aria-label="分页导航"
  >
    <div class="bio-pg-info" :data-testid="infoTestId">
      <slot name="summary">
        <template v-if="summaryText">{{ summaryText }}</template>
        <template v-else>
          共 <strong>{{ total }}</strong> 条 · 第 {{ safePage }} / {{ totalPages }} 页
        </template>
      </slot>
    </div>

    <div class="bio-pg-controls">
      <label v-if="pageSizeOptions.length > 0" class="bio-pg-size">
        <span>每页</span>
        <select
          :value="pageSize"
          :disabled="loading"
          class="bio-pg-select"
          :data-testid="sizeSelectTestId"
          aria-label="每页显示条数"
          @change="handleSizeChange"
        >
          <option v-for="opt in pageSizeOptions" :key="opt" :value="opt">
            {{ opt <= 0 ? '全部显示' : `${opt} 条` }}
          </option>
        </select>
      </label>

      <div v-if="!showAllMode" class="bio-pg-buttons">
        <button
          v-if="showFirstLast"
          type="button"
          class="bio-pg-btn"
          :disabled="loading || safePage <= 1"
          @click="goPage(1)"
        >
          首页
        </button>
        <button
          type="button"
          class="bio-pg-btn"
          :data-testid="prevTestId"
          :disabled="loading || safePage <= 1"
          @click="goPage(safePage - 1)"
        >
          {{ prevLabel }}
        </button>

        <template v-if="showPageNumbers">
          <template v-for="(item, idx) in visiblePages" :key="idx">
            <span v-if="item === '...'" class="bio-pg-ellipsis" aria-hidden="true">...</span>
            <button
              v-else
              type="button"
              class="bio-pg-btn"
              :class="{ active: item === safePage }"
              :aria-current="item === safePage ? 'page' : undefined"
              :disabled="loading"
              @click="goPage(item)"
            >
              {{ item }}
            </button>
          </template>
        </template>
        <span v-else class="bio-pg-indicator" :data-testid="indicatorTestId">
          {{ indicatorText || `第 ${safePage} / ${totalPages} 页` }}
        </span>

        <button
          type="button"
          class="bio-pg-btn"
          :data-testid="nextTestId"
          :disabled="loading || safePage >= totalPages"
          @click="goPage(safePage + 1)"
        >
          {{ nextLabel }}
        </button>
        <button
          v-if="showFirstLast"
          type="button"
          class="bio-pg-btn"
          :disabled="loading || safePage >= totalPages"
          @click="goPage(totalPages)"
        >
          末页
        </button>
      </div>
    </div>
  </nav>
</template>

<style scoped>
.bio-pagination {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: var(--bg-surface);
  border-top: 1px solid var(--border-color);
  font-size: 12px;
  color: var(--text-secondary);
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.bio-pagination.is-compact {
  padding: 6px 8px;
  background: transparent;
  border-top: none;
  gap: 8px;
}
.bio-pg-info {
  font-variant-numeric: tabular-nums;
}
.bio-pg-info strong {
  color: var(--text-strong);
}
.bio-pg-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.bio-pg-size {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.bio-pg-select {
  padding: 3.5px 7px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  font-size: 12px;
  color: var(--bio-slate-700);
  transition: border-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.bio-pg-select:focus {
  outline: none;
  border-color: var(--accent-blue);
  box-shadow: var(--shadow-focus);
}
.bio-pg-buttons {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.bio-pg-btn {
  min-width: 28px;
  padding: 4px 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  color: var(--bio-slate-700);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  box-shadow: var(--shadow-xs);
  transition: background-color var(--bio-transition-fast), border-color var(--bio-transition-fast), color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.bio-pg-btn:hover:not(:disabled) {
  background: var(--tone-info-bg);
  border-color: var(--bio-blue-300);
  color: var(--accent-blue);
}
.bio-pg-btn.active {
  background: var(--accent-blue);
  border-color: var(--accent-blue);
  color: var(--bio-white);
  font-weight: 600;
  box-shadow: var(--shadow-primary-btn);
}
.bio-pg-btn:disabled {
  opacity: 0.45;
  box-shadow: none;
  cursor: not-allowed;
}
.bio-pg-ellipsis {
  padding: 0 4px;
  color: var(--text-subtle);
}
.bio-pg-indicator {
  font-size: 12px;
  color: var(--text-secondary);
  padding: 0 4px;
  font-variant-numeric: tabular-nums;
}
</style>
