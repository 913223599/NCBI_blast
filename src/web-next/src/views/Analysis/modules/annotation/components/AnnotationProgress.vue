<script setup lang="ts">
/**
 * AnnotationProgress - 注释执行实时进度与日志终端面板（复用 WorkbenchProgressCard）
 */
import { WorkbenchProgressCard } from '../../../../../components/workbench'

defineProps<{
  progress: number
  currentStep: string
  logs: string[]
  taskId: string
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'view-results'): void
}>()
</script>

<template>
  <WorkbenchProgressCard
    :title="progress >= 100 ? '注释分析已全部完成' : '注释分析管线正在执行'"
    :task-id="taskId"
    :progress="progress"
    :completed="progress >= 100"
    :current-step="currentStep || '正在调度生物信息学计算引擎...'"
    :logs="logs"
    :log-title="`实时日志终端 [Task: ${taskId}]`"
    log-empty-text="等待日志输出..."
    cancel-label="取消任务"
    view-results-label="查看分析结果"
    @cancel="emit('cancel')"
    @view-results="emit('view-results')"
  />
</template>
