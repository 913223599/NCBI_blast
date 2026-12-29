<script setup lang="ts">
/**
 * StructureQueueCard - 噬菌体结构与尾型预测排队卡片（复用 WorkbenchQueueCard）
 */
import { computed } from 'vue'
import { WorkbenchQueueCard } from '../../../../../components/workbench'
import type { StructureQueueSnapshot, StructureTaskHistoryItem } from '../types'

const props = defineProps<{
  task: StructureTaskHistoryItem
  queueStatus: StructureQueueSnapshot
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
  (e: 'view-task', taskId: string): void
  (e: 'pause-queue'): void
  (e: 'resume-queue'): void
}>()

const isQueuePaused = computed(() =>
  Boolean(props.queueStatus.is_paused || props.queueStatus.paused)
)

const runningMeta = computed(() => {
  const first = props.queueStatus.running_tasks?.[0]
  return first ? { id: first.task_id, name: first.task_name } : null
})

const waitingList = computed(() =>
  (props.queueStatus.waiting_tasks || []).map((w, idx) => ({
    id: w.task_id,
    name: w.task_name,
    position: w.position || idx + 1,
  }))
)

const descriptionText = computed(
  () =>
    `当前后台结构预测队列正在依次自动处理（运行中: ${props.queueStatus.running_count}，等待中: ${props.queueStatus.queued_count}），前序完成后将自动接续分析。`
)
</script>

<template>
  <WorkbenchQueueCard
    title="自动队列排队等待中"
    paused-title="结构预测队列已挂起"
    :task-name="task.task_name"
    :description="descriptionText"
    :position="task.queue_position || 1"
    :is-paused="isQueuePaused"
    accent="amber"
    :running-task="runningMeta"
    :can-view-running="true"
    :waiting-tasks="waitingList"
    :current-task-id="task.task_id"
    new-task-label="继续批量导入"
    @cancel="emit('cancel')"
    @pause="emit('pause-queue')"
    @resume="emit('resume-queue')"
    @new-task="emit('start-new')"
    @view-task="(tid) => emit('view-task', tid)"
  />
</template>
