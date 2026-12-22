<script setup lang="ts">
import { computed, onActivated, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import AnalysisWorkbenchShell from '../../../../components/workbench/AnalysisWorkbenchShell.vue'
import { useAppStore } from '../../../../stores/app'
import { useWorkflowBusStore, type ArtifactRef } from '../../../../stores/workflowBus'
import { recordSampleAnalysisLink } from '../../../../utils/analysisLinkRecorder'
import { usePhageStructure } from './composables/usePhageStructure'
import type {
  StructureBatchRunPayload,
  StructureInitialPayload,
  StructureRunForm,
  StructureTaskHistoryItem,
} from './types'
import StructureHistory from './components/StructureHistory.vue'
import StructureProgress from './components/StructureProgress.vue'
import StructureQueueCard from './components/StructureQueueCard.vue'
import StructureResults from './components/StructureResults.vue'
import StructureSetup from './components/StructureSetup.vue'

const props = defineProps<{
  initialPayload?: StructureInitialPayload | null
}>()

const emit = defineEmits<{
  (e: 'open-viewer', payload: { gbkText: string; taskName: string }): void
}>()

const appStore = useAppStore()

const {
  capabilities,
  linkedSources,
  historyList,
  currentTask,
  currentResult,
  queueStatus,
  consoleLogs,
  errorMsg,
  isCapabilitiesLoading,
  isSourcesLoading,
  isInspecting,
  isSubmitting,
  isResultLoading,
  isQueued,
  isRunning,
  isQueueBusy,
  inspectedContigs,
  inspectTotalBp,
  loadLinkedSources,
  inspectInput,
  submitTask,
  submitBatchTasks,
  selectTask,
  startNewTask,
  cancelTask,
  pauseQueue,
  resumeQueue,
  deleteTask,
  downloadFile,
  openResultsFolder,
  fetchGbkForViewer,
} = usePhageStructure()

const viewState = computed(() => {
  if (!currentTask.value) return 'setup'
  if (isQueued.value) return 'queued'
  if (isRunning.value) return 'running'
  if (currentTask.value.status === 'completed') return 'results'
  return 'failed'
})

const totalQueueCount = computed(
  () => queueStatus.value.running_count + queueStatus.value.queued_count
)

const pendingSampleId = ref<string>('')
const pendingTargetTaskId = ref<string>('')
const taskSampleMap = new Map<string, string>()

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function handleIncomingHandoffPreview(pending: ArtifactRef): void {
  const sid = pending.sampleId || pending.sampleIds?.[0] || ''
  if (sid) {
    pendingSampleId.value = sid
  }
  if (pending.sourceModule === 'strain' && pending.metadata?.linkId && pending.sourceTaskId) {
    const bus = getWorkflowBusSafe()
    bus?.consume('phage_structure')
    const found = historyList.value.find((t) => t.task_id === pending.sourceTaskId)
    if (found) {
      pendingTargetTaskId.value = ''
      void selectTask(found)
    } else {
      pendingTargetTaskId.value = pending.sourceTaskId
    }
    return
  }
  if (currentTask.value !== null) {
    startNewTask()
  }
}

watch(
  () => historyList.value,
  (list) => {
    if (!pendingTargetTaskId.value) return
    const found = list.find((t) => t.task_id === pendingTargetTaskId.value)
    if (found) {
      pendingTargetTaskId.value = ''
      void selectTask(found)
    }
  }
)

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.phage_structure,
  (pending) => {
    if (pending) {
      handleIncomingHandoffPreview(pending)
    }
  },
  { immediate: true }
)

onActivated(() => {
  const pending = getWorkflowBusSafe()?.peek('phage_structure')
  if (pending) {
    handleIncomingHandoffPreview(pending)
  }
})

watch(
  [
    () => viewState.value,
    () => currentTask.value?.task_id,
    () => currentTask.value?.status,
    () => currentResult.value?.task_id,
  ],
  ([state]) => {
    if (state !== 'results' || !currentTask.value || currentTask.value.status !== 'completed') {
      return
    }
    const task = currentTask.value
    if (!currentResult.value || currentResult.value.task_id !== task.task_id) {
      return
    }
    const sampleId =
      (task as StructureTaskHistoryItem & { sample_id?: string }).sample_id ||
      taskSampleMap.get(task.task_id) ||
      ''
    if (!sampleId) return
    void recordSampleAnalysisLink({
      sampleId,
      module: 'phage_structure',
      taskId: task.task_id,
      taskName: task.task_name || task.task_id,
      status: 'completed',
      resultPath:
        currentResult.value.files?.json ||
        currentResult.value.files?.gbk ||
        task.files?.json ||
        '',
      metadata: {
        summary: currentResult.value.summary || task.summary || {},
      },
    })
  },
  { immediate: true }
)

async function handleSubmitTask(form: StructureRunForm & { sample_id?: string }): Promise<void> {
  const sid = form.sample_id || pendingSampleId.value
  await submitTask(form)
  if (sid && currentTask.value?.task_id) {
    taskSampleMap.set(currentTask.value.task_id, sid)
    pendingSampleId.value = ''
  }
}

async function handleSubmitBatch(payload: StructureBatchRunPayload & { sample_id?: string }): Promise<void> {
  const sid = payload.sample_id || pendingSampleId.value
  await submitBatchTasks(payload)
  if (sid && currentTask.value?.task_id) {
    taskSampleMap.set(currentTask.value.task_id, sid)
    pendingSampleId.value = ''
  }
}

