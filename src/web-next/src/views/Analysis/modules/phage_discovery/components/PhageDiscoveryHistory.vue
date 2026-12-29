<script setup lang="ts">
/**
 * PhageDiscoveryHistory - 前噬菌体扫描历史列表（复用 WorkbenchHistoryList + WorkbenchHistoryCard）
 */
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../../../components/workbench'
import type { PhageTaskRecord } from '../types'
import { formatPhageModelBadge } from '../utils'

defineProps<{
  tasks: PhageTaskRecord[]
  activeTaskId?: string
}>()

const emit = defineEmits<{
  (e: 'select', task: PhageTaskRecord): void
  (e: 'delete', taskId: string): void
}>()

function formatDate(dateStr?: string): string {
  if (!dateStr) return '--'
  return dateStr.slice(5, 16)
}

function getStatusText(item: PhageTaskRecord): string {
  if (item.status === 'queued') {
    return item.queue_position ? `排队中 #${item.queue_position}` : '排队中'
  }
  const map: Record<PhageTaskRecord['status'], string> = {
    queued: '排队中',
    running: '扫描中',
    completed: '已完成',
    failed: '失败',
    cancelled: '已中止',
  }
  return map[item.status] || item.status
}
</script>

<template>
  <div class="phage-history-wrap">
    <WorkbenchHistoryList
      :count="tasks.length"
      :show-refresh="false"
      empty-title="暂无前噬菌体扫描记录"
      empty-description="提交任务后历史将持久保存于本地"
    >
      <WorkbenchHistoryCard
        v-for="item in tasks"
        :key="item.task_id"
        :title="item.task_name || item.task_id"
        :status="item.status"
        :status-label="getStatusText(item)"
        :active="item.task_id === activeTaskId"
        :progress="item.progress"
        :time-text="formatDate(item.created_at)"
        @select="emit('select', item)"
      >
        <template #badges>
          <span class="tag-badge version">
            {{
              formatPhageModelBadge({
                modelId: item.model_id,
                modelVersion: item.summary?.model_version || item.model_version,
                modelLabel: item.summary?.model_label,
              })
            }}
          </span>
          <span class="tag-badge device">{{ String(item.device || 'cpu').toUpperCase() }}</span>
          <span v-if="item.apply_protein_gate" class="tag-badge gate">蛋白门控</span>
          <span v-if="item.status === 'completed' && item.summary?.region_count !== undefined" class="hit-badge">
            {{ item.summary.region_count }} 个前噬菌体
          </span>
        </template>

        <template #actions>
          <button
            type="button"
            class="pd-del-btn"
            title="删除扫描记录与输出文件"
            @click="emit('delete', item.task_id)"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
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
.phage-history-wrap {
  padding: 6px;
}
.tag-badge,
.hit-badge {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 4px;
}
.tag-badge.version { background: #ede9fe; color: #6d28d9; }
.tag-badge.device { background: #f1f5f9; color: #475569; }
.tag-badge.gate { background: #ccfbf1; color: #0f766e; }
.hit-badge { background: #dcfce7; color: #15803d; }
.pd-del-btn {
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
.pd-del-btn:hover {
  background: #fee2e2;
  color: #dc2626;
}
</style>
