<script setup lang="ts">
/**
 * StructureProgress - 噬菌体结构与尾部形态解析进度面板（复用 WorkbenchProgressCard）
 */
import { WorkbenchProgressCard } from '../../../../../components/workbench'
import type { StructureLogLine } from '../composables/usePhageStructure'

defineProps<{
  progress: number
  currentStep?: string
  logs: StructureLogLine[]
  taskId: string
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
}>()
</script>

<template>
  <WorkbenchProgressCard
    title="正在执行结构与尾部形态解析"
    :task-id="taskId"
    :progress="progress"
    :current-step="currentStep || '正在协调 PHROGs 结构同源扫描与 TMP 标尺解析...'"
    :logs="logs"
    log-title="执行追踪日志"
    log-empty-text="等待计算节点回传进度..."
    :show-new-task="true"
    new-task-label="提交新任务"
    cancel-label="中止分析"
    @cancel="emit('cancel')"
    @start-new="emit('start-new')"
  />
</template>
