<script setup lang="ts">
/**
 * AnnotationQueueCard - 基因组注释排队等待卡片（复用 WorkbenchQueueCard）
 */
import { computed } from 'vue'
import { WorkbenchQueueCard, type QueueDetailField } from '../../../../../components/workbench'
import type { AnnotationQueueStatus, AnnotationTaskItem } from '../types'

const props = defineProps<{
  task: AnnotationTaskItem
  queueStatus?: AnnotationQueueStatus | null
}>()

const emit = defineEmits<{
  (e: 'cancel', taskId: string): void
  (e: 'start-new'): void
  (e: 'pause-queue'): void
  (e: 'resume-queue'): void
}>()

const isQueuePaused = computed(() => Boolean(props.queueStatus?.is_paused))

const realPosition = computed(() => {
  const match = props.queueStatus?.waiting_tasks?.find((w) => w.task_id === props.task.task_id)
  if (match && typeof match.position === 'number') {
    return match.position
  }
  return props.task.position || 1
})

const details = computed<QueueDetailField[]>(() => [
  { label: '任务名称', value: props.task.task_name },
  { label: '任务 ID', value: props.task.task_id, mono: true },
  { label: '生物类型', value: props.task.sample_type || '-' },
  { label: '注释引擎', value: props.task.engine || '-' },
  { label: '提交时间', value: props.task.created_at || '-', fullWidth: true },
])
</script>

<template>
  <WorkbenchQueueCard
    title="任务正在排队等待中"
    paused-title="注释任务已挂起等待"
    :task-name="task.task_name"
    description="计算引擎当前正在处理前序分析任务，系统将在前序任务完成后按顺序自动启动本任务，无需停留在本页面。"
    :position="realPosition"
    :is-paused="isQueuePaused"
    accent="blue"
    :details="details"
    @cancel="emit('cancel', task.task_id)"
    @pause="emit('pause-queue')"
    @resume="emit('resume-queue')"
    @new-task="emit('start-new')"
  />
</template>
