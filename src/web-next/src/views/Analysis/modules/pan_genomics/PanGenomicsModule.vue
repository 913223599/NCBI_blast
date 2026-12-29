<script setup lang="ts">
/**
 * PanGenomicsModule.vue - 问题驱动的比较基因组学工作台 (Comparative Genomics Workspace)
 * 围绕 4 大核心科学问题展开的证据链系统：
 * Q1: Population Landscape (整体进化如何分群？进化与功能是否解耦？)
 * Q2: Clonal De-redundancy (基因组去冗余与鸡尾酒代表株优选)
 * Q3: Genome Architecture (差异发生在基因组什么空间位置与构型？)
 * Q4: Biological Interpretation (对宿主识别、裂解与安全性意味着什么？)
 */
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../../../bridge'
import { downloadFileFromUrl } from '../../../../utils/fileDownloader'
import { shouldSubmitOnEnter } from '../../../../utils/ime'
import BatchSampleSelector, { type BatchSampleItem } from './components/BatchSampleSelector.vue'
import PanGenomicsHistoryPanel from './components/PanGenomicsHistoryPanel.vue'
import SendToMenu from '../../../../components/common/SendToMenu.vue'
import { useAppStore } from '../../../../stores/app'
import { useWorkflowBusStore, type ArtifactInput } from '../../../../stores/workflowBus'
import { recordSampleAnalysisLink } from '../../../../utils/analysisLinkRecorder'
import { formatDisplayTime } from '../annotation/utils/historySorting'
import { usePanGenomicsHistory } from './composables/usePanGenomicsHistory'

import WorkspacePopulationLandscape from './components/WorkspacePopulationLandscape.vue'
import WorkspaceCocktailDeRedundancy from './components/WorkspaceCocktailDeRedundancy.vue'
import WorkspaceGenomeArchitecture from './components/WorkspaceGenomeArchitecture.vue'
import WorkspaceBiologicalInterpretation from './components/WorkspaceBiologicalInterpretation.vue'
import type {
  OrthologCluster,
  PanGenomicsAnalysisResult,
  PanGenomicsHistoryItem,
  PanGenomicsSampleApiItem,
  PhageLifestyleEntry,
} from './types'
import { resolveSafetyStatus } from './utils/lifestyleDisplay'
import { createLogger } from '../../../../utils/logger'

const logger = createLogger('PanGenomicsModule')
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

const availableSamples = ref<BatchSampleItem[]>([])
const selectedSamples = ref<BatchSampleItem[]>([])
const isLoadingSamples = ref(false)
const isRunning = ref(false)
const errorMessage = ref<string | null>(null)
const isSamplePanelCollapsed = ref(false)
const pendingBusSampleIds = ref<string[]>([])
const trackedStrainSampleIds = ref<string[]>([])

const taskNameInput = ref('')
const identityThreshold = ref<number>(0.5)
const activeWorkspace = ref<string>('population')

// 计算分析结果与全局对比聚焦对
const analysisResult = ref<PanGenomicsAnalysisResult | null>(null)
const selectedPair = ref<[string, string] | null>(null)

function applyLoadedResult(data: PanGenomicsAnalysisResult): void {
  analysisResult.value = data
  const ids = Object.keys(data.sample_names || {})
  const id0 = ids[0]
  const id1 = ids[1]
  selectedPair.value = id0 && id1 ? [id0, id1] : null
  isSamplePanelCollapsed.value = true
}

const {
  historyTasks,
  activeTaskId,
  activeHistoryItem,
  latestCompletedTask,
  isHistoryLoading,
  isResultLoading,
  loadingTaskId,
  liveProgress,
  liveStep,
  isHistoryCollapsed,
  setHistoryCollapsed,
  toggleHistoryCollapsed,
  invalidatePendingResult,
  fetchHistory,
  loadResultByTaskId,
  selectHistoryTask,
  renameHistoryTask,
  deleteHistoryTask,
  cancelHistoryTask,
} = usePanGenomicsHistory({
  onResultLoaded: (result) => {
    applyLoadedResult(result)
  },
  onError: (msg) => {
    errorMessage.value = msg
  },
})

