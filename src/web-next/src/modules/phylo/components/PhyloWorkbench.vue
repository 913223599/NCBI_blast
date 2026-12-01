<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import SendToMenu from '../../../components/common/SendToMenu.vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore, type ArtifactInput } from '../../../stores/workflowBus'
import { recordSampleAnalysisLink } from '../../../utils/analysisLinkRecorder'
import { createLogger } from '../../../utils/logger'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { WorkbenchMode } from '../types/phylo'
import DataIntakePanel from './DataIntakePanel.vue'
import DeliveryQcPanel from './DeliveryQcPanel.vue'
import HistoryPanel from './HistoryPanel.vue'
import JobProgressBanner from './JobProgressBanner.vue'
import PhageAniPanel from './PhageAniPanel.vue'
import PipelineConfigPanel from './PipelineConfigPanel.vue'
import { useSharedPhyloStyle } from './PublicationFigurePreview.vue'
import ReferenceCurationPanel from './ReferenceCurationPanel.vue'
import TreeViewport from './TreeViewport.vue'
import VisualStylePanel from './VisualStylePanel.vue'

type StepId = 'input' | 'strategy' | 'execute' | 'review'
type InputSubTab = 'intake' | 'ani' | 'refs'
type ReviewSubTab = 'visual' | 'qc' | 'history'

const logger = createLogger('PhyloWorkbench')
const { t } = useI18n()
const appStore = useAppStore()
const store = usePhyloStore()
const workflowBus = useWorkflowBusStore()
const sharedStyle = useSharedPhyloStyle()

const activeStep = ref<StepId>('input')
const inputSubTab = ref<InputSubTab>('intake')
const reviewSubTab = ref<ReviewSubTab>('visual')
const showExecuteHistory = ref<boolean>(false)
const sidebarOpen = ref<boolean>(true)
const visitedSteps = ref<Set<StepId>>(new Set(['input']))
const upstreamBusBanner = ref<string>('')
const trackedStrainSampleIds = ref<string[]>([])

let deactivatedSnapshot: {
  step: StepId
  inputSubTab: InputSubTab
  reviewSubTab: ReviewSubTab
  sidebarOpen: boolean
} | null = null

const STEP_ITEMS: Array<{ id: StepId; num: number; label: string }> = [
  { id: 'input', num: 1, label: '1. 输入与样本' },
  { id: 'strategy', num: 2, label: '2. 模型与建树策略' },
  { id: 'execute', num: 3, label: '3. 任务执行与日志' },
  { id: 'review', num: 4, label: '4. 审阅与图件导出' },
]

const stepUnlockedMap = computed<Record<StepId, boolean>>(() => {
  const hasSequences = (store.profile?.sequence_count ?? 0) > 0 || store.workspaceFiles.length > 0
  const hasActiveOrLogs = Boolean(store.activeJob) || store.liveLogs.length > 0
  const hasResult = store.hasTree || Boolean(store.currentJob) || store.hasGeneratedFigures

  return {
    input: true,
    strategy: hasSequences || hasActiveOrLogs || hasResult || visitedSteps.value.has('strategy'),
    execute: hasSequences || hasActiveOrLogs || hasResult || visitedSteps.value.has('execute'),
    review: hasResult || visitedSteps.value.has('review'),
  }
})

function selectStep(step: StepId): void {
  if (!stepUnlockedMap.value[step]) return
  if (activeStep.value === step && sidebarOpen.value) {
    sidebarOpen.value = false
    return
  }
  activeStep.value = step
  visitedSteps.value.add(step)
  sidebarOpen.value = true
}

function goToStep(step: StepId): void {
  visitedSteps.value.add(step)
  activeStep.value = step
  sidebarOpen.value = true
}

function setMode(mode: WorkbenchMode): void {
  store.workbenchMode = mode
  store.applyRecommendedDefaults(store.profile)
  if (mode === 'general' && (inputSubTab.value === 'ani' || inputSubTab.value === 'refs')) {
    inputSubTab.value = 'intake'
  }
  if (mode === 'general' && reviewSubTab.value === 'qc') {
    reviewSubTab.value = 'visual'
  }
}