function handleStartNewTask(): void {
  pendingSampleId.value = ''
  startNewTask()
}

function handleSelectTaskById(taskId: string): void {
  const found = historyList.value.find((t) => t.task_id === taskId)
  if (found) {
    void selectTask(found)
  }
}

watch(
  () => props.initialPayload,
  (val) => {
    if (val && val.taskId) {
      if (val.sampleId) {
        pendingSampleId.value = val.sampleId
      }
      startNewTask()
      void loadLinkedSources()
    }
  },
  { immediate: true }
)

async function handleOpenViewer(): Promise<void> {
  if (!currentTask.value) return
  try {
    const payload = await fetchGbkForViewer(currentTask.value.task_id)
    if (payload.gbkText) {
      emit('open-viewer', payload)
    } else {
      appStore.showNotification('该任务不包含核酸序列，无法在序列图谱查看', 'warning')
    }
  } catch (err) {
    appStore.showNotification(`打开基因组图谱失败: ${String(err)}`, 'error')
  }
}
</script>

<template>
  <AnalysisWorkbenchShell
    layout-mode="sticky"
    compact
    sidebar-title="结构与尾型记录"
    :sidebar-width="276"
    :queue-count="totalQueueCount"
    :queue-count-text="`${totalQueueCount} 队列中`"
    :queue-count-title="`运行中: ${queueStatus.running_count}, 排队中: ${queueStatus.queued_count}`"
    new-button-label="新建"
    new-button-title="新建单条或批量预测任务"
    workspace-aria-label="噬菌体结构预测工作区"
    :error="errorMsg || null"
    :view-state="viewState"
    :state-key="currentTask?.task_id || ''"
    :failed-title="`任务状态: ${currentTask?.status === 'failed' ? '执行失败' : '已取消'}`"
    :failed-message="currentTask?.error_msg || currentTask?.current_step || ''"
    failed-retry-label="返回重新配置"
    :is-cancelled="currentTask?.status !== 'failed'"
    @new-task="handleStartNewTask"
    @retry="handleStartNewTask"
  >
    <template #sidebar-icon>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2">
        <polygon points="12 2 19 6 19 13 12 17 5 13 5 6" />
        <line x1="12" y1="17" x2="12" y2="22" />
        <line x1="8" y1="22" x2="16" y2="22" />
      </svg>
    </template>

    <template #sidebar-extra>
      <div
        v-if="queueStatus.running_count > 0 && queueStatus.running_tasks?.[0]"
        class="queue-live-strip"
        role="button"
        tabindex="0"
        @click="handleSelectTaskById(queueStatus.running_tasks[0].task_id)"
        @keydown.enter.space.prevent="handleSelectTaskById(queueStatus.running_tasks[0].task_id)"
      >
        <span class="ql-dot"></span>
        <span class="ql-txt" :title="queueStatus.running_tasks[0].task_name">
          运行中: {{ queueStatus.running_tasks[0].task_name }}
        </span>
        <span v-if="queueStatus.queued_count > 0" class="ql-wait">+{{ queueStatus.queued_count }}</span>
      </div>
    </template>

    <template #sidebar>
      <StructureHistory
        :tasks="historyList"
        :active-task-id="currentTask?.task_id"
        @select="selectTask"
        @delete="deleteTask"
      />
    </template>

    <template #setup>
      <StructureSetup
        :capabilities="capabilities"
        :linked-sources="linkedSources"
        :is-capabilities-loading="isCapabilitiesLoading"
        :is-sources-loading="isSourcesLoading"
        :is-inspecting="isInspecting"
        :is-submitting="isSubmitting"
        :is-queue-busy="isQueueBusy"
        :inspected-contigs="inspectedContigs"
        :inspect-total-bp="inspectTotalBp"
        :initial-payload="initialPayload"
        @submit="handleSubmitTask"
        @submit-batch="handleSubmitBatch"
        @inspect="inspectInput"
        @refresh-sources="loadLinkedSources"
      />
    </template>

    <template #queued>
      <StructureQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.task_id)"
        @pause-queue="pauseQueue"
        @resume-queue="resumeQueue"
        @start-new="startNewTask"
        @view-task="handleSelectTaskById"
      />
    </template>

    <template #running>
      <StructureProgress
        v-if="currentTask"
        :progress="currentTask.progress"
        :current-step="currentTask.current_step"
        :logs="consoleLogs"
        :task-id="currentTask.task_id"
        @cancel="cancelTask(currentTask.task_id)"
        @start-new="startNewTask"
      />
    </template>

    <template #results>
      <StructureResults
        v-if="currentTask"
        :task="currentTask"
        :result="currentResult"
        :is-loading="isResultLoading"
        @download="(ft) => downloadFile(currentTask!.task_id, ft)"
        @open-folder="openResultsFolder(currentTask!.task_id)"
        @open-viewer="handleOpenViewer"
      />
    </template>
  </AnalysisWorkbenchShell>
</template>

<style scoped>
.queue-live-strip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 9px;
  margin-bottom: 10px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  cursor: pointer;
  font-size: 0.76rem;
  color: #1e40af;
}

.queue-live-strip:hover {
  background: #dbeafe;
}

.ql-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: #2563eb;
  flex-shrink: 0;
}

.ql-txt {
  flex: 1;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ql-wait {
  font-size: 0.72rem;
  font-weight: 700;
  background: #fef3c7;
  color: #b45309;
  padding: 1px 6px;
  border-radius: 999px;
  flex-shrink: 0;
}
</style>
