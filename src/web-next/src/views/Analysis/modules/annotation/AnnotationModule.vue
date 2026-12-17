<script setup lang="ts">
/**
 * AnnotationModule - 基因组功能注释工作台主模块
 * 委托 AnalysisWorkbenchShell 实现双栏桌面工作台骨架与 5 态互斥调度。
 */
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { getActivePinia } from 'pinia';
import AnalysisWorkbenchShell from '../../../../components/workbench/AnalysisWorkbenchShell.vue';
import { useWorkflowBusStore, type ArtifactRef } from '../../../../stores/workflowBus';
import { recordSampleAnalysisLink } from '../../../../utils/analysisLinkRecorder';
import { useAnnotation } from './composables/useAnnotation';
import AnnotationHistory from './components/AnnotationHistory.vue';
import AnnotationSetup from './components/AnnotationSetup.vue';
import AnnotationProgress from './components/AnnotationProgress.vue';
import AnnotationResults from './components/AnnotationResults.vue';
import AnnotationQueueCard from './components/AnnotationQueueCard.vue';
import type { AnnotationTaskItem, AnnotationRunParams } from './types';

export interface AnnotationBusHandoff {
  fastaPath?: string;
  fastaContent?: string;
  taskName?: string;
  sampleType?: 'PHAGE' | 'BACTERIA' | 'VIRUS' | 'GENERAL';
  sampleId?: string;
  nonce: number;
}

const props = defineProps<{
  initialFasta?: string;
  initialName?: string;
  initialSampleType?: 'PHAGE' | 'BACTERIA' | 'VIRUS' | 'GENERAL';
}>();

const emit = defineEmits<{
  (e: 'open-viewer', payload: { gbkText: string; taskName: string }): void;
  (e: 'open-structure', payload: { taskId: string; taskName: string; sampleId?: string }): void;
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
  pauseQueue,
  resumeQueue,
  deleteTask,
  downloadFile
} = useAnnotation();

const showSetupForm = ref<boolean>(false);
const pendingSampleId = ref<string>('');
const pendingTargetTaskId = ref<string>('');
const busHandoff = ref<AnnotationBusHandoff | null>(null);
const taskSampleMap = new Map<string, string>();
let handoffSeq = 0;

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null;
}

function resolveAnnotationSampleType(raw: unknown): AnnotationBusHandoff['sampleType'] | undefined {
  const upper = typeof raw === 'string' ? raw.trim().toUpperCase() : '';
  if (upper === 'PHAGE' || upper === 'BACTERIA' || upper === 'VIRUS' || upper === 'GENERAL') {
    return upper;
  }
  return undefined;
}

function applyConsumedArtifact(artifact: ArtifactRef): void {
  const sid = artifact.sampleId || artifact.sampleIds?.[0] || '';
  if (sid) {
    pendingSampleId.value = sid;
  }

  if (artifact.sourceModule === 'strain' && artifact.metadata?.linkId && artifact.sourceTaskId) {
    pendingTargetTaskId.value = artifact.sourceTaskId;
    if (historyTasks.value.some((t) => t.task_id === artifact.sourceTaskId)) {
      showSetupForm.value = false;
      void loadTaskResult(artifact.sourceTaskId);
      pendingTargetTaskId.value = '';
    }
    return;
  }

  const rawName =
    (typeof artifact.metadata?.taskName === 'string' && artifact.metadata.taskName) ||
    artifact.label ||
    '';
  const taskName = rawName ? rawName.replace(/\.(fasta|fa|fna|fsa|gbk|gb|gz)+$/i, '') : '';
  handoffSeq += 1;
  busHandoff.value = {
    fastaPath: artifact.fastaPath || artifact.filePath || '',
    fastaContent: artifact.sequenceText || '',
    taskName: taskName ? (taskName.endsWith('_Anno') ? taskName : `${taskName}_Anno`) : undefined,
    sampleType:
      resolveAnnotationSampleType(artifact.metadata?.sampleType) ||
      (artifact.sourceModule === 'phage_discovery' ? 'PHAGE' : undefined),
    sampleId: sid || undefined,
    nonce: handoffSeq,
  };
  showSetupForm.value = true;
}

