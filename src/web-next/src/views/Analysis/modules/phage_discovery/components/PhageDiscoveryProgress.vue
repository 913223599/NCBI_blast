<script setup lang="ts">
/**
 * PhageDiscoveryProgress - 前噬菌体扫描实时进度与终端日志（复用 WorkbenchProgressCard）
 */
import { WorkbenchProgressCard } from '../../../../../components/workbench'
import type { PhageLogItem } from '../types'

defineProps<{
  progress: number
  currentStep: string
  logs: PhageLogItem[]
  taskId: string
  status?: string
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
}>()
</script>

<template>
  <WorkbenchProgressCard
    class="progress-card"
    title="基因组前噬菌体识别与边界精修中"
    :task-id="taskId"
    :progress="progress"
    :current-step="currentStep || '正在调度计算引擎...'"
    :logs="logs"
    log-title="实时推理与分割终端日志"
    log-empty-text="正在等待引擎返回阶段输出..."
    :show-new-task="true"
    new-task-label="新建排队"
    cancel-label="中止任务"
    @cancel="emit('cancel')"
    @start-new="emit('start-new')"
  />
</template>