async function consumeWorkflowPayload(): Promise<void> {
  const artifact = workflowBus.consume('phylo')
  if (!artifact) return
  try {
    const collectedIds = new Set<string>(trackedStrainSampleIds.value)
    if (artifact.sampleId && !artifact.sampleId.startsWith('ext:')) {
      collectedIds.add(artifact.sampleId)
    }
    for (const sid of artifact.sampleIds || []) {
      if (sid && !sid.startsWith('ext:') && !sid.startsWith('WF_') && !sid.startsWith('EXT_')) {
        collectedIds.add(sid)
      }
    }
    trackedStrainSampleIds.value = Array.from(collectedIds)

    if (artifact.newickText?.trim()) {
      store.loadNewickIntoViewer(artifact.newickText.trim(), null)
      goToStep('review')
      appStore.showNotification(`已接收上游 Newick 树: ${artifact.label}`, 'success')
      return
    }
    if (artifact.sequenceText?.trim()) {
      const fname = artifact.label ? `${artifact.label.replace(/[^a-zA-Z0-9._-]/g, '_')}.fasta` : 'upstream_sequences.fasta'
      await store.pasteSequences(artifact.sequenceText.trim(), fname)
      goToStep('strategy')
      return
    }
    const path = artifact.fastaPath || artifact.filePath || artifact.gbkPath
    if (path) {
      await store.importFiles([path])
      goToStep('strategy')
      return
    }
    if (artifact.sampleIds && artifact.sampleIds.length > 0) {
      upstreamBusBanner.value = `已接收上游样本集 (${artifact.sampleIds.length} 株): ${artifact.sampleIds.slice(0, 6).join(', ')}${artifact.sampleIds.length > 6 ? '...' : ''}`
      goToStep('input')
      appStore.showNotification(`已接收上游样本集 (${artifact.sampleIds.length} 株)`, 'info')
      return
    }
    if (artifact.matrixCsv?.trim()) {
      upstreamBusBanner.value = `已接收上游矩阵 (${artifact.label})，请确认样本或配置建树策略`
      goToStep('input')
      appStore.showNotification(`已接收上游矩阵: ${artifact.label}`, 'info')
    }
  } catch (err) {
    logger.warn('消费 workflowBus phylo 载荷失败:', err)
  }
}

const sendToArtifact = computed<ArtifactInput>(() => ({
  kind: 'newick',
  label: store.currentJob?.title || 'Phylo_Tree.nwk',
  sourceModule: 'phylo',
  sourceTaskId: store.currentJob?.job_id,
  newickText: store.rawNewick || undefined,
  sampleIds: store.profile?.sample_ids,
  metadata: {
    workbenchMode: store.workbenchMode,
    journalTheme: sharedStyle.journalTheme,
  },
}))

const mainFontStyle = computed(() => ({
  fontFamily:
    sharedStyle.fontFamily === 'serif'
      ? 'Georgia, "Times New Roman", serif'
      : sharedStyle.fontFamily === 'monospace'
        ? 'ui-monospace, SFMono-Regular, Menlo, monospace'
        : 'inherit',
  '--phylo-font-size': `${sharedStyle.fontSize}px`,
}))

watch(
  () => store.activeJob?.job_id,
  (jid) => {
    if (jid && store.isRunning) {
      goToStep('execute')
    }
  }
)

