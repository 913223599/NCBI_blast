<script setup lang="ts">
/**
 * AssemblyView - 基因组组装工作台
 * 委托 AnalysisWorkbenchShell (layoutMode="full") 实现全高双栏独立滚动，全面对接 NGCS 引擎。
 */
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { getActivePinia } from 'pinia';
import AnalysisWorkbenchShell from '../components/workbench/AnalysisWorkbenchShell.vue';
import { BioAlertBanner, BioStatusBadge } from '../components/ui';
import { useI18n } from '../locales';
import { useWorkflowBusStore } from '../stores/workflowBus';
import { recordSampleAnalysisLink } from '../utils/analysisLinkRecorder';
import { useAssembly } from './Assembly/composables/useAssembly';
import AssemblyHistory from './Assembly/components/AssemblyHistory.vue';
import AssemblySetup from './Assembly/components/AssemblySetup.vue';
import AssemblyQueueCard from './Assembly/components/AssemblyQueueCard.vue';
import AssemblyProgress from './Assembly/components/AssemblyProgress.vue';
import AssemblyResults from './Assembly/components/AssemblyResults.vue';
import type { AssemblyTaskItem, AssemblyRunParams } from './Assembly/types';

const {
  isRunning,
  isEngineBusy,
  currentTask,
  resultData,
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
  downloadFasta,
  openFolder
} = useAssembly();

const { t } = useI18n();
const showSetupForm = ref<boolean>(false);
const pendingSampleId = ref<string>('');
const pendingTargetTaskId = ref<string>('');
const taskSampleMap = new Map<string, string>();

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null;
}

function consumeAssemblyHandoff(): void {
  const bus = getWorkflowBusSafe();
  if (!bus) return;
  const artifact = bus.consume('assembly');
  if (!artifact) return;

  const sid = artifact.sampleId || artifact.sampleIds?.[0] || '';
  if (sid) {
    pendingSampleId.value = sid;
  }

  if (artifact.sourceModule === 'strain' && artifact.metadata?.linkId && artifact.sourceTaskId) {
    pendingTargetTaskId.value = artifact.sourceTaskId;
    if (historyTasks.value.some((item) => item.id === artifact.sourceTaskId)) {
      showSetupForm.value = false;
      void loadTaskResult(artifact.sourceTaskId);
      pendingTargetTaskId.value = '';
    }
    return;
  }

  showSetupForm.value = true;
}

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.assembly,
  (pending) => {
    if (pending) {
      consumeAssemblyHandoff();
    }
  },
  { immediate: true }
);

onActivated(() => {
  consumeAssemblyHandoff();
});

onMounted(async () => {
  await fetchHistory();
  if (pendingTargetTaskId.value) {
    const targetId = pendingTargetTaskId.value;
    pendingTargetTaskId.value = '';
    if (historyTasks.value.some((item) => item.id === targetId)) {
      showSetupForm.value = false;
      await loadTaskResult(targetId);
      return;
    }
  }
  const firstTask = historyTasks.value[0];
  if (firstTask && !activeTaskId.value && !showSetupForm.value) {
    await loadTaskResult(firstTask.id);
  } else if (historyTasks.value.length === 0) {
    showSetupForm.value = true;
  }
});

async function onRunTask(params: AssemblyRunParams) {
  showSetupForm.value = false;
  const sid = (params as AssemblyRunParams & { sample_id?: string }).sample_id || pendingSampleId.value;
  try {
    await submitTask(params);
    if (sid && currentTask.value?.id) {
      taskSampleMap.set(currentTask.value.id, sid);
      pendingSampleId.value = '';
    }
  } catch {
    // 错误已在 composable 中处理
  }
}

async function onSelectHistory(item: AssemblyTaskItem) {
  showSetupForm.value = false;
  await loadTaskResult(item.id);
}

function onStartNew() {
  showSetupForm.value = true;
  pendingSampleId.value = '';
  activeTaskId.value = '';
  currentTask.value = null;
  resultData.value = null;
}

type AssemblyTaskWithError = AssemblyTaskItem & { error_msg?: string | null };

function isFailedOrAbortedStatus(status?: string): boolean {
  return Boolean(status && ['failed', 'error', 'cancelled', 'aborted'].includes(status));
}

