<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import SearchableSampleSelect, { type SampleOption } from '../../../components/common/SearchableSampleSelect.vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type { StudioPaletteType, StudioPhyloSourceItem, StudioRenderResponse } from '../types/studio'
import StudioPreviewStage from './StudioPreviewStage.vue'

const log = createLogger('GeneNetworkTool')
const { t } = useI18n()
const appStore = useAppStore()
const phyloJobs = ref<StudioPhyloSourceItem[]>([])
const selectedJobId = ref<string>('')
const annotationTaskIds = ref<string[]>([])
const edgesCsv = ref<string>('')
const minWeight = ref<number>(0.25)
const colorBy = ref<'family' | 'host'>('family')
const showWaffle = ref<boolean>(true)
const showLabels = ref<boolean>(true)
const palette = ref<StudioPaletteType>('nature')
const dpi = ref<number>(300)
const title = ref<string>('Gene-Sharing Viral Protein Cluster Network')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(() =>
  Boolean(selectedJobId.value || edgesCsv.value.trim() || annotationTaskIds.value.length > 0)
)

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function consumeWorkflowNetwork(): void {
  const bus = getWorkflowBusSafe()
  if (!bus) return
  try {
    const artifact = bus.consume('studio_gene_network')
    if (!artifact) return

    let applied = false
    const csv =
      typeof artifact.matrixCsv === 'string' && artifact.matrixCsv.trim()
        ? artifact.matrixCsv.trim()
        : typeof artifact.metadata?.edgesCsv === 'string' && artifact.metadata.edgesCsv.trim()
          ? artifact.metadata.edgesCsv.trim()
          : ''
    if (csv) {
      edgesCsv.value = csv
      applied = true
    }

    const jobId =
      (typeof artifact.metadata?.phyloJobId === 'string' && artifact.metadata.phyloJobId) ||
      (artifact.sourceModule === 'phylo' ? artifact.sourceTaskId || '' : '')
    if (jobId) {
      selectedJobId.value = jobId
      applied = true
    }

    if (Array.isArray(artifact.metadata?.annotationTaskIds)) {
      const ids = artifact.metadata.annotationTaskIds.map((x) => String(x)).filter(Boolean)
      if (ids.length > 0) {
        annotationTaskIds.value = ids
        applied = true
      }
    } else if (artifact.sourceModule === 'annotation' && artifact.sourceTaskId) {
      annotationTaskIds.value = [artifact.sourceTaskId]
      applied = true
    }

    if (artifact.metadata?.colorBy === 'family' || artifact.metadata?.colorBy === 'host') {
      colorBy.value = artifact.metadata.colorBy
    }
    if (typeof artifact.metadata?.minWeight === 'number' && artifact.metadata.minWeight >= 0) {
      minWeight.value = artifact.metadata.minWeight
    }
    if (typeof artifact.metadata?.title === 'string' && artifact.metadata.title.trim()) {
      title.value = artifact.metadata.title.trim()
    }

    if (applied) {
      appStore.showNotification(`已载入工作流传递的基因共享网络输入: ${artifact.label}`, 'info')
    }
  } catch (err) {
    log.warn('消费工作流总线基因共享网络负载失败:', err)
  }
}

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.studio_gene_network,
  (pending) => {
    if (pending) {
      consumeWorkflowNetwork()
    }
  },
  { immediate: true }
)

onActivated(() => {
  consumeWorkflowNetwork()
})

const phyloSelectOptions = computed<SampleOption[]>(() =>
  phyloJobs.value.map((j) => ({
    id: j.job_id,
    name: j.title || j.job_id,
    type: 'PHYLO',
    countLabel: `${j.top_hits_count} hits`,
  }))
)

