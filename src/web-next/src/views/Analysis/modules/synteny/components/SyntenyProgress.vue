<script setup lang="ts">
/**
 * SyntenyProgress - 共线性分析实时计算进度面板（复用 WorkbenchProgressCard）
 */
import { WorkbenchProgressCard } from '../../../../../components/workbench'
import type { SyntenyHistoryItem } from '../types'

defineProps<{
  task: SyntenyHistoryItem
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
}>()
</script>

<template>
  <WorkbenchProgressCard
    :title="`正在执行共线性分析：${task.task_name}`"
    :subtitle="`参与基因组：${task.genome_count} 株`"
    :task-id="task.task_id"
    :progress="task.progress || 5"
    :current-step="task.current_step || '正在执行多基因组共线性比对与链化...'"
    :show-logs="false"
    cancel-label="中止分析"
    @cancel="emit('cancel')"
  />
</template>