function getFailedStatusLabel(status?: string): string {
  if (status === 'cancelled' || status === 'aborted') {
    return '已中止';
  }
  return '组装失败';
}

function getTaskErrorMessage(task: AssemblyTaskItem): string {
  const withErr = task as AssemblyTaskWithError;
  return withErr.error_msg || error.value || task.last_step || '任务未能正常完成，请检查输入参数与日志后重试';
}

const viewState = computed(() => {
  if (showSetupForm.value || !currentTask.value) return 'setup';
  if (currentTask.value.status === 'queued' || currentTask.value.status === 'pending') return 'queued';
  if (currentTask.value.status === 'running' || isRunning.value) return 'running';
  if (isFailedOrAbortedStatus(currentTask.value.status)) return 'failed';
  return 'results';
});

watch(
  [
    () => viewState.value,
    () => currentTask.value?.id,
    () => currentTask.value?.status,
    () => resultData.value?.task_id,
    () => resultData.value?.fasta_path,
  ],
  ([state]) => {
    if (state !== 'results' || !currentTask.value) return;
    const task = currentTask.value;
    if (task.status !== 'completed' && resultData.value?.status !== 'completed') return;
    if (!resultData.value || resultData.value.task_id !== task.id) return;
    const sampleId = task.sample_id || taskSampleMap.get(task.id) || '';
    if (!sampleId) return;
    void recordSampleAnalysisLink({
      sampleId,
      module: 'assembly',
      taskId: task.id,
      taskName: task.name || task.id,
      status: 'completed',
      resultPath: resultData.value.fasta_path || '',
      metadata: {
        summary: resultData.value.stats || task.results || {},
      },
    });
  },
  { immediate: true }
);

async function handleDeleteTask(taskId: string) {
  await deleteTask(taskId);
  if (!activeTaskId.value || !currentTask.value) {
    const nextTask = historyTasks.value[0];
    if (nextTask) {
      await loadTaskResult(nextTask.id);
    } else {
      showSetupForm.value = true;
    }
  }
}

function handleBatchCompareSynteny(items: AssemblyTaskItem[]) {
  if (items.length < 2) return;
  const bus = getWorkflowBusSafe();
  if (!bus) return;
  bus.dispatchTo('synteny', {
    kind: 'fasta',
    label: `${items.length} 份拼接基因组`,
    sourceModule: 'assembly',
    metadata: {
      genomes: items.map((item) => ({
        source_kind: 'assembly',
        source_id: item.id,
        label: item.name || item.id,
        sample_id: item.sample_id || undefined,
        sample_type: item.sample_type || undefined,
      })),
    },
  });
}
</script>

