<script setup lang="ts">
/**
 * SyntenyQueueCard - 共线性分析排队等待与队列控制卡片（复用 WorkbenchQueueCard）
 */
import { WorkbenchQueueCard } from '../../../../../components/workbench'
import type { SyntenyHistoryItem, SyntenyQueueSnapshot } from '../types'

defineProps<{
  task: SyntenyHistoryItem
  queueStatus: SyntenyQueueSnapshot
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'pause'): void
  (e: 'resume'): void
  (e: 'new-task'): void
}>()
</script>

<template>
  <WorkbenchQueueCard
    title="共线性比较任务正在排队等待中"
    paused-title="共线性比较队列已挂起"
    :task-name="task.task_name"
    :description="`共 ${task.genome_count} 条基因组等待执行多基因组共线性比对，前序任务完成后将自动启动。`"
    :position="task.queue_position || 1"
    :is-paused="Boolean(queueStatus.is_paused)"
    accent="amber"
    new-task-label="继续新建任务"
    @cancel="emit('cancel')"
    @pause="emit('pause')"
    @resume="emit('resume')"
    @new-task="emit('new-task')"
  />
</template>