watch(
  () => [store.currentJob?.job_id, store.currentJob?.status] as const,
  ([jid, status]) => {
    const job = store.currentJob
    if (jid && (store.hasTree || job?.qc_report)) {
      visitedSteps.value.add('review')
      activeStep.value = 'review'
      if (job?.qc_report && store.workbenchMode === 'phage_taxonomy') {
        reviewSubTab.value = 'qc'
      }
      sidebarOpen.value = true
    }
    if (jid && status === 'completed' && job && trackedStrainSampleIds.value.length > 0) {
      for (const sid of trackedStrainSampleIds.value) {
        void recordSampleAnalysisLink({
          sampleId: sid,
          module: 'phylo',
          taskId: jid,
          taskName: job.title || jid,
          status: 'completed',
          resultPath: job.job_dir || '',
          metadata: {
            summary: {
              resolved_track: job.resolved_track,
              leaf_count: job.metrics?.leaf_count ?? null,
            },
          },
        })
      }
    }
  }
)

watch(
  () => workflowBus.pendingByTarget.phylo,
  (pending) => {
    if (pending) {
      void consumeWorkflowPayload()
    }
  }
)

watch(
  () => appStore.locale,
  () => {
    appStore.setPageTitle(t('phylo.wb.page_title'))
  }
)

onMounted(async () => {
  appStore.setPageTitle(t('phylo.wb.page_title'))
  await store.init()
  await consumeWorkflowPayload()
})

onActivated(() => {
  appStore.setPageTitle(t('phylo.wb.page_title'))
  if (deactivatedSnapshot) {
    activeStep.value = deactivatedSnapshot.step
    inputSubTab.value = deactivatedSnapshot.inputSubTab
    reviewSubTab.value = deactivatedSnapshot.reviewSubTab
    sidebarOpen.value = deactivatedSnapshot.sidebarOpen
    deactivatedSnapshot = null
  }
  void consumeWorkflowPayload()
})

onDeactivated(() => {
  // KeepAlive 切出时仅保存工作台视图快照，不销毁进化树与事件订阅状态
  deactivatedSnapshot = {
    step: activeStep.value,
    inputSubTab: inputSubTab.value,
    reviewSubTab: reviewSubTab.value,
    sidebarOpen: sidebarOpen.value,
  }
  logger.debug('PhyloWorkbench deactivated, state preserved', deactivatedSnapshot)
})

onUnmounted(() => {
  store.dispose()
})
</script>

