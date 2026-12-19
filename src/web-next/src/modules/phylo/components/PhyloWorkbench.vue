<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { createLogger } from '../../../utils/logger'
import { usePhyloWorkflowBus } from '../composables/usePhyloWorkflowBus'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { WorkbenchMode } from '../types/phylo'
import DataIntakePanel from './DataIntakePanel.vue'
import JobProgressBanner from './JobProgressBanner.vue'
import PhageAniPanel from './PhageAniPanel.vue'
import PhyloHistoryDrawer from './PhyloHistoryDrawer.vue'
import PhyloReviewSidebar, { type ReviewTabId } from './PhyloReviewSidebar.vue'
import PhyloTopBar, { type PhyloStepId } from './PhyloTopBar.vue'
import PipelineConfigPanel from './PipelineConfigPanel.vue'
import ReferenceCurationPanel from './ReferenceCurationPanel.vue'
import TreeViewport from './TreeViewport.vue'

type StrategySubTab = 'ani' | 'refs' | 'pipeline'

const logger = createLogger('PhyloWorkbench')
const { t } = useI18n()
const appStore = useAppStore()
const store = usePhyloStore()

const activeStep = ref<PhyloStepId>('input')
const strategyTab = ref<StrategySubTab>('pipeline')
const reviewTab = ref<ReviewTabId>('style')
const sidebarOpen = ref(true)
const historyDrawerOpen = ref(false)
const visitedSteps = ref<Set<PhyloStepId>>(new Set(['input']))

let deactivatedSnapshot: {
  step: PhyloStepId
  strategyTab: StrategySubTab
  reviewTab: ReviewTabId
  sidebarOpen: boolean
} | null = null

function goToStep(step: PhyloStepId): void {
  visitedSteps.value.add(step)
  activeStep.value = step
  sidebarOpen.value = true
}

const bus = usePhyloWorkflowBus(store, goToStep)

const stepUnlockedMap = computed<Record<PhyloStepId, boolean>>(() => {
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

const sidebarWidth = computed(() => {
  if (activeStep.value === 'review') return '350px'
  if (activeStep.value === 'execute') return '420px'
  if (
    activeStep.value === 'strategy' &&
    store.workbenchMode === 'phage_taxonomy' &&
    strategyTab.value === 'refs'
  ) {
    return '440px'
  }
  return '380px'
})

function selectStep(step: PhyloStepId): void {
  if (!stepUnlockedMap.value[step]) return
  if (activeStep.value === step && sidebarOpen.value) {
    sidebarOpen.value = false
    return
  }
  activeStep.value = step
  visitedSteps.value.add(step)
  sidebarOpen.value = true
}

function setMode(mode: WorkbenchMode): void {
  store.workbenchMode = mode
  store.applyRecommendedDefaults(store.profile)
  if (mode === 'general' && strategyTab.value !== 'pipeline') {
    strategyTab.value = 'pipeline'
  }
  if (mode === 'general' && reviewTab.value === 'qc') {
    reviewTab.value = 'style'
  }
}

function openRefsStep(): void {
  strategyTab.value = 'refs'
  goToStep('strategy')
}

function handleOpenedHistoryJob(): void {
  historyDrawerOpen.value = false
  goToStep('review')
}

const seqCount = computed(() => store.profile?.sequence_count ?? 0)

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
      sidebarOpen.value = true
      if (job?.qc_report && store.workbenchMode === 'phage_taxonomy' && !store.hasGeneratedFigures) {
        reviewTab.value = 'qc'
      }
    }
    if (jid && status === 'completed') {
      bus.recordCompletedLinks(jid)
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
  await bus.consumeWorkflowPayload()
})

onActivated(() => {
  appStore.setPageTitle(t('phylo.wb.page_title'))
  if (deactivatedSnapshot) {
    activeStep.value = deactivatedSnapshot.step
    strategyTab.value = deactivatedSnapshot.strategyTab
    reviewTab.value = deactivatedSnapshot.reviewTab
    sidebarOpen.value = deactivatedSnapshot.sidebarOpen
    deactivatedSnapshot = null
  }
  void bus.consumeWorkflowPayload()
})

