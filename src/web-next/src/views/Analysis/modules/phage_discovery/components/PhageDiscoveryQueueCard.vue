<script setup lang="ts">
/**
 * PhageDiscoveryQueueCard - 前噬菌体扫描排队卡片（复用 WorkbenchQueueCard）
 */
import { computed } from 'vue'
import { WorkbenchQueueCard, type QueueDetailField } from '../../../../../components/workbench'
import type { PhageQueueSnapshot, PhageTaskRecord } from '../types'

const props = defineProps<{
  task: PhageTaskRecord
  queueStatus: PhageQueueSnapshot
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
  (e: 'pause-queue'): void
  (e: 'resume-queue'): void
}>()

const isQueuePaused = computed(() =>
  Boolean(props.queueStatus.is_paused || props.queueStatus.paused)
)

const realPosition = computed(() => {
  const matched = (props.queueStatus.waiting_tasks || []).find(
    (item) => item.task_id === props.task.task_id
  )
  if (matched && typeof matched.position === 'number') return matched.position
  const idx = (props.queueStatus.queued || []).indexOf(props.task.task_id)
  if (idx >= 0) return idx + 1
  return props.task.queue_position || 1
})

const runningAhead = computed(() => {
  const first = props.queueStatus.running_tasks?.[0]
  if (first) return { id: first.task_id, name: first.task_name || first.task_id }
  const firstId = props.queueStatus.running?.[0]
  if (firstId) return { id: firstId, name: firstId }
  return null
})

const details = computed<QueueDetailField[]>(() => [
  { label: '任务名称', value: props.task.task_name },
  { label: '任务 ID', value: props.task.task_id, mono: true },
  { label: '计算设备', value: String(props.task.device || 'auto').toUpperCase() },
  {
    label: '标志蛋白门控',
    value: props.task.apply_protein_gate ? '已开启 (BLASTp)' : '未开启 (纯模型)',
  },
  { label: '提交时间', value: props.task.created_at || '-', fullWidth: true },
])
</script>

<template>
  <WorkbenchQueueCard
    class="phage-queue-card"
    title="前噬菌体扫描任务正在排队等待中"
    paused-title="前噬菌体扫描任务已挂起等待"
    :task-name="task.task_name"
    :position="realPosition"
    :is-paused="isQueuePaused"
    accent="amber"
    :running-task="runningAhead"
    :details="details"
    @cancel="emit('cancel')"
    @pause="emit('pause-queue')"
    @resume="emit('resume-queue')"
    @new-task="emit('start-new')"
  />
</template>
