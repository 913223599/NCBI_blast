<script setup lang="ts">
/**
 * StructureHistory - 噬菌体结构与形态预测历史列表（复用 WorkbenchHistoryList + WorkbenchHistoryCard）
 */
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../../../components/workbench'
import type { StructureTaskHistoryItem } from '../types'
import { getMorphotypeTheme } from '../utils'

defineProps<{
  tasks: StructureTaskHistoryItem[]
  activeTaskId?: string
}>()

const emit = defineEmits<{
  (e: 'select', task: StructureTaskHistoryItem): void
  (e: 'delete', taskId: string): void
}>()

function statusLabel(item: StructureTaskHistoryItem): string {
  if (item.status === 'queued') {
    return item.queue_position ? `排队 #${item.queue_position}` : '排队中'
  }
  switch (item.status) {
    case 'completed': return '已完成'
    case 'running': return item.progress > 0 ? `预测中 ${item.progress}%` : '预测中'
    case 'cancelled': return '已中止'
    case 'failed': return '失败'
    default: return item.status
  }
}

function sourceModeText(mode: string): string {
  if (mode === 'annotation') return '注释'
  if (mode === 'phage_discovery') return '前噬菌体'
  if (mode === 'paste') return '粘贴'
  return '文件'
}
</script>

<template>
  <div class="structure-history-wrap">
    <WorkbenchHistoryList
      :count="tasks.length"
      :show-refresh="false"
      empty-title="暂无结构与形态预测记录"
    >
      <WorkbenchHistoryCard
        v-for="item in tasks"
        :key="item.task_id"
        :title="item.task_name"
        :status="item.status"
        :status-label="statusLabel(item)"
        :active="activeTaskId === item.task_id"
        :progress="item.progress"
        :step-text="item.current_step"
        :time-text="item.status !== 'completed' && typeof item.created_at === 'string' ? item.created_at.slice(5, 16) : ''"
        @select="emit('select', item)"
      >
        <template #top-actions>
          <button
            type="button"
            class="st-del-btn"
            title="删除此预测记录"
            @click.stop="emit('delete', item.task_id)"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <polyline points="3 6 5 6 21 6" />
              <path d="M19 6l-1 14H6L5 6" />
              <path d="M10 11v6M14 11v6" />
            </svg>
          </button>
        </template>

        <template #badges>
          <span
            v-if="item.status === 'completed' && item.summary?.primary_morphotype"
            class="morph-pill"
            :style="{
              backgroundColor: getMorphotypeTheme(item.summary.primary_morphotype).badgeBg,
              color: getMorphotypeTheme(item.summary.primary_morphotype).badgeText,
              borderColor: getMorphotypeTheme(item.summary.primary_morphotype).badgeBorder,
            }"
          >
            {{ getMorphotypeTheme(item.summary.primary_morphotype).shortLabel }}
          </span>
          <span class="src-tag">{{ sourceModeText(item.source_mode) }}</span>
          <span v-if="item.status === 'completed' && item.summary?.estimated_tail_length_nm != null" class="len-txt">
            {{ item.summary.estimated_tail_length_nm }} nm
          </span>
          <span v-else-if="item.status === 'completed' && item.summary?.primary_morphotype === 'Podoviridae-like'" class="len-txt">
            10–25 nm
          </span>
          <span v-else-if="item.status === 'completed' && item.summary?.primary_morphotype === 'Non-tailed'" class="len-txt">
            无尾
          </span>
        </template>
      </WorkbenchHistoryCard>
    </WorkbenchHistoryList>
  </div>
</template>

<style scoped>
.structure-history-wrap {
  padding: 6px;
}
.morph-pill {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid transparent;
}
.src-tag {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
}
.len-txt {
  font-size: 10.5px;
  font-weight: 600;
  color: #0f766e;
}
.st-del-btn {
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
.st-del-btn:hover {
  background: #fee2e2;
  color: #dc2626;
}
</style>
