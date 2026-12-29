<script setup lang="ts">
/**
 * AnnotationHistory - 注释任务历史列表侧边栏（复用 WorkbenchHistoryList + WorkbenchHistoryCard）
 */
import { computed, ref } from 'vue'
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../../../components/workbench'
import type { AnnotationTaskItem } from '../types'
import { formatDisplayTime, sortAnnotationTasks, type SortOrder } from '../utils/historySorting'

const props = defineProps<{
  tasks: AnnotationTaskItem[]
  activeId: string
  isLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'select', task: AnnotationTaskItem): void
  (e: 'delete', taskId: string): void
  (e: 'refresh'): void
}>()

const sortOrder = ref<SortOrder>('asc')
try {
  const saved = localStorage.getItem('annotation_history_sort_order')
  if (saved === 'asc' || saved === 'desc') sortOrder.value = saved
} catch {
  // 本地存储不可用时使用默认值
}

function toggleSortOrder(): void {
  sortOrder.value = sortOrder.value === 'asc' ? 'desc' : 'asc'
  try {
    localStorage.setItem('annotation_history_sort_order', sortOrder.value)
  } catch {
    // 忽略
  }
}

const sortedTasks = computed(() => sortAnnotationTasks(props.tasks, sortOrder.value))

function getStatusText(item: AnnotationTaskItem): string {
  switch (item.status) {
    case 'completed': return '已完成'
    case 'running': return '分析中'
    case 'queued':
    case 'pending': return `排队中 #${item.position || 1}`
    case 'failed': return '失败'
    case 'cancelled': return '已取消'
    default: return '等待中'
  }
}
</script>

<template>
  <div class="annotation-history-panel">
    <WorkbenchHistoryList
      :count="sortedTasks.length"
      :show-sort="true"
      :sort-order="sortOrder"
      sort-asc-label="发生先后"
      sort-desc-label="最新优先"
      :is-loading="isLoading"
      empty-title="暂无历史注释记录"
      @toggle-sort="toggleSortOrder"
      @refresh="emit('refresh')"
    >
      <WorkbenchHistoryCard
        v-for="item in sortedTasks"
        :key="item.task_id"
        :title="item.task_name"
        :status="item.status"
        :status-label="getStatusText(item)"
        :active="activeId === item.task_id"
        :progress="item.progress"
        :time-text="formatDisplayTime(item.created_at)"
        @select="emit('select', item)"
      >
        <template #badges>
          <span class="meta-tag">{{ item.sample_type }}</span>
          <span
            v-if="item.summary?.degraded"
            class="degraded-mini-tag"
            title="该任务执行期间发生引擎降级，建议检查 WSL 后重跑"
          >
            已降级
          </span>
        </template>

        <template v-if="item.summary && item.status === 'completed'" #metrics>
          <span>CDS: <b>{{ item.summary.cds_count }}</b></span>
          <span>GC: <b>{{ item.summary.gc_content }}%</b></span>
        </template>

        <template #actions>
          <button
            type="button"
            class="anno-del-btn"
            title="删除该记录"
            @click="emit('delete', item.task_id)"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <polyline points="3 6 5 6 21 6" />
              <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
            </svg>
          </button>
        </template>
      </WorkbenchHistoryCard>
    </WorkbenchHistoryList>
  </div>
</template>

<style scoped>
.annotation-history-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 6px;
  box-sizing: border-box;
}
.meta-tag {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eff6ff;
  color: #2563eb;
}
.degraded-mini-tag {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: #fef3c7;
  color: #b45309;
}
.anno-del-btn {
  border: none;
  background: transparent;
  color: #94a3b8;
  width: 22px;
  height: 22px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.anno-del-btn:hover {
  background: #fee2e2;
  color: #dc2626;
}
</style>