<template>
  <AnalysisWorkbenchShell
    layout-mode="full"
    :sidebar-title="t('assembly.sidebar.title')"
    :sidebar-width="280"
    :queue-count="queueStatus?.waiting_count || 0"
    :queue-count-text="t('assembly.sidebar.queued', { count: queueStatus?.waiting_count || 0 })"
    :queue-count-title="queueStatus?.waiting_count ? t('assembly.sidebar.queued_title', { count: queueStatus.waiting_count }) : ''"
    :new-button-label="t('assembly.sidebar.new_btn')"
    :new-button-title="t('assembly.sidebar.new_title')"
    :workspace-aria-label="t('assembly.workspace_aria')"
    :error="error"
    :view-state="viewState"
    :state-key="currentTask?.id || ''"
    @new-task="onStartNew"
  >
    <template #sidebar>
      <AssemblyHistory
        :tasks="historyTasks"
        :active-id="activeTaskId"
        :is-loading="isHistoryLoading"
        @select="onSelectHistory"
        @delete="handleDeleteTask"
        @refresh="fetchHistory"
        @compare-synteny="handleBatchCompareSynteny"
      />
    </template>

    <template #setup>
      <AssemblySetup
        :is-running="isRunning"
        :is-busy="isEngineBusy"
        @run="onRunTask"
      />
    </template>

    <template #queued>
      <AssemblyQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.id)"
        @pause-queue="pauseQueue"
        @resume-queue="resumeQueue"
        @start-new="onStartNew"
      />
    </template>

    <template #running>
      <AssemblyProgress
        v-if="currentTask"
        :task="currentTask"
        :logs="consoleLogs"
        @cancel="cancelTask(currentTask.id)"
      />
    </template>

    <template #failed>
      <div v-if="currentTask" data-testid="assembly-failed-panel" class="failed-diagnostic-card">
        <div class="failed-header">
          <div class="failed-title-group">
            <div class="failed-icon" :class="currentTask.status">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
                <circle cx="12" cy="12" r="10" />
                <line x1="15" y1="9" x2="9" y2="15" />
                <line x1="9" y1="9" x2="15" y2="15" />
              </svg>
            </div>
            <div>
              <div class="failed-title-line">
                <h3 class="failed-task-name">{{ currentTask.name }}</h3>
                <BioStatusBadge
                  :status="currentTask.status"
                  :label="getFailedStatusLabel(currentTask.status)"
                  size="xs"
                />
              </div>
              <p class="failed-meta">
                任务 ID: {{ currentTask.id }} | 平台: {{ currentTask.tech || 'NGS' }} | 类型: {{ currentTask.sample_type || 'BACTERIA' }}
              </p>
            </div>
          </div>
          <button type="button" class="retry-setup-btn" @click="onStartNew">
            新建配置重试
          </button>
        </div>

        <BioAlertBanner
          tone="error"
          title="诊断错误信息"
          :message="getTaskErrorMessage(currentTask)"
        />

        <div class="failed-log-box">
          <div class="failed-section-label">尾部执行日志</div>
          <pre v-if="consoleLogs.length > 0" class="failed-log-pre">{{ consoleLogs.slice(-12).join('\n') }}</pre>
          <div v-else class="failed-log-empty">
            {{ currentTask.last_step ? `最后阶段: ${currentTask.last_step}` : '暂无尾部终端日志输出' }}
          </div>
        </div>
      </div>
    </template>

    <template #results>
      <AssemblyResults
        v-if="currentTask"
        :task="currentTask"
        :result="resultData"
        @download="downloadFasta(currentTask.id)"
        @open-folder="openFolder(currentTask.id)"
      />
    </template>
  </AnalysisWorkbenchShell>
</template>

<style scoped>
.failed-diagnostic-card {
  background: white;
  border: 1px solid #fecaca;
  border-radius: 12px;
  padding: 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.failed-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.failed-title-group {
  display: flex;
  align-items: center;
  gap: 12px;
}

.failed-icon {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  background: #fee2e2;
  color: #dc2626;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.failed-icon.cancelled,
.failed-icon.aborted {
  background: #f1f5f9;
  color: #64748b;
}

.failed-title-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.failed-task-name {
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
  color: #0f172a;
}

.failed-status-badge {
  font-size: 0.72rem;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 999px;
  background: #fee2e2;
  color: #b91c1c;
}

.failed-status-badge.cancelled,
.failed-status-badge.aborted {
  background: #e2e8f0;
  color: #475569;
}

.failed-meta {
  margin: 4px 0 0;
  font-size: 0.75rem;
  color: #64748b;
}

.retry-setup-btn {
  height: 34px;
  padding: 0 14px;
  border-radius: 7px;
  border: none;
  background: #2563eb;
  color: white;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}

.retry-setup-btn:hover {
  background: #1d4ed8;
}

.failed-error-box {
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 8px;
  padding: 12px 14px;
}

.failed-section-label {
  font-size: 0.74rem;
  font-weight: 700;
  color: #475569;
  margin-bottom: 6px;
}

.failed-error-text {
  margin: 0;
  font-size: 0.84rem;
  color: #991b1b;
  word-break: break-word;
}

.failed-log-box {
  background: #0f172a;
  border-radius: 8px;
  padding: 12px 14px;
}

.failed-log-box .failed-section-label {
  color: #94a3b8;
}

.failed-log-pre {
  margin: 0;
  color: #e2e8f0;
  font-family: 'Consolas', monospace;
  font-size: 0.75rem;
  line-height: 1.5;
  max-height: 200px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.failed-log-empty {
  font-size: 0.78rem;
  color: #94a3b8;
}
</style>
