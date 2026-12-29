<script setup lang="ts">
/**
 * AssemblyProgress - 基因组组装实时运行进度与遥测日志控制台（复用 WorkbenchProgressCard）
 */
import { computed } from 'vue'
import { WorkbenchProgressCard, type ProgressPhaseStep } from '../../../components/workbench'
import { useI18n } from '../../../locales'
import type { AssemblyTaskItem } from '../types'

const { t } = useI18n()

const props = defineProps<{
  task: AssemblyTaskItem
  logs: string[]
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
}>()

const isSpadesTask = computed(() => {
  const eng = String(
    props.task.config?.params?.engine || props.task.config?.engine || ''
  ).toLowerCase()
  return eng === 'spades'
})

const engineDisplayName = computed(() => (isSpadesTask.value ? 'SPAdes' : 'NGCS'))

const titleText = computed(() =>
  `${isSpadesTask.value ? 'SPAdes 组装计算中:' : t('assembly.progress.title_prefix')} ${props.task.name}`
)

const phases = computed<ProgressPhaseStep[]>(() => {
  const isHybrid = props.task.tech === 'HYBRID' || props.task.config?.params?.mode === 'hybrid'
  if (isHybrid) {
    return [
      { id: 1, name: t('assembly.progress.phase.hybrid_1'), startAt: 0, doneAt: 25 },
      { id: 2, name: t('assembly.progress.phase.hybrid_2'), startAt: 25, doneAt: 55 },
      { id: 3, name: t('assembly.progress.phase.hybrid_3'), startAt: 55, doneAt: 75 },
      { id: 4, name: t('assembly.progress.phase.hybrid_4'), startAt: 75, doneAt: 92 },
      { id: 5, name: t('assembly.progress.phase.hybrid_5'), startAt: 92, doneAt: 100 },
    ]
  }
  const isLongRead = props.task.tech === 'NANOPORE' || props.task.tech === 'PACBIO_HIFI'
  if (isLongRead) {
    return [
      { id: 1, name: t('assembly.progress.phase.long_1'), startAt: 0, doneAt: 25 },
      { id: 2, name: t('assembly.progress.phase.long_2'), startAt: 25, doneAt: 60 },
      { id: 3, name: t('assembly.progress.phase.long_3'), startAt: 60, doneAt: 80 },
      { id: 4, name: t('assembly.progress.phase.long_4'), startAt: 80, doneAt: 92 },
      { id: 5, name: t('assembly.progress.phase.long_5'), startAt: 92, doneAt: 100 },
    ]
  }
  return [
    { id: 1, name: t('assembly.progress.phase.short_1'), startAt: 0, doneAt: 15 },
    { id: 2, name: t('assembly.progress.phase.short_2'), startAt: 15, doneAt: 65 },
    { id: 3, name: t('assembly.progress.phase.short_3'), startAt: 65, doneAt: 88 },
    { id: 4, name: t('assembly.progress.phase.short_4'), startAt: 88, doneAt: 95 },
    { id: 5, name: t('assembly.progress.phase.short_5'), startAt: 95, doneAt: 100 },
  ]
})
</script>

<template>
  <WorkbenchProgressCard
    :title="titleText"
    :task-id="task.id"
    :progress="task.progress || 0"
    :current-step="task.last_step || t('assembly.progress.default_step')"
    :phases="phases"
    :logs="logs"
    :log-title="`${engineDisplayName} Pipeline Telemetry Terminal (${logs.length} lines)`"
    :log-empty-text="t('assembly.progress.empty_log')"
    :cancel-label="t('assembly.progress.stop_btn')"
    @cancel="emit('cancel')"
  />
</template>
