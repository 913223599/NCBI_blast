<script setup lang="ts">
/**
 * AnnotationModule - 基因组功能注释工作台主模块
 * 委托 AnalysisWorkbenchShell 实现双栏桌面工作台骨架与 5 态互斥调度。
 */
import { computed, onMounted, ref, watch } from 'vue';
import AnalysisWorkbenchShell from '../../../../components/workbench/AnalysisWorkbenchShell.vue';
import { useAnnotation } from './composables/useAnnotation';
import AnnotationHistory from './components/AnnotationHistory.vue';
import AnnotationSetup from './components/AnnotationSetup.vue';
import AnnotationProgress from './components/AnnotationProgress.vue';
import AnnotationResults from './components/AnnotationResults.vue';
import AnnotationQueueCard from './components/AnnotationQueueCard.vue';
import type { AnnotationTaskItem, AnnotationRunParams } from './types';

const props = defineProps<{
  initialFasta?: string;
  initialName?: string;
  initialSampleType?: 'PHAGE' | 'BACTERIA' | 'VIRUS' | 'GENERAL';
}>();

const emit = defineEmits<{
  (e: 'open-viewer', payload: { gbkText: string; taskName: string }): void;
  (e: 'open-structure', payload: { taskId: string; taskName: string }): void;
}>();

const {
  isRunning,
  isEngineBusy,
  currentTask,
  historyTasks,
  activeTaskId,
  queueStatus,
  error,
  consoleLogs,
  isHistoryLoading,
  fetchHistory,
  submitTask,
  loadTaskResult,
  cancelTask,
  deleteTask,
  downloadFile
} = useAnnotation();

const showSetupForm = ref<boolean>(false);

const viewState = computed(() => {
  if (showSetupForm.value || !currentTask.value) return 'setup';
  if (currentTask.value.status === 'queued' || currentTask.value.status === 'pending') return 'queued';
  if (currentTask.value.status === 'running' || (isRunning.value && currentTask.value.progress < 100)) {
    return 'running';
  }
  if (currentTask.value.status === 'completed') return 'results';
  return 'failed';
});

watch(
  () => props.initialFasta,
  (val) => {
    if (val && val.trim()) {
      showSetupForm.value = true;
    }
  },
  { immediate: true }
);

onMounted(async () => {
  await fetchHistory();
  const firstTask = historyTasks.value[0];
  if (firstTask && !activeTaskId.value && !props.initialFasta) {
    await loadTaskResult(firstTask.task_id);
  } else if (historyTasks.value.length === 0 || props.initialFasta) {
    showSetupForm.value = true;
  }
});

async function onRunTask(params: AnnotationRunParams) {
  try {
    await submitTask(params);
    showSetupForm.value = false;
  } catch {
    // 错误已在 useAnnotation 中捕获
  }
}

async function onSelectHistory(item: AnnotationTaskItem) {
  showSetupForm.value = false;
  await loadTaskResult(item.task_id);
}

async function onViewResults(taskId: string) {
  showSetupForm.value = false;
  isRunning.value = false;
  if (currentTask.value) {
    currentTask.value.status = 'completed';
  }
  await loadTaskResult(taskId);
}

async function handleDeleteTask(taskId: string) {
  await deleteTask(taskId);
  if (!activeTaskId.value || !currentTask.value) {
    const nextTask = historyTasks.value[0];
    if (nextTask) {
      await loadTaskResult(nextTask.task_id);
    } else {
      showSetupForm.value = true;
    }
  }
}

function onOpenViewer(gbkText: string, taskName: string) {
  emit('open-viewer', { gbkText, taskName });
}

function onOpenStructure() {
  if (!currentTask.value) return;
  emit('open-structure', {
    taskId: currentTask.value.task_id,
    taskName: currentTask.value.task_name || currentTask.value.task_id,
  });
}

function onStartNew() {
  showSetupForm.value = true;
  activeTaskId.value = '';
  currentTask.value = null;
}
</script>

<template>
  <AnalysisWorkbenchShell
    layout-mode="sticky"
    sidebar-title="注释历史记录"
    :sidebar-width="290"
    :queue-count="queueStatus?.waiting_count || 0"
    :queue-count-text="`排队中 ${queueStatus?.waiting_count || 0}`"
    :queue-count-title="queueStatus?.waiting_count ? `当前有 ${queueStatus.waiting_count} 个任务在排队` : ''"
    new-button-label="新建"
    new-button-title="新建注释任务"
    workspace-aria-label="全基因组注释工作区"
    :error="error"
    :view-state="viewState"
    :state-key="currentTask?.task_id || ''"
    :failed-title="`任务状态: ${currentTask?.status === 'failed' ? '分析失败' : '已取消'}`"
    :failed-message="currentTask?.error_msg || currentTask?.current_step || ''"
    failed-retry-label="重新配置分析"
    :is-cancelled="currentTask?.status !== 'failed'"
    @new-task="onStartNew"
    @retry="onStartNew"
  >
    <template #sidebar>
      <AnnotationHistory
        :tasks="historyTasks"
        :active-id="activeTaskId"
        :is-loading="isHistoryLoading"
        @select="onSelectHistory"
        @delete="handleDeleteTask"
        @refresh="fetchHistory"
      />
    </template>

    <template #setup>
      <AnnotationSetup
        :is-running="isRunning"
        :is-busy="isEngineBusy"
        :initial-fasta="props.initialFasta"
        :initial-name="props.initialName"
        :initial-sample-type="props.initialSampleType"
        @run="onRunTask"
      />
    </template>

    <template #queued>
      <AnnotationQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.task_id)"
        @start-new="onStartNew"
      />
    </template>

    <template #running>
      <AnnotationProgress
        v-if="currentTask"
        :progress="currentTask.progress"
        :current-step="currentTask.current_step"
        :logs="consoleLogs"
        :task-id="currentTask.task_id"
        @cancel="cancelTask(currentTask.task_id)"
        @view-results="onViewResults(currentTask.task_id)"
      />
    </template>

    <template #results>
      <AnnotationResults
        v-if="currentTask"
        :key="currentTask.task_id"
        :task="currentTask"
        @open-in-viewer="(gbk, name) => onOpenViewer(gbk, name)"
        @open-structure="onOpenStructure"
        @download="(type) => downloadFile(currentTask!.task_id, type)"
      />
    </template>
  </AnalysisWorkbenchShell>
</template>
