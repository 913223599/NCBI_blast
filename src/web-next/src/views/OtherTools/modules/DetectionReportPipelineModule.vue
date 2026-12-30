<script setup lang="ts">
/**
 * DetectionReportPipelineModule - 16S rRNA 细菌测序检测报告工作台（薄外壳）
 */
import { computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { BioAlertBanner } from '../../../components/ui'
import { useI18n } from '../../../locales'
import './detection_report/detectionReport.css'
import ReportProjectBar from './detection_report/components/ReportProjectBar.vue'
import StepImportAndMeta from './detection_report/components/StepImportAndMeta.vue'
import StepGroupingAndReview from './detection_report/components/StepGroupingAndReview.vue'
import StepPhotoManager from './detection_report/components/StepPhotoManager.vue'
import StepAiKnowledgeReview from './detection_report/components/StepAiKnowledgeReview.vue'
import StepPreviewAndExport from './detection_report/components/StepPreviewAndExport.vue'
import PathogenLibraryPanel from './detection_report/components/PathogenLibraryPanel.vue'
import { useDetectionReport } from './detection_report/useDetectionReport'
import type { ReportStepKey } from './detection_report/detectionReportTypes'

const { t } = useI18n()
const route = useRoute() as ReturnType<typeof useRoute> | undefined
const dr = useDetectionReport()

const steps: Array<{ key: ReportStepKey; num: number; labelKey: 'other.report.step_import' | 'other.report.step_review' | 'other.report.step_photos' | 'other.report.step_ai' | 'other.report.step_export' }> = [
  { key: 'import', num: 1, labelKey: 'other.report.step_import' },
  { key: 'review', num: 2, labelKey: 'other.report.step_review' },
  { key: 'photos', num: 3, labelKey: 'other.report.step_photos' },
  { key: 'ai', num: 4, labelKey: 'other.report.step_ai' },
  { key: 'export', num: 5, labelKey: 'other.report.step_export' },
]

const currentStepIndex = computed(() => steps.findIndex((s) => s.key === dr.activeStep.value))
const prevStepKey = computed(() => (currentStepIndex.value > 0 ? steps[currentStepIndex.value - 1]?.key ?? null : null))
const nextStepKey = computed(() =>
  currentStepIndex.value >= 0 && currentStepIndex.value < steps.length - 1
    ? steps[currentStepIndex.value + 1]?.key ?? null
    : null
)

watch([() => dr.activeStep.value, () => dr.aiChannel.value], ([step, ch]) => {
  if (step === 'ai' && ch === 'browser_extension') {
    dr.startInboxPolling()
  } else {
    dr.stopInboxPolling()
  }
})

onMounted(async () => {
  const qid = route?.query?.projectId
  const targetId = typeof qid === 'string' && qid ? qid : undefined
  await dr.refreshOverview(targetId)
  if (targetId && dr.snapshot.value.project) {
    dr.activeStep.value = 'review'
  }
})
</script>

<template>
  <div class="dr-root">
    <ReportProjectBar
      :projects="dr.projects.value"
      :current-project="dr.snapshot.value.project"
      :config="dr.config.value"
      :busy="dr.busy.value"
      @select="dr.handleSelectProject"
      @demo="dr.handleLoadDemo"
      @refresh="dr.refreshOverview()"
      @delete="dr.handleDeleteProject"
      @save-config="dr.handleSaveConfig"
    />

    <BioAlertBanner v-if="dr.errorMessage.value" tone="error" compact>
      {{ dr.errorMessage.value }}
    </BioAlertBanner>
    <BioAlertBanner v-else-if="dr.message.value" tone="info" compact>
      {{ dr.message.value }}
    </BioAlertBanner>

    <nav class="dr-steps" aria-label="检测报告工作台步骤">
      <button
        v-for="s in steps"
        :key="s.key"
        type="button"
        class="dr-step-btn"
        :class="{ active: dr.activeStep.value === s.key }"
        :aria-current="dr.activeStep.value === s.key ? 'step' : undefined"
        @click="dr.activeStep.value = s.key"
      >
        <span class="dr-step-num">{{ s.num }}</span>
        {{ t(s.labelKey) }}
      </button>
      <div class="dr-steps-right">
        <button
          type="button"
          class="dr-btn sm"
          :class="{ primary: dr.activeStep.value === 'library' }"
          data-testid="open-pathogen-library-btn"
          @click="dr.openPathogenLibrary()"
        >
          病原资料库
        </button>
      </div>
    </nav>

    <StepImportAndMeta
      v-if="dr.activeStep.value === 'import'"
      :snapshot="dr.snapshot.value"
      :categories="dr.categories.value"
      :hosts="dr.hosts.value"
      :busy="dr.busy.value"
      :pending-file="dr.pendingFile.value"
      :sheet-choices="dr.sheetChoices.value"
      @import-file="dr.handleImportFile"
      @import-annotations="dr.handleImportAnnotations"
      @save-meta="(m) => { if (dr.snapshot.value.project) { dr.snapshot.value.project.meta = m; dr.handleSaveProject(dr.snapshot.value.project) } }"
    />

    <StepGroupingAndReview
      v-else-if="dr.activeStep.value === 'review'"
      :snapshot="dr.snapshot.value"
      :tags="dr.tags.value"
      :busy="dr.busy.value"
      @save="dr.handleSaveProject"
      @apply-groups="dr.handleApplyGroups"
      @add-no-growth-groups="dr.handleAddNoGrowthGroups"
      @remove-manual-group="dr.handleRemoveManualGroup"
      @open-library="dr.openPathogenLibrary"
    />

    <StepPhotoManager
      v-else-if="dr.activeStep.value === 'photos'"
      :snapshot="dr.snapshot.value"
      :photo-kinds="dr.photoKinds.value"
      :busy="dr.busy.value"
      @upload="dr.handleUploadPhoto"
      @upload-batch="dr.handleUploadPhotos"
      @rotate="dr.handleRotatePhoto"
      @update="dr.handleUpdatePhoto"
      @remove="dr.handleDeletePhoto"
      @add-no-growth-groups="dr.handleAddNoGrowthGroups"
    />

    <StepAiKnowledgeReview
      v-else-if="dr.activeStep.value === 'ai'"
      :snapshot="dr.snapshot.value"
      :providers="dr.providers.value"
      :ai-channel="dr.aiChannel.value"
      :busy="dr.busy.value"
      :inbox-items="dr.inboxItems.value"
      :pairing-code="dr.pairingCode.value"
      :probe-state="dr.probeState.value"
      :prompt-text="dr.promptText.value"
      :animal-kb="dr.animalKb.value"
      :llm-status="dr.llmStatus.value"
      :gateway-providers="dr.gatewayProviders.value"
      :worker-states="dr.workerStates.value"
      :collab-run="dr.collabRun.value"
      :collab-busy="dr.collabBusy.value"
      @update:ai-channel="dr.aiChannel.value = $event"
      @refresh-prompt="dr.handleRefreshPrompt"
      @llm-generate="dr.handleLlmGenerate"
      @parse-manual="dr.handleParseManualReply"
      @approve="dr.handleApproveKnowledge"
      @pair-bridge="dr.handlePairBridge"
      @electron-open-login="dr.handleElectronOpenLogin"
      @electron-run="dr.handleElectronRunTask"
      @electron-probe="dr.handleElectronProbe"
      @use-reply="dr.handleUseInboxReply"
      @save-kb-record="dr.handleSaveKbRecord"
      @archive-kb-record="dr.handleArchiveKbRecord"
      @open-library="dr.openPathogenLibrary()"
      @refresh-gateway="dr.refreshGatewayStatus"
      @gateway-login="dr.handleGatewayOpenLogin"
      @gateway-toggle-worker="dr.handleGatewayToggleWorker"
      @start-collab="dr.handleStartCollabReview"
      @resume-collab="dr.handleResumeCollabRun"
      @cancel-collab="dr.handleCancelCollabRun"
      @apply-collab="dr.handleApplyCollabDraft"
    />

    <StepPreviewAndExport
      v-else-if="dr.activeStep.value === 'export'"
      :snapshot="dr.snapshot.value"
      :busy="dr.busy.value"
      :preview-url="dr.previewUrl.value"
      @save-summary="dr.handleSaveSummaryManual"
      @refresh-preview="dr.refreshOverview()"
    />

    <PathogenLibraryPanel
      v-else-if="dr.activeStep.value === 'library'"
      :literature="dr.literature.value"
      :animal-kb="dr.animalKb.value"
      :busy="dr.busy.value"
      :prefill="dr.kbPrefill.value"
      :has-project="Boolean(dr.snapshot.value.project)"
      @refresh="dr.refreshLiterature()"
      @back="dr.activeStep.value = 'review'"
      @save-record="dr.handleSaveKbRecord"
      @archive-record="dr.handleArchiveKbRecord"
      @update-memory="dr.handleUpdateKbMemory"
      @seed-memories="dr.handleSeedKbMemories"
    />

    <div v-if="dr.activeStep.value !== 'library'" class="dr-step-footer">
      <button
        type="button"
        class="dr-btn"
        :disabled="!prevStepKey"
        @click="prevStepKey && (dr.activeStep.value = prevStepKey)"
      >
        上一步
      </button>
      <span class="dr-step-hint">
        当前步骤 {{ currentStepIndex + 1 }} / {{ steps.length }}
      </span>
      <button
        type="button"
        class="dr-btn primary"
        :disabled="!nextStepKey"
        @click="nextStepKey && (dr.activeStep.value = nextStepKey)"
      >
        下一步
      </button>
    </div>
  </div>
</template>
