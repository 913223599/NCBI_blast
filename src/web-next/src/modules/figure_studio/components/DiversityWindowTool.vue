<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import SearchableSampleSelect, { type SampleOption } from '../../../components/common/SearchableSampleSelect.vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { formatLength } from '../../../utils/genomeTrackKernel'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type { StudioAnnotationSourceItem, StudioPaletteType, StudioRenderResponse } from '../types/studio'
import StudioPreviewStage from './StudioPreviewStage.vue'

const log = createLogger('DiversityWindowTool')
const { t } = useI18n()
const appStore = useAppStore()
const annoTasks = ref<StudioAnnotationSourceItem[]>([])
const refTaskId = ref<string>('')
const compareIds = ref<string[]>([])
const phyloJobId = ref<string>('')
const fastaContent = ref<string>('')
const windowSize = ref<number>(250)
const stepSize = ref<number>(50)
const showGeneTable = ref<boolean>(true)
const palette = ref<StudioPaletteType>('nature')
const dpi = ref<number>(300)
const title = ref<string>('Genome-Wide Nucleotide Diversity (Pi) & Polymorphism Map')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(
  () =>
    (Boolean(refTaskId.value) && (compareIds.value.length > 0 || Boolean(fastaContent.value.trim()))) ||
    Boolean(fastaContent.value.trim()) ||
    Boolean(phyloJobId.value)
)

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function consumeWorkflowDiversity(): void {
  const bus = getWorkflowBusSafe()
  if (!bus) return
  try {
    const artifact = bus.consume('studio_diversity')
    if (!artifact) return

    let applied = false
    if (typeof artifact.sequenceText === 'string' && artifact.sequenceText.trim()) {
      fastaContent.value = artifact.sequenceText.trim()
      applied = true
    }

    const metaRefId =
      typeof artifact.metadata?.refTaskId === 'string' && artifact.metadata.refTaskId
        ? artifact.metadata.refTaskId
        : ''
    if (metaRefId) {
      refTaskId.value = metaRefId
      applied = true
    } else if (artifact.sourceModule === 'annotation' && artifact.sourceTaskId) {
      refTaskId.value = artifact.sourceTaskId
      applied = true
    }

    if (Array.isArray(artifact.metadata?.annotationTaskIds)) {
      const ids = artifact.metadata.annotationTaskIds.map((x) => String(x)).filter(Boolean)
      if (ids.length > 0) {
        if (!refTaskId.value) {
          refTaskId.value = ids[0]!
          compareIds.value = ids.slice(1)
        } else {
          compareIds.value = ids.filter((id) => id !== refTaskId.value)
        }
        applied = true
      }
    }

    if (Array.isArray(artifact.metadata?.compareTaskIds)) {
      compareIds.value = artifact.metadata.compareTaskIds
        .map((x) => String(x))
        .filter((id) => Boolean(id) && id !== refTaskId.value)
      applied = true
    }

    if (artifact.sourceModule === 'phylo' && artifact.sourceTaskId) {
      phyloJobId.value = artifact.sourceTaskId
      applied = true
    } else if (typeof artifact.metadata?.phyloJobId === 'string' && artifact.metadata.phyloJobId) {
      phyloJobId.value = artifact.metadata.phyloJobId
      applied = true
    }

    if (typeof artifact.metadata?.windowSize === 'number' && artifact.metadata.windowSize >= 50) {
      windowSize.value = artifact.metadata.windowSize
    }
    if (typeof artifact.metadata?.stepSize === 'number' && artifact.metadata.stepSize >= 10) {
      stepSize.value = artifact.metadata.stepSize
    }
    if (typeof artifact.metadata?.title === 'string' && artifact.metadata.title.trim()) {
      title.value = artifact.metadata.title.trim()
    }

    if (applied) {
      appStore.showNotification(`已载入工作流传递的多样性分析输入: ${artifact.label}`, 'info')
    }
  } catch (err) {
    log.warn('消费工作流总线多样性负载失败:', err)
  }
}

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.studio_diversity,
  (pending) => {
    if (pending) {
      consumeWorkflowDiversity()
    }
  },
  { immediate: true }
)

onActivated(() => {
  consumeWorkflowDiversity()
})

const annoSelectOptions = computed<SampleOption[]>(() =>
  annoTasks.value.map((task) => ({
    id: task.task_id,
    name: task.task_name,
    type: task.sample_type || 'ANNOTATION',
    cdsCount: task.feature_count,
    createdAt: task.created_at,
    timestamp: task.created_at,
    tags: [
      { label: task.sample_type || 'ANNOTATION', tone: 'blue' },
      { label: `${task.feature_count} CDS`, tone: 'green' },
    ],
    stats: [{ label: '总长', value: formatLength(task.genome_length) }],
  }))
)