const activeRecordBanner = computed(() => {
  if (!analysisResult.value) return null
  const item = activeHistoryItem.value
  const name = item?.task_name || analysisResult.value.task_id || '当前分析结果'
  const createdAt = item?.created_at || analysisResult.value.created_at || ''
  const sampleCount = item?.sample_count || Object.keys(analysisResult.value.sample_names || {}).length
  const threshold =
    typeof item?.params?.identity_threshold === 'number'
      ? Math.round(item.params.identity_threshold * 100)
      : Math.round(identityThreshold.value * 100)
  return {
    name,
    createdAt,
    sampleCount,
    threshold,
    historyItem: item,
  }
})

// 选中样本对时的快捷统计计算 (严格区分 Genome / Function / Receptor 三种分化)
const pairSummary = computed(() => {
  if (!selectedPair.value || !analysisResult.value) return null
  const [s1, s2] = selectedPair.value
  const name1 = analysisResult.value.sample_names?.[s1] || s1
  const name2 = analysisResult.value.sample_names?.[s2] || s2

  const ani = analysisResult.value.ani_matrix?.[s1]?.[s2] ?? 0
  const tailRaw = analysisResult.value.tail_identity_matrix?.[s1]?.[s2]
  const hasTailScore = typeof tailRaw === 'number' && Number.isFinite(tailRaw)
  const tailSim = hasTailScore ? tailRaw : 0
  const tailDiff = 100 - tailSim

  let genomeDivergence = '高度相似'
  if (ani < 70) genomeDivergence = '显著分化'
  else if (ani < 90) genomeDivergence = '中度分化'

  let functionDivergence = '功能高度保守'
  if (analysisResult.value.clusters?.length) {
    let shared = 0
    let union = 0
    analysisResult.value.clusters.forEach((c: OrthologCluster) => {
      const has1 = !!c.presence_map?.[s1]
      const has2 = !!c.presence_map?.[s2]
      if (has1 && has2) shared++
      if (has1 || has2) union++
    })
    const jaccard = union > 0 ? (shared / union) * 100 : 100
    if (jaccard < 70) functionDivergence = `功能分化 (${jaccard.toFixed(0)}%)`
    else functionDivergence = `功能保守 (${jaccard.toFixed(0)}%)`
  }

  let receptorDivergence = '完全一致'
  let receptorClass = ''
  if (!hasTailScore) {
    receptorDivergence = '待确认 (未检出可比对 RBP)'
    receptorClass = ''
  } else if (tailDiff >= 50) {
    receptorDivergence = '正交 / 显著分化'
    receptorClass = 'c-amber'
  } else if (tailDiff >= 20) {
    receptorDivergence = '受体突变分化'
    receptorClass = 'c-amber'
  }

  const life1 = analysisResult.value.lifestyles?.find((l: PhageLifestyleEntry) => l.sample_id === s1)
  const life2 = analysisResult.value.lifestyles?.find((l: PhageLifestyleEntry) => l.sample_id === s2)
  const st1 = resolveSafetyStatus(life1, analysisResult.value.arms_race_matrix?.[s1])
  const st2 = resolveSafetyStatus(life2, analysisResult.value.arms_race_matrix?.[s2])
  let safetyStatus = '安全兼容 (专性烈性)'
  if (st1 === 'risk' || st2 === 'risk') {
    safetyStatus = '含溶原或毒力/耐药风险'
  } else if (st1 === 'caution' || st2 === 'caution') {
    safetyStatus = '含待核查/序列不全标记'
  }

  return {
    s1,
    s2,
    name1,
    name2,
    ani: ani.toFixed(1),
    genomeDivergence,
    functionDivergence,
    receptorDivergence,
    receptorClass,
    tailIdent: hasTailScore ? `${tailSim.toFixed(0)}%` : '未检出',
    safetyStatus,
  }
})