<template>
  <div class="phylo-workbench">
    <!-- 顶部栏与 4 步引导 Stepper -->
    <header class="wb-topbar">
      <div class="wb-left">
        <div class="mode-switch">
          <button type="button" class="mode-btn" :class="{ active: store.workbenchMode === 'phage_taxonomy' }"
            @click="setMode('phage_taxonomy')">{{ t('phylo.wb.mode.phage_taxonomy') }}</button>
          <button type="button" class="mode-btn" :class="{ active: store.workbenchMode === 'general' }"
            @click="setMode('general')">{{ t('phylo.wb.mode.general') }}</button>
        </div>

        <nav class="wb-stepper" aria-label="构树流程步骤" data-testid="phylo-stepper">
          <button
            v-for="step in STEP_ITEMS"
            :key="step.id"
            type="button"
            class="stepper-btn"
            :class="{
              active: activeStep === step.id && sidebarOpen,
              unlocked: stepUnlockedMap[step.id],
            }"
            :disabled="!stepUnlockedMap[step.id]"
            :title="stepUnlockedMap[step.id] ? step.label : '请先完成前序步骤或导入序列'"
            :data-testid="`phylo-step-btn-${step.id}`"
            @click="selectStep(step.id)"
          >
            {{ step.label }}
          </button>
        </nav>
      </div>

      <div class="wb-right">
        <span v-if="store.profile && store.profile.sequence_count > 0" class="wb-pill">
          {{ t('phylo.wb.seq_pill', { count: store.profile.sequence_count, mol: store.profile.mol_type.toUpperCase() }) }}
        </span>
        <SendToMenu
          v-if="store.hasTree && store.rawNewick"
          :artifact="sendToArtifact"
          :targets="['studio_viridic', 'studio_host_matrix', 'studio_diversity']"
          compact
        />
        <button
          type="button"
          class="wb-history-btn"
          @click="goToStep('review'); reviewSubTab = 'history'"
        >
          {{ t('phylo.wb.tab.history') }}
        </button>
        <button type="button" v-if="store.isRunning" class="wb-stop-pill" :disabled="store.isCancelling"
          @click="store.cancelActiveJob()">
          {{ store.isCancelling ? t('phylo.wb.cancelling') : t('phylo.wb.force_stop') }}
        </button>
      </div>
    </header>

    <!-- 主体区 -->
    <div class="wb-body">
      <aside class="wb-sidebar" :class="{ collapsed: !sidebarOpen }">
        <div class="wb-sidebar-inner">
          <!-- Step 1: 输入与样本 -->
          <div v-show="activeStep === 'input'" class="step-pane" data-testid="phylo-step-pane-input">
            <div v-if="upstreamBusBanner" class="upstream-bus-banner" data-testid="phylo-bus-banner">
              <span>{{ upstreamBusBanner }}</span>
              <button type="button" class="bus-close-btn" @click="upstreamBusBanner = ''">×</button>
            </div>

            <div v-if="store.workbenchMode === 'phage_taxonomy'" class="subtab-row">
              <button
                type="button"
                class="subtab-btn"
                :class="{ active: inputSubTab === 'intake' }"
                @click="inputSubTab = 'intake'"
              >
                {{ t('phylo.wb.tab.intake') }}
              </button>
              <button
                type="button"
                class="subtab-btn"
                :class="{ active: inputSubTab === 'ani' }"
                @click="inputSubTab = 'ani'"
              >
                {{ t('phylo.wb.tab.ani') }}
              </button>
              <button
                type="button"
                class="subtab-btn"
                :class="{ active: inputSubTab === 'refs' }"
                @click="inputSubTab = 'refs'"
              >
                {{ t('phylo.wb.tab.refs') }}
              </button>
            </div>

            <DataIntakePanel v-show="inputSubTab === 'intake' || store.workbenchMode === 'general'" />
            <PhageAniPanel
              v-if="store.workbenchMode === 'phage_taxonomy'"
              v-show="inputSubTab === 'ani'"
              @next-step="inputSubTab = 'refs'"
            />
            <ReferenceCurationPanel
              v-if="store.workbenchMode === 'phage_taxonomy'"
              v-show="inputSubTab === 'refs'"
              @next-step="goToStep('strategy')"
            />

            <div class="step-footer-nav">
              <button
                type="button"
                class="step-next-btn"
                :disabled="!stepUnlockedMap.strategy"
                @click="goToStep('strategy')"
              >
                下一步：模型与建树策略 &rarr;
              </button>
            </div>
          </div>

          <!-- Step 2: 模型与建树策略 -->
          <div v-show="activeStep === 'strategy'" class="step-pane" data-testid="phylo-step-pane-strategy">
            <PipelineConfigPanel />
            <div class="step-footer-nav two-btn">
              <button type="button" class="step-prev-btn" @click="goToStep('input')">&larr; 返回输入</button>
              <button type="button" class="step-next-btn" @click="goToStep('execute')">查看执行与日志 &rarr;</button>
            </div>
          </div>

          <!-- Step 3: 任务执行与日志 -->
          <div v-show="activeStep === 'execute'" class="step-pane" data-testid="phylo-step-pane-execute">
            <div class="exec-status-card">
              <div class="exec-head">
                <strong>任务执行与日志</strong>
                <span class="exec-badge" :class="store.isRunning ? 'running' : 'idle'">
                  {{ store.isRunning ? '运行中' : (store.currentJob ? '已完成' : '待启动') }}
                </span>
              </div>
              <div v-if="store.activeJob" class="exec-meta">
                <div>当前阶段：{{ store.activeJob.current_stage || '初始化' }} ({{ Math.round(store.activeJob.progress || 0) }}%)</div>
                <div v-if="store.activeJob.message" class="exec-msg">{{ store.activeJob.message }}</div>
                <div class="exec-actions-row">
                  <button
                    type="button"
                    class="mini-cancel-btn"
                    :disabled="store.isCancelling"
                    @click="store.cancelActiveJob()"
                  >
                    {{ store.isCancelling ? '正在终止...' : '终止当前任务' }}
                  </button>
                </div>
              </div>
              <div v-else class="exec-meta">
                <span>暂无运行中的构树任务，可在第 2 步启动或从历史载入。</span>
              </div>
            </div>

            <div v-if="store.queuedJobs.length > 0" class="queued-jobs-card">
              <div class="exec-head">
                <strong>排队挂起任务 ({{ store.queuedJobs.length }})</strong>
              </div>
              <div v-for="q in store.queuedJobs" :key="q.job_id" class="queued-job-row">
                <span class="q-pos">#{{ q.queue_position }}</span>
                <span class="q-title" :title="q.title">{{ q.title }}</span>
                <button
                  type="button"
                  class="mini-cancel-btn"
                  @click="store.cancelJobById(q.job_id)"
                >
                  取消排队
                </button>
              </div>
            </div>

            <div class="live-logs-box" data-testid="phylo-live-logs">
              <div class="logs-head">
                <span>执行日志 ({{ store.liveLogs.length }})</span>
                <button
                  type="button"
                  class="mini-link-btn"
                  @click="showExecuteHistory = !showExecuteHistory"
                >
                  {{ showExecuteHistory ? '收起历史' : '切换历史任务' }}
                </button>
              </div>
              <pre v-if="store.liveLogs.length > 0" class="logs-pre">{{ store.liveLogs.slice(-80).join('\n') }}</pre>
              <div v-else class="logs-empty">等待输出日志...</div>
            </div>

            <HistoryPanel v-if="showExecuteHistory" />

            <div class="step-footer-nav two-btn">
              <button type="button" class="step-prev-btn" @click="goToStep('strategy')">&larr; 调整策略</button>
              <button
                type="button"
                class="step-next-btn"
                :disabled="!stepUnlockedMap.review"
                @click="goToStep('review')"
              >
                进入审阅与导出 &rarr;
              </button>
            </div>
          </div>

          <!-- Step 4: 审阅与图件导出 -->
          <div v-show="activeStep === 'review'" class="step-pane" data-testid="phylo-step-pane-review">
            <div class="subtab-row">
              <button
                type="button"
                class="subtab-btn"
                :class="{ active: reviewSubTab === 'visual' }"
                @click="reviewSubTab = 'visual'"
              >
                {{ t('phylo.wb.tab.visual') }}
              </button>
              <button
                v-if="store.workbenchMode === 'phage_taxonomy'"
                type="button"
                class="subtab-btn"
                :class="{ active: reviewSubTab === 'qc' }"
                @click="reviewSubTab = 'qc'"
              >
                {{ t('phylo.wb.tab.qc') }}
              </button>
              <button
                type="button"
                class="subtab-btn"
                :class="{ active: reviewSubTab === 'history' }"
                @click="reviewSubTab = 'history'"
              >
                {{ t('phylo.wb.tab.history') }}
              </button>
            </div>

            <!-- 图形样式配置（与出图预览联动） -->
            <div class="unified-style-card" data-testid="phylo-unified-style-card">
              <div class="usc-title">图形样式配置（与出图预览同步）</div>
              <div class="usc-grid">
                <label class="usc-field">
                  <span>字体</span>
                  <select v-model="sharedStyle.fontFamily" class="usc-select" data-testid="wb-style-font-select">
                    <option value="sans-serif">Sans-serif</option>
                    <option value="serif">Serif (Times)</option>
                    <option value="monospace">Monospace</option>
                  </select>
                </label>
                <label class="usc-field">
                  <span>字号 ({{ sharedStyle.fontSize }}px)</span>
                  <input v-model.number="sharedStyle.fontSize" type="range" min="8" max="22" step="1" class="usc-range" data-testid="wb-style-fontsize-input" />
                </label>
                <label class="usc-field">
                  <span>配色主题</span>
                  <select v-model="sharedStyle.journalTheme" class="usc-select" data-testid="wb-style-theme-select">
                    <option value="nature">Nature (NPG)</option>
                    <option value="lancet">The Lancet</option>
                    <option value="okabe_ito">Okabe-Ito</option>
                    <option value="monochrome">Monochrome</option>
                  </select>
                </label>
              </div>
              <div class="usc-toggles">
                <label class="usc-chk">
                  <input v-model="sharedStyle.useBranchLengths" type="checkbox" data-testid="wb-style-branch-chk" />
                  <span>显示枝长</span>
                </label>
                <label class="usc-chk">
                  <input v-model="sharedStyle.showSupport" type="checkbox" data-testid="wb-style-support-chk" />
                  <span>Bootstrap 自展值</span>
                </label>
                <label class="usc-chk">
                  <input v-model="sharedStyle.showScaleBar" type="checkbox" data-testid="wb-style-scalebar-chk" />
                  <span>显示标尺</span>
                </label>
              </div>
            </div>

            <VisualStylePanel v-show="reviewSubTab === 'visual'" />
            <DeliveryQcPanel
              v-if="store.workbenchMode === 'phage_taxonomy'"
              v-show="reviewSubTab === 'qc'"
              @back-to-refs="goToStep('input'); inputSubTab = 'refs'"
            />
            <HistoryPanel v-show="reviewSubTab === 'history'" />
          </div>
        </div>
      </aside>

      <section class="wb-main" :style="mainFontStyle" :aria-label="t('phylo.wb.workspace_aria')">
        <div v-if="store.activeJob" class="wb-banner-slot">
          <JobProgressBanner />
        </div>
        <TreeViewport />
        <div
          v-if="sharedStyle.showScaleBar && store.hasTree && store.viewportMode === 'interactive'"
          class="wb-scale-indicator"
          data-testid="wb-interactive-scale-bar"
        >
          <span class="wb-scale-line"></span>
          <span>标尺 · {{ sharedStyle.useBranchLengths ? '演化枝长' : '拓扑分支' }} · {{ sharedStyle.journalTheme.toUpperCase() }}</span>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.phylo-workbench {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  background: #f1f5f9;
  overflow: hidden;
}