function consumeAnnotationHandoff(): void {
  const bus = getWorkflowBusSafe();
  if (!bus) return;
  const artifact = bus.consume('annotation');
  if (artifact) {
    applyConsumedArtifact(artifact);
  }
}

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

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.annotation,
  (pending) => {
    if (pending) {
      consumeAnnotationHandoff();
    }
  },
  { immediate: true }
);

onActivated(() => {
  consumeAnnotationHandoff();
});

watch(
  [
    () => viewState.value,
    () => currentTask.value?.task_id,
    () => currentTask.value?.status,
    () => currentTask.value?.files,
  ],
  ([state]) => {
    if (state !== 'results' || !currentTask.value || currentTask.value.status !== 'completed') {
      return;
    }
    const task = currentTask.value;
    const hasDetails = Boolean(task.files) || Object.keys(task.summary || {}).length > 0;
    if (!hasDetails) return;
    const sampleId =
      (task as AnnotationTaskItem & { sample_id?: string }).sample_id ||
      taskSampleMap.get(task.task_id) ||
      '';
    if (!sampleId) return;
    void recordSampleAnalysisLink({
      sampleId,
      module: 'annotation',
      taskId: task.task_id,
      taskName: task.task_name || task.task_id,
      status: 'completed',
      resultPath: task.files?.gbk || task.files?.gff || '',
      metadata: {
        summary: task.summary || {},
      },
    });
  },
  { immediate: true }
);

onMounted(async () => {
  await fetchHistory();
  if (pendingTargetTaskId.value) {
    const targetId = pendingTargetTaskId.value;
    pendingTargetTaskId.value = '';
    if (historyTasks.value.some((t) => t.task_id === targetId)) {
      showSetupForm.value = false;
      await loadTaskResult(targetId);
      return;
    }
  }
  const firstTask = historyTasks.value[0];
  if (firstTask && !activeTaskId.value && !props.initialFasta && !busHandoff.value && !showSetupForm.value) {
    await loadTaskResult(firstTask.task_id);
  } else if (historyTasks.value.length === 0 || props.initialFasta || busHandoff.value) {
    showSetupForm.value = true;
  }
});

async function onRunTask(params: AnnotationRunParams & { sample_id?: string }) {
  const sid = params.sample_id || pendingSampleId.value;
  try {
    await submitTask(params);
    if (sid && currentTask.value?.task_id) {
      taskSampleMap.set(currentTask.value.task_id, sid);
      pendingSampleId.value = '';
    }
    busHandoff.value = null;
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

function onOpenStructure(sampleId?: string) {
  if (!currentTask.value) return;
  const resolvedSid =
    sampleId ||
    (currentTask.value as AnnotationTaskItem & { sample_id?: string }).sample_id ||
    taskSampleMap.get(currentTask.value.task_id) ||
    undefined;
  emit('open-structure', {
    taskId: currentTask.value.task_id,
    taskName: currentTask.value.task_name || currentTask.value.task_id,
    sampleId: resolvedSid,
  });
}

function onStartNew() {
  showSetupForm.value = true;
  pendingSampleId.value = '';
  busHandoff.value = null;
  activeTaskId.value = '';
  currentTask.value = null;
  isRunning.value = false;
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
        :bus-handoff="busHandoff"
        @run="onRunTask"
      />
    </template>

    <template #queued>
      <AnnotationQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.task_id)"
        @pause-queue="pauseQueue"
        @resume-queue="resumeQueue"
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
        @open-structure="(sid) => onOpenStructure(sid)"
        @download="(type) => downloadFile(currentTask!.task_id, type)"
      />
    </template>
  </AnalysisWorkbenchShell>
</template>