onDeactivated(() => {
  deactivatedSnapshot = {
    step: activeStep.value,
    strategyTab: strategyTab.value,
    reviewTab: reviewTab.value,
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
    <PhyloTopBar
      :workbench-mode="store.workbenchMode"
      :active-step="activeStep"
      :unlocked-map="stepUnlockedMap"
      :sequence-count="seqCount"
      :history-count="store.historyJobs.length"
      :sidebar-open="sidebarOpen"
      :send-to-artifact="bus.sendToArtifact.value"
      @change-mode="setMode"
      @select-step="selectStep"
      @toggle-sidebar="sidebarOpen = !sidebarOpen"
      @open-history="historyDrawerOpen = true"
    />

    <div v-if="bus.upstreamBusBanner.value" class="upstream-banner">
      <span>{{ bus.upstreamBusBanner.value }}</span>
      <button type="button" class="banner-close" @click="bus.upstreamBusBanner.value = ''">关闭</button>
    </div>

    <div class="wb-workspace">
      <div
        v-show="sidebarOpen"
        class="wb-sidebar"
        :style="{ width: sidebarWidth }"
      >
        <!-- 步骤 1：序列与样本 -->
        <div v-if="activeStep === 'input'" class="sidebar-scroll">
          <DataIntakePanel />
          <div class="step-actions">
            <button
              type="button"
              class="btn-next"
              :disabled="seqCount === 0"
              @click="goToStep('strategy')"
            >
              下一步：参考与构树策略
            </button>
          </div>
        </div>

        <!-- 步骤 2：参考与策略 -->
        <div v-else-if="activeStep === 'strategy'" class="sidebar-scroll">
          <div v-if="store.workbenchMode === 'phage_taxonomy'" class="sub-tabs" role="tablist">
            <button
              type="button"
              class="sub-tab"
              :class="{ active: strategyTab === 'ani' }"
              @click="strategyTab = 'ani'"
            >
              ANI 预筛
            </button>
            <button
              type="button"
              class="sub-tab"
              :class="{ active: strategyTab === 'refs' }"
              @click="strategyTab = 'refs'"
            >
              参考集 ({{ store.referenceCandidates.length }})
            </button>
            <button
              type="button"
              class="sub-tab"
              :class="{ active: strategyTab === 'pipeline' }"
              @click="strategyTab = 'pipeline'"
            >
              比对与建树
            </button>
          </div>

          <PhageAniPanel
            v-if="store.workbenchMode === 'phage_taxonomy' && strategyTab === 'ani'"
            @next-step="strategyTab = 'refs'"
          />
          <ReferenceCurationPanel
            v-else-if="store.workbenchMode === 'phage_taxonomy' && strategyTab === 'refs'"
            @next-step="strategyTab = 'pipeline'"
          />
          <PipelineConfigPanel v-else />
        </div>

        <!-- 步骤 3：构树执行 -->
        <div v-else-if="activeStep === 'execute'" class="sidebar-scroll">
          <JobProgressBanner v-if="store.activeJob || store.liveLogs.length > 0" />
          <div v-else class="exec-empty">
            <div class="exec-title">暂无运行中的构树任务</div>
            <p class="exec-desc">可返回「参考与策略」配置参数并启动任务，或打开右上角「历史任务」载入已完成结果。</p>
            <div class="exec-actions">
              <button type="button" class="btn-next" @click="goToStep('strategy')">前往参考与策略</button>
              <button type="button" class="btn-outline" @click="historyDrawerOpen = true">打开历史任务</button>
            </div>
          </div>
        </div>

        <!-- 步骤 4：审阅与出图 -->
        <PhyloReviewSidebar
          v-else
          v-model:active-tab="reviewTab"
          @back-to-refs="openRefsStep"
        />
      </div>

      <main class="wb-canvas">
        <TreeViewport />
      </main>
    </div>

    <PhyloHistoryDrawer
      :open="historyDrawerOpen"
      @close="historyDrawerOpen = false"
      @opened-job="handleOpenedHistoryJob"
    />
  </div>
</template>

<style scoped>
.phylo-workbench {
  flex: 1;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: #f1f5f9;
  overflow: hidden;
}

.upstream-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 5px 12px;
  background: #eff6ff;
  border-bottom: 1px solid #bfdbfe;
  color: #1e40af;
  font-size: 12px;
  flex-shrink: 0;
}

.banner-close {
  border: none;
  background: transparent;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.wb-workspace {
  flex: 1;
  min-height: 0;
  display: flex;
  overflow: hidden;
}

.wb-sidebar {
  flex-shrink: 0;
  max-width: 48vw;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #ffffff;
  border-right: 1px solid #e2e8f0;
  overflow: hidden;
}

.sidebar-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.wb-canvas {
  flex: 1;
  min-width: 0;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: #ffffff;
}

.sub-tabs {
  display: flex;
  gap: 4px;
  padding: 3px;
  background: #f1f5f9;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
  flex-shrink: 0;
}

.sub-tab {
  flex: 1;
  padding: 5px 6px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #475569;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.sub-tab.active {
  background: #ffffff;
  color: #0f766e;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.step-actions {
  display: flex;
  justify-content: flex-end;
  padding-top: 8px;
  border-top: 1px solid #f1f5f9;
}

.btn-next {
  padding: 7px 14px;
  border: none;
  border-radius: 7px;
  background: #0f766e;
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.btn-next:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.btn-outline {
  padding: 7px 14px;
  border: 1px solid #cbd5e1;
  border-radius: 7px;
  background: #ffffff;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.exec-empty {
  text-align: center;
  padding: 24px 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.exec-title {
  font-size: 14px;
  font-weight: 700;
  color: #0f172a;
}

.exec-desc {
  margin: 0;
  font-size: 12px;
  color: #64748b;
  line-height: 1.5;
}

.exec-actions {
  display: flex;
  gap: 8px;
  margin-top: 4px;
}
</style>