.wb-topbar {
  min-height: 48px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 14px;
  flex-shrink: 0;
  gap: 10px;
  flex-wrap: wrap;
}

.wb-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.mode-switch {
  display: flex;
  background: #f1f5f9;
  padding: 2px;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
}

.mode-btn {
  padding: 4px 10px;
  border: none;
  border-radius: 5px;
  background: transparent;
  font-size: 11px;
  font-weight: 700;
  color: #475569;
  cursor: pointer;
}

.mode-btn.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.wb-tabs {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.wb-tab {
  padding: 5px 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s;
  white-space: nowrap;
}

.wb-tab:hover {
  background: #f8fafc;
  color: #0f172a;
}

.wb-tab.active {
  background: #eff6ff;
  color: #1d4ed8;
  border-color: #bfdbfe;
}

.wb-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.wb-pill {
  font-size: 11px;
  color: #334155;
  background: #f1f5f9;
  padding: 3px 9px;
  border-radius: 999px;
  font-weight: 600;
}

.wb-stop-pill {
  border: none;
  background: #dc2626;
  color: #fff;
  font-size: 12px;
  font-weight: 700;
  padding: 5px 11px;
  border-radius: 6px;
  cursor: pointer;
}

.wb-body {
  flex: 1;
  display: flex;
  min-height: 0;
  overflow: hidden;
}

.wb-sidebar {
  width: 356px;
  background: #ffffff;
  border-right: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  transition: width 0.2s ease;
  overflow: hidden;
  flex-shrink: 0;
}

.wb-sidebar.collapsed {
  width: 0;
  border-right: none;
}

.wb-sidebar-inner {
  width: 356px;
  height: 100%;
  overflow-y: auto;
  padding: 14px 15px;
  box-sizing: border-box;
}

.wb-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  height: 100%;
  position: relative;
}