const compareSelectOptions = computed<SampleOption[]>(() =>
  annoSelectOptions.value.filter((item) => item.id !== refTaskId.value)
)

async function loadSources(): Promise<void> {
  try {
    const res = await studioApi.getSources()
    annoTasks.value = res.annotation_tasks
    if (annoTasks.value.length >= 2 && !refTaskId.value && !fastaContent.value.trim()) {
      refTaskId.value = annoTasks.value[0]!.task_id
      compareIds.value = annoTasks.value.slice(1, 5).map((item) => item.task_id)
    }
  } catch (e) {
    appStore.showNotification(t('studio.common.load_anno_failed', { error: String(e) }), 'warning')
  }
}

function toggleCompare(taskId: string): void {
  const idx = compareIds.value.indexOf(taskId)
  if (idx >= 0) compareIds.value.splice(idx, 1)
  else compareIds.value.push(taskId)
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    renderResult.value = await studioApi.renderDiversity({
      ref_annotation_task_id: forceDemo ? null : refTaskId.value || null,
      compare_annotation_task_ids: forceDemo ? [] : compareIds.value,
      phylo_job_id: forceDemo ? null : phyloJobId.value || null,
      fasta_content: forceDemo ? null : fastaContent.value.trim() || null,
      use_demo: forceDemo,
      window_size: windowSize.value,
      step_size: stepSize.value,
      show_gene_table: showGeneTable.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.diversity.notify_success'), 'success')
  } catch (e) {
    appStore.showNotification(t('studio.common.render_failed', { error: String(e) }), 'error')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadSources()
})
</script>

<template>
  <div class="tool-layout">
    <aside class="tool-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.diversity.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.diversity.desc') }}
      </p>

      <div class="field">
        <label>{{ t('studio.diversity.ref_label') }}</label>
        <SearchableSampleSelect
          v-model="refTaskId"
          :options="annoSelectOptions"
          placeholder="-- 请选择参考基因组（或下方输入 FASTA） --"
          :show-import-option="false"
          search-placeholder="搜索注释参考任务..."
          empty-text="未找到匹配的注释参考任务"
          count-unit="个参考任务"
        />
        <div v-if="!annoTasks.length && !fastaContent.trim()" class="empty-mini">
          暂无注释参考任务，请在下方粘贴多序列比对 FASTA 或点击右上角“{{ t('studio.common.load_demo') }}”。
        </div>
      </div>

      <div v-if="annoTasks.length > 1" class="field">
        <label>{{ t('studio.diversity.compare_label', { count: compareIds.length }) }}</label>
        <SearchableSampleSelect
          display-mode="inline"
          :multiple="true"
          :compact="true"
          :show-sort="true"
          max-height="180px"
          :options="compareSelectOptions"
          :selected-ids="compareIds"
          search-placeholder="搜索比对注释任务..."
          empty-text="暂无可比对的注释任务"
          item-test-id="diversity-compare-card"
          @toggle="(item) => toggleCompare(item.id)"
        />
      </div>

      <div class="field">
        <label>{{ t('studio.diversity.fasta_label') }}</label>
        <textarea
          v-model="fastaContent"
          rows="3"
          class="neo-textarea"
          placeholder=">Strain_1&#10;ATGCTAGC..."
        ></textarea>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.diversity.window_size') }}</label>
          <input type="number" v-model.number="windowSize" min="50" max="5000" class="neo-input" />
        </div>
        <div class="field">
          <label>{{ t('studio.diversity.step_size') }}</label>
          <input type="number" v-model.number="stepSize" min="10" max="1000" class="neo-input" />
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.common.palette') }}</label>
          <select v-model="palette" class="neo-select">
            <option value="nature">{{ t('studio.common.palette_nature_byr') }}</option>
            <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
            <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
            <option value="monochrome">{{ t('studio.common.palette_mono_gray') }}</option>
          </select>
        </div>
        <div class="field">
          <label>{{ t('studio.common.dpi') }}</label>
          <select v-model.number="dpi" class="neo-select">
            <option :value="300">300 DPI</option>
            <option :value="600">600 DPI</option>
          </select>
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.common.figure_title') }}</label>
        <input v-model="title" class="neo-input" />
      </div>

      <label class="chk">
        <input type="checkbox" v-model="showGeneTable" />
        <span>{{ t('studio.diversity.chk_gene_table') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.diversity.btn_rendering') : t('studio.diversity.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.diversity.empty_title')"
      :empty-desc="t('studio.diversity.empty_desc')"
    />
  </div>
</template>

<style scoped>
@import '../styles/studioToolCommon.css';
.check-list { max-height: 140px; }
</style>
