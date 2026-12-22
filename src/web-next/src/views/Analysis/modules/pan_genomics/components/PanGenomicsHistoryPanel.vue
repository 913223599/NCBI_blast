<script setup lang="ts">
/**
 * PanGenomicsHistoryPanel - 多样本泛基因组比较分析历史记录侧栏组件
 * 支持搜索、状态筛选、时间排序、结果查阅、重命名、载入配置、取消及删除清理。
 */
import { computed, ref } from 'vue'
import {
  formatDisplayTime,
  sortAnnotationTasks,
  type SortOrder,
} from '../../annotation/utils/historySorting'
import type { PanGenomicsHistoryItem } from '../types'

const SORT_STORAGE_KEY = 'pan_genomics_history_sort_order'

const props = withDefaults(
  defineProps<{
    tasks: PanGenomicsHistoryItem[]
    activeTaskId: string
    isLoading: boolean
    loadingTaskId?: string
  }>(),
  {
    loadingTaskId: '',
  }
)

const emit = defineEmits<{
  (e: 'select', task: PanGenomicsHistoryItem): void
  (e: 'rename', task: PanGenomicsHistoryItem): void
  (e: 'reuse-config', task: PanGenomicsHistoryItem): void
  (e: 'delete', task: PanGenomicsHistoryItem): void
  (e: 'cancel', task: PanGenomicsHistoryItem): void
  (e: 'refresh'): void
  (e: 'new-analysis'): void
  (e: 'collapse'): void
}>()

const searchQuery = ref('')
const statusFilter = ref<'all' | 'completed'>('all')

function readSortOrder(): SortOrder {
  try {
    const saved = localStorage.getItem(SORT_STORAGE_KEY)
    if (saved === 'asc' || saved === 'desc') return saved
  } catch {
    // 本地存储不可用时使用默认倒序
  }
  return 'desc'
}

const sortOrder = ref<SortOrder>(readSortOrder())

function toggleSortOrder(): void {
  sortOrder.value = sortOrder.value === 'desc' ? 'asc' : 'desc'
  try {
    localStorage.setItem(SORT_STORAGE_KEY, sortOrder.value)
  } catch {
    // 忽略持久化异常
  }
}

const completedCount = computed(() =>
  props.tasks.filter((item) => item.status === 'completed').length
)

const filteredTasks = computed<PanGenomicsHistoryItem[]>(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const base = props.tasks.filter((item) => {
    if (statusFilter.value === 'completed' && item.status !== 'completed') {
      return false
    }
    if (!q) return true
    if ((item.task_name || '').toLowerCase().includes(q)) return true
    if ((item.task_id || '').toLowerCase().includes(q)) return true
    const samples = item.params?.samples || []
    return samples.some(
      (s) =>
        (s.sample_name || '').toLowerCase().includes(q) ||
        (s.sample_id || '').toLowerCase().includes(q)
    )
  })
  return sortAnnotationTasks(base, sortOrder.value)
})

function isActiveStatus(status: PanGenomicsHistoryItem['status']): boolean {
  return status === 'running' || status === 'queued' || status === 'pending'
}

function getStatusBadgeClass(status: PanGenomicsHistoryItem['status']): string {
  switch (status) {
    case 'completed':
      return 'badge-success'
    case 'running':
      return 'badge-running'
    case 'queued':
    case 'pending':
      return 'badge-queued'
    case 'failed':
      return 'badge-failed'
    case 'cancelled':
      return 'badge-cancelled'
    default:
      return 'badge-cancelled'
  }
}

function getStatusLabel(item: PanGenomicsHistoryItem): string {
  switch (item.status) {
    case 'completed':
      return '已完成'
    case 'running':
      return `分析中 ${item.progress || 0}%`
    case 'queued':
    case 'pending':
      return item.queue_position ? `排队 #${item.queue_position}` : '排队中'
    case 'failed':
      return '失败'
    case 'cancelled':
      return '已取消'
    default:
      return item.status
  }
}

function formatThresholdText(item: PanGenomicsHistoryItem): string {
  const raw = item.params?.identity_threshold
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return ''
  return `阈值 ${Math.round(raw * 100)}%`
}