async function loadSources(): Promise<void> {
  try {
    const res = await studioApi.getSources()
    phyloJobs.value = res.phylo_jobs.filter((j) => j.has_ani_matrix)
    if (
      phyloJobs.value.length > 0 &&
      !selectedJobId.value &&
      !edgesCsv.value.trim() &&
      annotationTaskIds.value.length === 0
    ) {
      selectedJobId.value = phyloJobs.value[0]!.job_id
    }
  } catch (e) {
    appStore.showNotification(t('studio.network.notify_load_fail', { error: String(e) }), 'warning')
  }
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    renderResult.value = await studioApi.renderNetwork({
      phylo_job_id: forceDemo ? null : selectedJobId.value || null,
      annotation_task_ids: forceDemo
        ? undefined
        : annotationTaskIds.value.length > 0
          ? annotationTaskIds.value
          : undefined,
      edges_csv: forceDemo ? null : edgesCsv.value.trim() || null,
      use_demo: forceDemo,
      min_weight: minWeight.value,
      color_by: colorBy.value,
      show_waffle: showWaffle.value,
      show_labels: showLabels.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.network.notify_success'), 'success')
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
        <h3>{{ t('studio.network.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.network.desc') }}
      </p>

      <div class="field">
        <label>{{ t('studio.network.source_label') }}</label>
        <SearchableSampleSelect
          v-model="selectedJobId"
          :options="phyloSelectOptions"
          placeholder="-- 请选择进化分析任务（或粘贴边表 CSV） --"
          :show-import-option="false"
          :show-category-tabs="false"
          search-placeholder="搜索进化任务名称 / ID..."
          empty-text="未找到匹配的进化分析任务"
          count-unit="个进化任务"
        />
        <div v-if="!phyloJobs.length && !edgesCsv.trim()" class="empty-mini">
          暂无进化任务网络数据，请在下方粘贴边表 CSV 或点击右上角“{{ t('studio.common.load_demo') }}”。
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.network.edges_label') }}</label>
        <textarea
          v-model="edgesCsv"
          rows="4"
          class="neo-textarea"
          placeholder="Query_01, T5_ref, 0.92, Demerecviridae&#10;T4_ref, RB49, 0.85, Straboviridae"
        ></textarea>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.network.color_by') }}</label>
          <select v-model="colorBy" class="neo-select">
            <option value="family">{{ t('studio.network.color_family') }}</option>
            <option value="host">{{ t('studio.network.color_host') }}</option>
          </select>
        </div>
        <div class="field">
          <label>{{ t('studio.network.min_weight') }}</label>
          <input type="number" v-model.number="minWeight" step="0.05" min="0" max="0.95" class="neo-input" />
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.common.palette') }}</label>
          <select v-model="palette" class="neo-select">
            <option value="nature">{{ t('studio.common.palette_nature') }}</option>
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
        <input type="checkbox" v-model="showWaffle" />
        <span>{{ t('studio.network.chk_waffle') }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showLabels" />
        <span>{{ t('studio.network.chk_labels') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.network.btn_rendering') : t('studio.network.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.network.empty_title')"
      :empty-desc="t('studio.network.empty_desc')"
    />
  </div>
</template>

<style scoped>
.tool-layout { display: flex; flex: 1; min-height: 0; height: 100%; overflow: hidden; }
.tool-sidebar { width: 340px; min-width: 340px; background: #fff; border-right: 1px solid #e2e8f0; padding: 14px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.sec-head { display: flex; justify-content: space-between; align-items: center; }
.sec-head h3 { margin: 0; font-size: 14px; color: #0f172a; }
.btn-link { background: none; border: none; color: #2563eb; font-size: 11px; font-weight: 700; cursor: pointer; }
.sec-desc { margin: 0; font-size: 11px; color: #64748b; line-height: 1.5; }
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field label { font-size: 11px; font-weight: 600; color: #475569; }
.empty-mini { font-size: 11px; color: #64748b; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 8px; line-height: 1.45; }
.neo-select, .neo-input, .neo-textarea { width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px 8px; font-size: 12px; background: #fff; box-sizing: border-box; font-family: inherit; }
.neo-textarea { font-family: monospace; font-size: 11px; resize: vertical; }
.chk { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #334155; cursor: pointer; }
.btn-primary { margin-top: 4px; width: 100%; padding: 9px; border: none; border-radius: 8px; background: #0f766e; color: #fff; font-size: 12px; font-weight: 700; cursor: pointer; }
.btn-primary:hover:not(:disabled) { background: #115e59; }
.btn-primary:disabled { opacity: 0.6; cursor: not-allowed; }
</style>
