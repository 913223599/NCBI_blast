<script setup lang="ts">
import { computed, onActivated, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import AnalysisWorkbenchShell from '../../../../components/workbench/AnalysisWorkbenchShell.vue'
import { useWorkflowBusStore, type ArtifactRef } from '../../../../stores/workflowBus'
import { recordSampleAnalysisLink } from '../../../../utils/analysisLinkRecorder'
import { createLogger } from '../../../../utils/logger'
import { notifyUser } from '../../../../utils/notify'
import { usePhageDiscovery } from './composables/usePhageDiscovery'
import type {
  PhageBatchSubmitPayload,
  PhageContigOverlayData,
  PhageScanForm,
  PhageTaskRecord,
} from './types'
import PhageDiscoveryHistory from './components/PhageDiscoveryHistory.vue'
import PhageDiscoveryProgress from './components/PhageDiscoveryProgress.vue'
import PhageDiscoveryQueueCard from './components/PhageDiscoveryQueueCard.vue'
import PhageDiscoveryResults from './components/PhageDiscoveryResults.vue'
import PhageDiscoverySetup from './components/PhageDiscoverySetup.vue'

const logger = createLogger('PhageDiscoveryModule')

const emit = defineEmits<{
  (e: 'open-viewer', payload: { gbkText: string; taskName: string }): void
  (e: 'open-annotation', payload: { fastaText: string; taskName: string; sampleType?: string }): void
  (e: 'open-structure', payload: { taskId: string; taskName: string; regionIndex?: number; sampleId?: string }): void
}>()

const {
  capabilities,
  historyList,
  currentTask,
  currentResult,
  queueStatus,
  consoleLogs,
  errorMsg,
  isCapabilitiesLoading,
  isSubmitting,
  isResultLoading,
  isInspecting,
  isQueued,
  isRunning,
  isQueueBusy,
  inspectedContigs,
  inspectTotalBp,
  loadCapabilities,
  inspectInput,
  saveCustomConfig,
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
  fetchRegionGbk,
  fetchContigOverlay,
  fetchContigOverlayGbk,
  fetchFastaForAnnotation,
} = usePhageDiscovery()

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

const overlayData = ref<PhageContigOverlayData | null>(null)
const isOverlayLoading = ref<boolean>(false)
const overlayCache = new Map<string, PhageContigOverlayData>()
let activeOverlayRequestKey = ''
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
    bus?.consume('phage_discovery')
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
  () => getWorkflowBusSafe()?.pendingByTarget.phage_discovery,
  (pending) => {
    if (pending) {
      handleIncomingHandoffPreview(pending)
    }
  },
  { immediate: true }
)

onActivated(() => {
  const pending = getWorkflowBusSafe()?.peek('phage_discovery')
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
      (task as PhageTaskRecord & { sample_id?: string }).sample_id ||
      taskSampleMap.get(task.task_id) ||
      ''
    if (!sampleId) return
    void recordSampleAnalysisLink({
      sampleId,
      module: 'phage_discovery',
      taskId: task.task_id,
      taskName: task.task_name || task.task_id,
      status: 'completed',
      resultPath:
        task.result_path ||
        currentResult.value.files?.gbk ||
        currentResult.value.files?.fasta ||
        '',
      metadata: {
        summary: currentResult.value.summary || task.summary || {},
      },
    })
  },
  { immediate: true }
)

async function handleSubmitTask(form: PhageScanForm & { sample_id?: string }): Promise<void> {
  const sid = form.sample_id || pendingSampleId.value
  await submitTask(form)
  if (sid && currentTask.value?.task_id) {
    taskSampleMap.set(currentTask.value.task_id, sid)
    pendingSampleId.value = ''
  }
}

async function handleSubmitBatchTasks(payload: PhageBatchSubmitPayload): Promise<void> {
  pendingSampleId.value = ''
  await submitBatchTasks(payload)
}

function handleStartNewTask(): void {
  pendingSampleId.value = ''
  startNewTask()
}

async function loadOverlayForContig(contigId?: string): Promise<void> {
  const taskId = currentTask.value?.task_id
  if (!taskId || currentTask.value?.status !== 'completed') return
  const targetCid =
    contigId ||
    currentResult.value?.contigs?.find((c) => c.hit_count > 0)?.id ||
    currentResult.value?.contigs?.[0]?.id
  if (!targetCid) {
    overlayData.value = null
    return
  }
  const cacheKey = `${taskId}:${targetCid}`
  activeOverlayRequestKey = cacheKey
  const cached = overlayCache.get(cacheKey)
  if (cached) {
    overlayData.value = cached
    return
  }
  isOverlayLoading.value = true
  try {
    const data = await fetchContigOverlay(taskId, targetCid)
    if (overlayCache.size > 16) {
      overlayCache.clear()
    }
    overlayCache.set(cacheKey, data)
    if (activeOverlayRequestKey === cacheKey) {
      overlayData.value = data
    }
  } catch (err) {
    logger.warn('加载 Contig 叠图分片失败:', err)
  } finally {
    if (activeOverlayRequestKey === cacheKey) {
      isOverlayLoading.value = false
    }
  }
}

watch(
  () => currentResult.value?.task_id,
  (tid) => {
    if (!tid) {
      overlayData.value = null
      return
    }
    void loadOverlayForContig()
  }
)