function formatSamplePreview(item: PanGenomicsHistoryItem): string {
  const samples = item.params?.samples || []
  if (samples.length === 0) return ''
  const preview = samples
    .slice(0, 2)
    .map((s) => s.sample_name || s.sample_id)
    .filter(Boolean)
  if (preview.length === 0) return ''
  const suffix = samples.length > 2 ? ` 等 ${samples.length} 株` : ''
  return `${preview.join('、')}${suffix}`
}
</script>

<template>
  <aside
    class="pan-history-panel"
    data-testid="pan-history-panel"
    aria-label="比较基因组学分析历史记录"
  >
    <div class="ph-header">
      <div class="ph-title-wrap">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2.2" aria-hidden="true">
          <path d="M12 8v4l3 3" />
          <circle cx="12" cy="12" r="9" />
        </svg>
        <h2 class="ph-title">分析历史</h2>
        <span class="ph-count">{{ tasks.length }}</span>
      </div>

      <div class="ph-header-actions">
        <button
          type="button"
          class="ph-new-btn"
          data-testid="pan-history-new-btn"
          title="新建比较基因组学分析"
          @click="emit('new-analysis')"
        >
          新建
        </button>
        <button
          type="button"
          class="ph-icon-btn"
          data-testid="pan-history-refresh-btn"
          aria-label="刷新历史记录"
          title="刷新历史记录"
          @click="emit('refresh')"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
            <path d="M23 4v6h-6M1 20v-6h6" />
            <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
          </svg>
        </button>
        <button
          type="button"
          class="ph-icon-btn"
          data-testid="pan-history-collapse-btn"
          aria-label="收起历史记录栏"
          title="收起历史记录栏"
          @click="emit('collapse')"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
            <polyline points="15 18 9 12 15 6" />
          </svg>
        </button>
      </div>
    </div>

    <div class="ph-controls">
      <div class="ph-search-wrap">
        <label for="pan-history-search" class="visually-hidden">搜索历史记录</label>
        <svg class="ph-search-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <input
          id="pan-history-search"
          v-model="searchQuery"
          type="text"
          class="ph-search-input"
          data-testid="pan-history-search-input"
          placeholder="搜索名称 / 样本 / ID..."
        />
        <button
          v-if="searchQuery"
          type="button"
          class="ph-search-clear"
          aria-label="清空搜索词"
          @click="searchQuery = ''"
        >
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>

      <div class="ph-filter-row">
        <div class="ph-filter-tabs" role="group" aria-label="记录状态筛选">
          <button
            type="button"
            class="ph-filter-tab"
            :class="{ active: statusFilter === 'all' }"
            data-testid="pan-history-filter-all"
            :aria-pressed="statusFilter === 'all'"
            @click="statusFilter = 'all'"
          >
            全部 ({{ tasks.length }})
          </button>
          <button
            type="button"
            class="ph-filter-tab"
            :class="{ active: statusFilter === 'completed' }"
            data-testid="pan-history-filter-completed"
            :aria-pressed="statusFilter === 'completed'"
            @click="statusFilter = 'completed'"
          >
            已完成 ({{ completedCount }})
          </button>
        </div>

        <button
          type="button"
          class="ph-sort-btn"
          data-testid="pan-history-sort-btn"
          :title="sortOrder === 'desc' ? '当前：最新优先，点击切换为最早优先' : '当前：最早优先，点击切换为最新优先'"
          @click="toggleSortOrder"
        >
          {{ sortOrder === 'desc' ? '最新' : '最早' }}
        </button>
      </div>
    </div>

    <div v-if="isLoading && tasks.length === 0" class="ph-loading">
      <div class="ph-spinner"></div>
      <span>正在读取历史记录...</span>
    </div>

    <div v-else-if="tasks.length === 0" class="ph-empty">
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="1.6" aria-hidden="true">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
        <line x1="16" y1="13" x2="8" y2="13" />
        <line x1="16" y1="17" x2="8" y2="17" />
      </svg>
      <p class="ph-empty-title">暂无保存的分析记录</p>
      <p class="ph-empty-desc">运行比较基因组学分析后，结果将自动保存在此，便于随时查阅。</p>
    </div>

    <div v-else-if="filteredTasks.length === 0" class="ph-empty">
      <p class="ph-empty-title">未找到匹配的记录</p>
      <button
        type="button"
        class="ph-reset-btn"
        @click="searchQuery = ''; statusFilter = 'all'"
      >
        重置筛选条件
      </button>
    </div>

    <ul v-else class="ph-list">
      <li
        v-for="item in filteredTasks"
        :key="item.task_id"
        class="ph-card"
        :class="{
          active: activeTaskId === item.task_id,
          loading: loadingTaskId === item.task_id,
        }"
        :data-testid="`pan-history-item-${item.task_id}`"
      >
        <button
          type="button"
          class="ph-select-btn"
          :data-testid="`pan-history-select-${item.task_id}`"
          :aria-current="activeTaskId === item.task_id ? 'true' : undefined"
          @click="emit('select', item)"
        >
          <div class="ph-card-head">
            <span class="ph-card-name" :title="item.task_name">{{ item.task_name || item.task_id }}</span>
            <span :class="['ph-status-badge', getStatusBadgeClass(item.status)]">
              {{ getStatusLabel(item) }}
            </span>
          </div>

          <div class="ph-card-meta">
            <span class="ph-meta-pill">{{ item.sample_count }} 株</span>
            <span v-if="formatThresholdText(item)" class="ph-meta-pill">
              {{ formatThresholdText(item) }}
            </span>
            <span class="ph-meta-time" :title="item.created_at ? `保存时间: ${item.created_at}` : undefined">
              {{ formatDisplayTime(item.created_at) }}
            </span>
          </div>

          <div v-if="formatSamplePreview(item)" class="ph-sample-preview" :title="formatSamplePreview(item)">
            {{ formatSamplePreview(item) }}
          </div>

          <div v-if="item.status === 'completed' && item.summary" class="ph-summary-chips">
            <span class="ph-chip-core">核心 {{ item.summary.core_clusters_count }}</span>
            <span class="ph-chip-acc">附属 {{ item.summary.accessory_clusters_count }}</span>
            <span class="ph-chip-uniq">特有 {{ item.summary.unique_clusters_count }}</span>
          </div>

          <div v-if="isActiveStatus(item.status)" class="ph-progress-block">
            <div class="ph-progress-track">
              <div
                class="ph-progress-fill"
                :style="{ width: `${Math.max(5, item.progress || 0)}%` }"
              ></div>
            </div>
            <span v-if="item.current_step" class="ph-step-text">{{ item.current_step }}</span>
          </div>

          <div v-else-if="item.status === 'failed' && item.error_msg" class="ph-error-text" :title="item.error_msg">
            {{ item.error_msg }}
          </div>
        </button>

        <div class="ph-card-actions">
          <button
            v-if="item.params?.samples?.length"
            type="button"
            class="ph-action-btn"
            :data-testid="`pan-history-reuse-${item.task_id}`"
            :aria-label="`载入 ${item.task_name} 的配置`"
            @click="emit('reuse-config', item)"
          >
            载入配置
          </button>
          <button
            type="button"
            class="ph-action-btn"
            :data-testid="`pan-history-rename-${item.task_id}`"
            :aria-label="`重命名 ${item.task_name}`"
            @click="emit('rename', item)"
          >
            重命名
          </button>
          <button
            v-if="isActiveStatus(item.status)"
            type="button"
            class="ph-action-btn danger"
            :data-testid="`pan-history-cancel-${item.task_id}`"
            :aria-label="`取消 ${item.task_name}`"
            @click="emit('cancel', item)"
          >
            取消
          </button>
          <button
            type="button"
            class="ph-action-btn danger ph-delete-btn"
            :data-testid="`pan-history-delete-${item.task_id}`"
            :aria-label="`删除 ${item.task_name}`"
            @click="emit('delete', item)"
          >
            删除
          </button>
        </div>
      </li>
    </ul>
  </aside>
</template>

<style scoped src="./panGenomicsHistoryPanel.css"></style>