// 加载系统内可用样本
async function loadAvailableSamples() {
  isLoadingSamples.value = true
  errorMessage.value = null
  try {
    const bridge = getBridge()
    const res = await bridge.get_pan_genomics_samples()
    if (res?.success && Array.isArray(res.data)) {
      availableSamples.value = (res.data as PanGenomicsSampleApiItem[]).map((item) => ({
        sample_id: item.sample_id,
        sample_name: item.sample_name,
        source_type: 'task',
        task_id: item.sample_id,
        cds_count: item.cds_count,
        annotated_count: item.annotated_count,
        sample_type: item.sample_type || 'PHAGE',
      }))

      if (pendingBusSampleIds.value.length > 0) {
        applyPendingBusSelection()
      } else if (selectedSamples.value.length === 0 && availableSamples.value.length >= 2) {
        selectedSamples.value = availableSamples.value.slice(0, 5)
      }
    }
  } catch (err: unknown) {
    logger.error('加载样本列表失败:', err)
  } finally {
    isLoadingSamples.value = false
  }
}

// 导入外部文件
async function handleImportExternal() {
  try {
    const bridge = getBridge()
    const paths = bridge.request_file_load
      ? await bridge.request_file_load('annotation', true)
      : (await bridge.show_open_dialog?.({ fileType: 'annotation', multiple: true }))?.filePaths

    if (paths && paths.length > 0) {
      for (const fp of paths) {
        const fname = fp.split(/[\\/]/).pop() || 'External_Sample'
        const ext = fname.split('.').pop()?.toLowerCase() || 'gbk'
        const newSample: BatchSampleItem = {
          sample_id: `EXT_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
          sample_name: fname.replace(/\.[^/.]+$/, ''),
          source_type: 'external_file',
          file_path: fp,
          file_type: ext,
          sample_type: 'EXTERNAL',
        }
        availableSamples.value.unshift(newSample)
        selectedSamples.value.push(newSample)
      }
    }
  } catch (err: unknown) {
    logger.error('导入外部文件失败:', err)
  }
}

function handleTaskNameKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) {
    return
  }
  event.preventDefault()
}

// 提交分析
async function handleRunPanGenomics() {
  if (selectedSamples.value.length < 2) {
    errorMessage.value = '请至少选择 2 个样本进行比较基因组学分析'
    return
  }

  invalidatePendingResult()
  isRunning.value = true
  liveProgress.value = 5
  liveStep.value = '正在提交比较基因组学分析任务...'
  errorMessage.value = null
  analysisResult.value = null
  selectedPair.value = null

  try {
    const bridge = getBridge()
    const customName = taskNameInput.value.trim()
    const payload = {
      samples: selectedSamples.value.map((s) => ({
        sample_id: s.sample_id,
        sample_name: s.sample_name,
        source_type: s.source_type,
        task_id: s.task_id,
        file_path: s.file_path,
        file_type: s.file_type,
      })),
      identity_threshold: identityThreshold.value,
      coverage_threshold: 0.5,
      task_name: customName || undefined,
    }

    const res = await bridge.run_pan_genomics(payload)
    if (res?.success && res.data) {
      applyLoadedResult(res.data)
      activeTaskId.value = res.data.task_id || ''
      taskNameInput.value = ''
      const ids = Object.keys(res.data.sample_names || {})

      if (res.data.task_id && trackedStrainSampleIds.value.length > 0) {
        for (const sid of trackedStrainSampleIds.value) {
          void recordSampleAnalysisLink({
            sampleId: sid,
            module: 'pan_genomics',
            taskId: res.data.task_id,
            taskName: customName || `Pan-Genomics (${ids.length || trackedStrainSampleIds.value.length})`,
            status: 'completed',
            metadata: {
              summary: {
                core_count: res.data.core_count,
                accessory_count: res.data.accessory_count,
                singleton_count: res.data.singleton_count,
              },
            },
          })
        }
      }
      await fetchHistory()
      appStore.showNotification('比较基因组学分析完成，结果已保存至历史记录', 'success')
    } else {
      errorMessage.value = res?.message || '计算引擎未返回有效分析数据'
      void fetchHistory()
    }
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err)
    errorMessage.value = `分析计算异常: ${msg}`
    void fetchHistory()
  } finally {
    isRunning.value = false
  }
}

function handleStartNewAnalysis(): void {
  invalidatePendingResult()
  activeTaskId.value = ''
  analysisResult.value = null
  selectedPair.value = null
  errorMessage.value = null
  isSamplePanelCollapsed.value = false
}

function handleReuseHistoryConfig(item: PanGenomicsHistoryItem): void {
  const params = item.params
  if (typeof params?.identity_threshold === 'number' && Number.isFinite(params.identity_threshold)) {
    identityThreshold.value = params.identity_threshold
  }
  const paramSamples = params?.samples || []
  if (paramSamples.length > 0) {
    const restored: BatchSampleItem[] = []
    for (const ps of paramSamples) {
      const existing = availableSamples.value.find(
        (s) =>
          s.sample_id === ps.sample_id ||
          (ps.task_id && s.task_id === ps.task_id) ||
          (ps.file_path && s.file_path === ps.file_path)
      )
      if (existing) {
        restored.push(existing)
      } else {
        const synthesized: BatchSampleItem = {
          sample_id: ps.sample_id,
          sample_name: ps.sample_name || ps.sample_id,
          source_type: ps.source_type || 'external_file',
          task_id: ps.task_id ?? undefined,
          file_path: ps.file_path ?? undefined,
          file_type: ps.file_type ?? undefined,
          sample_type: ps.source_type === 'external_file' ? 'EXTERNAL' : 'PHAGE',
        }
        availableSamples.value.unshift(synthesized)
        restored.push(synthesized)
      }
    }
    selectedSamples.value = restored
  }
  isSamplePanelCollapsed.value = false
  errorMessage.value = null
  appStore.showNotification(`已载入历史配置（${paramSamples.length} 株样本），可调整后重新分析`, 'info')
}

async function handleDeleteHistory(item: PanGenomicsHistoryItem): Promise<void> {
  await deleteHistoryTask(item, () => {
    analysisResult.value = null
    selectedPair.value = null
    isSamplePanelCollapsed.value = false
  })
}

async function handleOpenLatestHistory(): Promise<void> {
  if (!latestCompletedTask.value) return
  await loadResultByTaskId(latestCompletedTask.value.task_id)
}

function handleSelectPair(pair: [string, string]) {
  selectedPair.value = pair
}

function handleSelectSample(sampleId: string) {
  if (selectedPair.value && selectedPair.value[0]) {
    selectedPair.value = [selectedPair.value[0], sampleId]
  } else {
    const ids = Object.keys(analysisResult.value?.sample_names || {})
    const other = ids.find((id) => id !== sampleId) || ids[0] || sampleId
    selectedPair.value = [sampleId, other]
  }
}

function handleSelectDefaultPair() {
  const ids = Object.keys(analysisResult.value?.sample_names || {})
  if (ids.length >= 2 && ids[0] && ids[1]) {
    selectedPair.value = [ids[0], ids[1]]
  }
}

function handleCyclePair() {
  const ids = Object.keys(analysisResult.value?.sample_names || {})
  if (ids.length < 2) return
  if (!selectedPair.value) {
    handleSelectDefaultPair()
    return
  }
  const [s1, s2] = selectedPair.value
  const idx1 = ids.indexOf(s1)
  const idx2 = ids.indexOf(s2)
  const nextIdx2 = (idx2 + 1) % ids.length
  if (nextIdx2 !== idx1 && ids[nextIdx2]) {
    selectedPair.value = [s1, ids[nextIdx2]!]
  } else {
    const nextIdx1 = (idx1 + 1) % ids.length
    const other = ids[(nextIdx1 + 1) % ids.length] || ids[0]!
    selectedPair.value = [ids[nextIdx1]!, other]
  }
}

async function handleExportCsv() {
  if (!analysisResult.value?.task_id) return
  const taskId = analysisResult.value.task_id
  const downloadUrl = `/api/analysis/pan_genomics/${taskId}/export/csv`
  await downloadFileFromUrl(downloadUrl, `pan_genomics_matrix_${taskId}.csv`)
}

function applyPendingBusSelection(): void {
  if (!pendingBusSampleIds.value.length || !availableSamples.value.length) return
  const idSet = new Set(pendingBusSampleIds.value)
  const matched = availableSamples.value.filter(
    (s) => idSet.has(s.sample_id) || (s.task_id ? idSet.has(s.task_id) : false) || idSet.has(s.sample_name)
  )
  if (matched.length > 0) {
    selectedSamples.value = matched
    pendingBusSampleIds.value = []
  }
}

function consumeWorkflowPayload(): void {
  const artifact = workflowBus.consume('pan_genomics')
  if (!artifact) return

  if (artifact.sourceModule === 'strain' && artifact.metadata?.linkId && artifact.sourceTaskId) {
    void loadResultByTaskId(artifact.sourceTaskId)
    return
  }

  isSamplePanelCollapsed.value = false
  if (artifact.sampleIds && artifact.sampleIds.length > 0) {
    pendingBusSampleIds.value = [...artifact.sampleIds]
    trackedStrainSampleIds.value = artifact.sampleIds.filter(
      (sid) => Boolean(sid) && !sid.startsWith('ext:') && !sid.startsWith('WF_') && !sid.startsWith('EXT_')
    )
    applyPendingBusSelection()
    appStore.showNotification(`已接收上游工作流样本集 (${artifact.sampleIds.length} 株)`, 'info')
  }
  if (artifact.sampleId && !artifact.sampleId.startsWith('ext:')) {
    const merged = new Set([...trackedStrainSampleIds.value, artifact.sampleId])
    trackedStrainSampleIds.value = Array.from(merged)
  }

  const incomingPath = artifact.gbkPath || artifact.filePath || artifact.fastaPath
  if (incomingPath) {
    const fname = incomingPath.split(/[\\/]/).pop() || 'Upstream_Sample.gbk'
    const ext = fname.split('.').pop()?.toLowerCase() || 'gbk'
    const exists = availableSamples.value.some((s) => s.file_path === incomingPath)
    if (!exists) {
      const newSample: BatchSampleItem = {
        sample_id: `WF_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        sample_name: artifact.label || fname.replace(/\.[^/.]+$/, ''),
        source_type: 'external_file',
        file_path: incomingPath,
        file_type: ext,
        sample_type: 'EXTERNAL',
      }
      availableSamples.value.unshift(newSample)
      selectedSamples.value = [...selectedSamples.value, newSample]
    }
    appStore.showNotification(`已接收上游文件: ${fname}`, 'info')
  }
}

const sendToArtifact = computed<ArtifactInput>(() => {
  const res = analysisResult.value
  const ids = Object.keys(res?.sample_names || {})
  const selectedById = new Map(selectedSamples.value.map((s) => [s.sample_id, s]))
  const genomes = ids.map((sid) => {
    const matched = selectedById.get(sid)
    const label = res?.sample_names?.[sid] || matched?.sample_name || sid
    if (matched?.source_type === 'external_file' && matched.file_path) {
      return {
        source_kind: 'file',
        source_id: matched.file_path,
        label,
        file_path: matched.file_path,
      }
    }
    return {
      source_kind: 'annotation',
      source_id: matched?.task_id || sid,
      label,
    }
  })
  return {
    kind: 'sample_ids',
    label: `泛基因组样本集 (${ids.length} 株)`,
    sourceModule: 'pan_genomics',
    sourceTaskId: res?.task_id,
    sampleIds: ids,
    metadata: {
      selectedPair: selectedPair.value,
      sampleNames: res?.sample_names,
      genomes,
    },
  }
})

watch(
  () => Boolean(analysisResult.value),
  (hasRes) => {
    if (hasRes) {
      isSamplePanelCollapsed.value = true
    }
  }
)

watch(
  () => workflowBus.pendingByTarget.pan_genomics,
  (pending) => {
    if (pending) {
      consumeWorkflowPayload()
    }
  }
)

onMounted(() => {
  consumeWorkflowPayload()
  void loadAvailableSamples()
})

onActivated(() => {
  consumeWorkflowPayload()
})
</script>

<template>
  <div class="pan-workbench-layout">
    <PanGenomicsHistoryPanel
      v-show="!isHistoryCollapsed"
      :tasks="historyTasks"
      :active-task-id="activeTaskId"
      :is-loading="isHistoryLoading"
      :loading-task-id="loadingTaskId"
      @select="selectHistoryTask"
      @rename="renameHistoryTask"
      @reuse-config="handleReuseHistoryConfig"
      @delete="handleDeleteHistory"
      @cancel="cancelHistoryTask"
      @refresh="fetchHistory()"
      @new-analysis="handleStartNewAnalysis"
      @collapse="setHistoryCollapsed(true)"
    />

    <div class="comparative-genomics-workspace">
      <!-- 顶部样本挑选与控制台 -->
      <div class="control-panel-card">
        <div class="panel-top-row">
          <div class="panel-title-area">
            <div class="main-title">比较基因组学分析工作区 (Comparative Genomics Workspace)</div>
            <div class="main-subtitle">
              流程：群体聚类分群 -> 去冗余筛选 -> 基因组共线性 -> 生物学特性评估。
            </div>
          </div>
          <div class="panel-collapse-actions">
            <button
              type="button"
              class="btn-toggle-sample-panel"
              data-testid="pan-toggle-history-btn"
              :aria-expanded="!isHistoryCollapsed"
              @click="toggleHistoryCollapsed"
            >
              {{ isHistoryCollapsed ? `历史记录 (${historyTasks.length})` : '收起历史' }}
            </button>
            <span v-if="isSamplePanelCollapsed" class="collapsed-summary-chip">
              已选 {{ selectedSamples.length }} 株 · 阈值 {{ Math.round(identityThreshold * 100) }}%
            </span>
            <button
              type="button"
              class="btn-toggle-sample-panel"
              data-testid="pan-toggle-samples-btn"
              :aria-expanded="!isSamplePanelCollapsed"
              @click="isSamplePanelCollapsed = !isSamplePanelCollapsed"
            >
              {{ isSamplePanelCollapsed ? '展开样本配置' : '收起样本配置' }}
            </button>
          </div>
        </div>

        <!-- 高通量样本选择工作台 -->
        <div v-show="!isSamplePanelCollapsed" data-testid="pan-sample-selector-wrap">
          <div class="task-name-row">
            <label for="pan-task-name-input" class="task-name-label">分析名称</label>
            <input
              id="pan-task-name-input"
              v-model="taskNameInput"
              type="text"
              maxlength="120"
              class="task-name-input"
              data-testid="pan-task-name-input"
              placeholder="可选，留空自动按所选样本命名"
              @keydown="handleTaskNameKeydown"
            />
          </div>

          <BatchSampleSelector
            v-model="selectedSamples"
            :available-samples="availableSamples"
            v-model:identity-threshold="identityThreshold"
            :is-running="isRunning"
            run-button-text="开始比较基因组学分析"
            :min-selection="2"
            @import="handleImportExternal"
            @run="handleRunPanGenomics"
          />
        </div>

        <!-- 报错提示 -->
        <div class="error-banner" v-if="errorMessage">
          {{ errorMessage }}
        </div>
      </div>

      <!-- 当前查阅的历史记录元信息条 -->
      <div
        v-if="activeRecordBanner"
        class="active-record-banner"
        data-testid="pan-active-record-banner"
      >
        <div class="record-banner-left">
          <span class="record-banner-tag">已保存结果</span>
          <strong class="record-banner-name">{{ activeRecordBanner.name }}</strong>
          <span class="record-banner-meta">
            {{ activeRecordBanner.sampleCount }} 株 · 阈值 {{ activeRecordBanner.threshold }}%
            <template v-if="activeRecordBanner.createdAt">
              · {{ formatDisplayTime(activeRecordBanner.createdAt) }}
            </template>
          </span>
        </div>
        <div class="record-banner-actions">
          <button
            v-if="activeRecordBanner.historyItem"
            type="button"
            class="btn-record-action"
            @click="renameHistoryTask(activeRecordBanner.historyItem)"
          >
            重命名
          </button>
          <button
            type="button"
            class="btn-record-action"
            @click="handleStartNewAnalysis"
          >
            新建分析
          </button>
        </div>
      </div>

      <!-- 全局持久化对比上下文提示条 (Persistent Comparison Context - 第二导航层) -->
      <div class="persistent-context-bar state-inactive" v-if="analysisResult && !pairSummary">
        <div class="context-left">
          <span class="context-tag tag-gray">未选定对比配对</span>
          <span class="context-tip-main">
            未选定对比样本。在下方视图（Q1 群体演化、Q2 去冗余、Q3 空间共线性、Q4 生物学评估）中点击任意样本，即可在各工作区联动对比。
          </span>
        </div>
        <div class="context-right">
          <button type="button" class="btn-quick-pair" @click="handleSelectDefaultPair">快速选择默认样本对</button>
        </div>
      </div>

      <div class="persistent-context-bar state-active" v-else-if="analysisResult && pairSummary">
        <div class="context-left">
          <span class="context-tag tag-blue">当前聚焦对比</span>
          <div class="context-pair-names">
            <strong>{{ pairSummary.name1 }}</strong>
            <span class="context-vs">vs</span>
            <strong>{{ pairSummary.name2 }}</strong>
          </div>
          <div class="context-metrics">
            <span class="c-metric"><strong>全基因组相似度:</strong> {{ pairSummary.genomeDivergence }} (ANI {{ pairSummary.ani }}%)</span>
            <span class="c-metric"><strong>同源基因谱:</strong> {{ pairSummary.functionDivergence }}</span>
            <span class="c-metric" :class="pairSummary.receptorClass"><strong>受体识别区:</strong> {{ pairSummary.receptorDivergence }} (尾丝相似度 {{ pairSummary.tailIdent }})</span>
            <span class="c-metric c-green"><strong>安全性:</strong> {{ pairSummary.safetyStatus }}</span>
          </div>
        </div>
        <div class="context-right">
          <button type="button" class="btn-cycle-pair" @click="handleCyclePair" title="轮换至下一对样本">切换对比对</button>
          <button type="button" class="btn-clear-pair" @click="selectedPair = null">清除聚焦</button>
        </div>
      </div>

      <!-- 分析结果工作区 -->
      <div class="results-workspace" v-if="analysisResult">
        <div class="workspaces-nav-bar">
          <div class="workspaces-list">
            <button
              type="button"
              :class="['ws-tab-btn', { active: activeWorkspace === 'population' }]"
              @click="activeWorkspace = 'population'"
            >
              <span class="step-num">Q1</span>
              <span class="ws-name">群体演化与同源矩阵 (Population)</span>
            </button>
            <button
              type="button"
              :class="['ws-tab-btn', { active: activeWorkspace === 'pangenome' }]"
              @click="activeWorkspace = 'pangenome'"
            >
              <span class="step-num">Q2</span>
              <span class="ws-name">基因组去冗余与代表株优选 (De-redundancy)</span>
            </button>
            <button
              type="button"
              :class="['ws-tab-btn', { active: activeWorkspace === 'genome' }]"
              @click="activeWorkspace = 'genome'"
            >
              <span class="step-num">Q3</span>
              <span class="ws-name">基因组空间共线性 (Synteny)</span>
            </button>
            <button
              type="button"
              :class="['ws-tab-btn', { active: activeWorkspace === 'biological' }]"
              @click="activeWorkspace = 'biological'"
            >
              <span class="step-num">Q4</span>
              <span class="ws-name">生物学特性与综合评估 (Interpretation)</span>
            </button>
          </div>

          <div class="nav-right-actions">
            <SendToMenu
              :artifact="sendToArtifact"
              :targets="['phylo', 'studio_synteny', 'studio_gene_network']"
              compact
            />
            <button type="button" class="btn-export-csv" @click="handleExportCsv">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="7 10 12 15 17 10" />
                <line x1="12" y1="15" x2="12" y2="3" />
              </svg>
              导出同源基因矩阵 CSV
            </button>
          </div>
        </div>

        <div class="workspace-viewport">
          <WorkspacePopulationLandscape
            v-if="activeWorkspace === 'population'"
            :ani-matrix="analysisResult.ani_matrix"
            :af-matrix="analysisResult.af_matrix"
            :ani-taxonomy-matrix="analysisResult.ani_taxonomy_matrix"
            :ani-metric-type="analysisResult.ani_metric_type"
            :ani-clustering="analysisResult.ani_clustering"
            :sample-names="analysisResult.sample_names"
            :tail-matrix="analysisResult.tail_identity_matrix"
            :lysis-matrix="analysisResult.lysis_identity_matrix"
            :clusters="analysisResult.clusters"
            :lifestyles="analysisResult.lifestyles"
            :arms-race-matrix="analysisResult.arms_race_matrix"
            :selected-pair="selectedPair"
            @select-pair="handleSelectPair"
            @select-sample="handleSelectSample"
          />

          <WorkspaceCocktailDeRedundancy
            v-else-if="activeWorkspace === 'pangenome'"
            :ani-matrix="analysisResult.ani_matrix"
            :tail-matrix="analysisResult.tail_identity_matrix"
            :lysis-matrix="analysisResult.lysis_identity_matrix"
            :clusters="analysisResult.clusters"
            :lifestyles="analysisResult.lifestyles"
            :arms-race-matrix="analysisResult.arms_race_matrix"
            :sample-names="analysisResult.sample_names"
            :selected-pair="selectedPair"
            @select-sample="handleSelectSample"
            @select-pair="handleSelectPair"
          />

          <WorkspaceGenomeArchitecture
            v-else-if="activeWorkspace === 'genome'"
            :clusters="analysisResult.clusters"
            :tail-proteins="analysisResult.tail_proteins"
            :lysis-proteins="analysisResult.lysis_proteins"
            :lysis-matrix="analysisResult.lysis_identity_matrix"
            :sample-names="analysisResult.sample_names"
            :selected-pair="selectedPair"
          />

          <WorkspaceBiologicalInterpretation
            v-else-if="activeWorkspace === 'biological'"
            :lifestyles="analysisResult.lifestyles"
            :arms-race-matrix="analysisResult.arms_race_matrix"
            :tail-matrix="analysisResult.tail_identity_matrix"
            :lysis-matrix="analysisResult.lysis_identity_matrix"
            :ani-matrix="analysisResult.ani_matrix"
            :clusters="analysisResult.clusters"
            :amg-genes="analysisResult.amg_genes"
            :amg-pathway-distributions="analysisResult.amg_pathway_distributions"
            :scientific-synthesis-report="analysisResult.scientific_synthesis_report"
            :sample-names="analysisResult.sample_names"
            :selected-pair="selectedPair"
            @select-pair="handleSelectPair"
            @select-sample="handleSelectSample"
          />
        </div>
      </div>

      <!-- 运行中状态卡 -->
      <div class="loading-state-card" v-else-if="isRunning">
        <div class="pan-spinner"></div>
        <h3>正在执行比较基因组学分析</h3>
        <div class="pan-progress-track">
          <div class="pan-progress-fill" :style="{ width: `${Math.max(6, liveProgress)}%` }"></div>
        </div>
        <p>{{ liveStep || '正在计算中，完成后将自动保存至历史记录...' }}</p>
      </div>

      <!-- 历史结果读取中状态卡 -->
      <div class="loading-state-card" v-else-if="isResultLoading">
        <div class="pan-spinner"></div>
        <h3>正在加载已保存的分析结果...</h3>
      </div>

      <!-- 初始待运行占位提示 -->
      <div class="init-placeholder-card" v-else>
        <div class="ph-icon">
          <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="1.5" aria-hidden="true">
            <circle cx="12" cy="12" r="10" />
            <line x1="2" y1="12" x2="22" y2="12" />
            <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
          </svg>
        </div>
        <h3>请选择 2 个及以上噬菌体样本，启动比较基因组学分析</h3>
        <p v-if="latestCompletedTask">
          也可以直接查阅左侧历史记录，或打开最近一次保存的分析结果。
        </p>
        <button
          v-if="latestCompletedTask"
          type="button"
          class="btn-open-latest"
          data-testid="pan-open-latest-history-btn"
          @click="handleOpenLatestHistory"
        >
          打开最近一次结果：{{ latestCompletedTask.task_name }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped src="./panGenomicsModule.css"></style>