async function handleOpenViewer(regionIndex: number): Promise<void> {
  if (!currentTask.value) return
  try {
    const payload = await fetchRegionGbk(currentTask.value.task_id, regionIndex)
    if (payload.gbkText) {
      emit('open-viewer', payload)
    } else {
      notifyUser('未能获取到该区段的 GenBank 序列文件', 'warning')
    }
  } catch (err) {
    notifyUser(`打开图谱失败: ${String(err)}`, 'error')
  }
}

async function handleOpenOverlayViewer(contigId: string): Promise<void> {
  if (!currentTask.value) return
  try {
    const payload = await fetchContigOverlayGbk(currentTask.value.task_id, contigId)
    if (payload.gbkText) {
      emit('open-viewer', payload)
    } else {
      notifyUser('未能生成全基因组叠图 GenBank 文本', 'warning')
    }
  } catch (err) {
    notifyUser(`打开全基因组叠图失败: ${String(err)}`, 'error')
  }
}

async function handleOpenAnnotation(regionIndex?: number): Promise<void> {
  if (!currentTask.value) return
  try {
    const res = await fetchFastaForAnnotation(currentTask.value.task_id, regionIndex)
    if (res.fastaText) {
      emit('open-annotation', {
        fastaText: res.fastaText,
        taskName: res.taskName,
        sampleType: 'PHAGE',
      })
    } else {
      notifyUser('未检测到可用于注释的 FASTA 序列', 'warning')
    }
  } catch (err) {
    notifyUser(`跳转注释工作台失败: ${String(err)}`, 'error')
  }
}

function handleOpenStructure(regionIndex?: number): void {
  if (!currentTask.value) return
  const baseName = currentTask.value.task_name || currentTask.value.task_id
  emit('open-structure', {
    taskId: currentTask.value.task_id,
    taskName: regionIndex !== undefined ? `${baseName}_Phage_${String(regionIndex).padStart(3, '0')}` : baseName,
    regionIndex,
  })
}
</script>

<template>
  <AnalysisWorkbenchShell
    layout-mode="sticky"
    sidebar-title="前噬菌体扫描历史"
    :sidebar-width="290"
    :queue-count="totalQueueCount"
    :queue-count-text="`${totalQueueCount} 运行/排队`"
    :queue-count-title="`运行中: ${queueStatus.running_count}, 排队中: ${queueStatus.queued_count}`"
    new-button-label="新建"
    workspace-aria-label="前噬菌体发现工作区"
    :error="errorMsg || null"
    :view-state="viewState"
    :state-key="currentTask?.task_id || ''"
    :failed-title="`任务状态: ${currentTask?.status === 'failed' ? '扫描失败' : '已中止'}`"
    :failed-message="currentTask?.error_msg || currentTask?.current_step || ''"
    failed-retry-label="返回新建扫描"
    :is-cancelled="currentTask?.status !== 'failed'"
    @new-task="handleStartNewTask"
    @retry="handleStartNewTask"
  >
    <template #sidebar-icon>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2">
        <circle cx="11" cy="11" r="8" />
        <line x1="21" y1="21" x2="16.65" y2="16.65" />
      </svg>
    </template>

    <template #sidebar>
      <PhageDiscoveryHistory
        :tasks="historyList"
        :active-task-id="currentTask?.task_id"
        @select="selectTask"
        @delete="deleteTask"
      />
    </template>

    <template #setup>
      <PhageDiscoverySetup
        :capabilities="capabilities"
        :is-capabilities-loading="isCapabilitiesLoading"
        :is-inspecting="isInspecting"
        :is-submitting="isSubmitting"
        :is-queue-busy="isQueueBusy"
        :inspected-contigs="inspectedContigs"
        :inspect-total-bp="inspectTotalBp"
        @submit="handleSubmitTask"
        @submit-batch="handleSubmitBatchTasks"
        @inspect="inspectInput"
        @save-config="saveCustomConfig"
        @refresh-capabilities="loadCapabilities"
      />
    </template>

    <template #queued>
      <PhageDiscoveryQueueCard
        v-if="currentTask"
        :task="currentTask"
        :queue-status="queueStatus"
        @cancel="cancelTask(currentTask.task_id)"
        @pause-queue="pauseQueue"
        @resume-queue="resumeQueue"
        @start-new="startNewTask"
      />
    </template>

    <template #running>
      <PhageDiscoveryProgress
        v-if="currentTask"
        :progress="currentTask.progress"
        :current-step="currentTask.current_step"
        :logs="consoleLogs"
        :task-id="currentTask.task_id"
        :status="currentTask.status"
        @cancel="cancelTask(currentTask.task_id)"
        @start-new="startNewTask"
      />
    </template>

    <template #results>
      <PhageDiscoveryResults
        v-if="currentTask"
        :task="currentTask"
        :result="currentResult"
        :is-loading="isResultLoading"
        :overlay-data="overlayData"
        :is-overlay-loading="isOverlayLoading"
        @download="(fmt) => downloadFile(currentTask!.task_id, fmt)"
        @open-folder="openResultsFolder(currentTask!.task_id)"
        @open-viewer="handleOpenViewer"
        @open-overlay-viewer="handleOpenOverlayViewer"
        @open-annotation="handleOpenAnnotation"
        @open-structure="handleOpenStructure"
        @contig-change="loadOverlayForContig"
      />
    </template>
  </AnalysisWorkbenchShell>
</template>
