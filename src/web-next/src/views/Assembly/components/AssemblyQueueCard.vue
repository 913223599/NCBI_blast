<script setup lang="ts">
/**
 * AssemblyQueueCard - 基因组拼接任务排队等待卡片（复用 WorkbenchQueueCard）
 */
import { computed } from 'vue'
import { WorkbenchQueueCard } from '../../../components/workbench'
import type { AssemblyQueueStatus, AssemblyTaskItem } from '../types'

const props = defineProps<{
  task: AssemblyTaskItem
  queueStatus: AssemblyQueueStatus | null
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
  (e: 'pause-queue'): void
  (e: 'resume-queue'): void
}>()

const isQueuePaused = computed(() =>
  Boolean(props.queueStatus?.is_paused || props.queueStatus?.paused)
)

const runningSummary = computed(() => {
  const run = props.queueStatus?.running_task
  if (!run) return null
  return { id: run.id, name: run.name || run.id }
})
</script>

<template>
  <WorkbenchQueueCard
    title="拼接任务正在排队中"
    paused-title="拼接任务已挂起等待"
    :task-name="task.name"
    :position="task.queue_position || 1"
    :is-paused="isQueuePaused"
    accent="amber"
    :running-task="runningSummary"
    new-task-label="创建其他任务"
    @cancel="emit('cancel')"
    @pause="emit('pause-queue')"
    @resume="emit('resume-queue')"
    @new-task="emit('start-new')"
  />
</template>