.wb-banner-slot {
  padding: 10px 14px 0 14px;
  background: #ffffff;
}

.wb-stepper {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.stepper-btn {
  padding: 5px 11px;
  border: 1px solid #e2e8f0;
  border-radius: 999px;
  background: #f8fafc;
  color: #64748b;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}

.stepper-btn.unlocked:hover {
  border-color: #93c5fd;
  color: #1d4ed8;
  background: #eff6ff;
}

.stepper-btn.active {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.stepper-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.wb-history-btn {
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.wb-history-btn:hover {
  background: #f8fafc;
  border-color: #94a3b8;
}

.step-pane {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.upstream-bus-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 7px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
  font-size: 11.5px;
}

.bus-close-btn {
  border: none;
  background: transparent;
  color: #1e40af;
  font-weight: 700;
  cursor: pointer;
}

.subtab-row {
  display: flex;
  gap: 4px;
  background: #f1f5f9;
  padding: 3px;
  border-radius: 7px;
}

.subtab-btn {
  flex: 1;
  border: none;
  background: transparent;
  color: #475569;
  font-size: 11.5px;
  font-weight: 600;
  padding: 5px 8px;
  border-radius: 5px;
  cursor: pointer;
}

.subtab-btn.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.step-footer-nav {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid #e2e8f0;
}

.step-footer-nav.two-btn {
  justify-content: space-between;
}

.step-prev-btn,
.step-next-btn {
  padding: 6px 11px;
  border-radius: 6px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.step-prev-btn {
  background: #ffffff;
  border: 1px solid #cbd5e1;
  color: #334155;
}

.step-next-btn {
  background: #2563eb;
  border: 1px solid #2563eb;
  color: #ffffff;
}

.step-next-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.exec-status-card,
.live-logs-box,
.unified-style-card {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.exec-head,
.logs-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: #0f172a;
}

.exec-badge {
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
}

.exec-badge.running {
  background: #dbeafe;
  color: #1d4ed8;
}

.exec-badge.idle {
  background: #e2e8f0;
  color: #475569;
}

.exec-meta {
  font-size: 11.5px;
  color: #475569;
}

.exec-msg {
  margin-top: 3px;
  color: #1e293b;
}

.mini-link-btn {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.logs-pre {
  margin: 0;
  max-height: 260px;
  overflow: auto;
  background: #0f172a;
  color: #e2e8f0;
  padding: 8px;
  border-radius: 6px;
  font-size: 10.5px;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
}

.logs-empty {
  font-size: 11px;
  color: #64748b;
  padding: 10px 0;
  text-align: center;
}

.usc-title {
  font-size: 11.5px;
  font-weight: 700;
  color: #0f172a;
}

.usc-grid {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.usc-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 11px;
  color: #475569;
  font-weight: 600;
}

.usc-select {
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 4px 7px;
  font-size: 11.5px;
  background: #ffffff;
  color: #0f172a;
}

.usc-range {
  width: 100%;
  accent-color: #2563eb;
}

.usc-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.usc-chk {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: #334155;
  cursor: pointer;
}

.wb-scale-indicator {
  position: absolute;
  left: 16px;
  bottom: 14px;
  z-index: 12;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 11px;
  font-weight: 600;
  color: #0f172a;
  pointer-events: none;
}

.wb-scale-line {
  display: inline-block;
  width: 36px;
  height: 2px;
  background: #0f172a;
}

.exec-actions-row {
  margin-top: 8px;
}

.queued-jobs-card {
  border: 1px solid #fde68a;
  background: #fffbeb;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.queued-job-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.q-pos {
  font-weight: 700;
  color: #b45309;
}

.q-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #0f172a;
}

.mini-cancel-btn {
  border: 1px solid #fecaca;
  background: #fef2f2;
  color: #dc2626;
  border-radius: 5px;
  padding: 3px 9px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.mini-cancel-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
