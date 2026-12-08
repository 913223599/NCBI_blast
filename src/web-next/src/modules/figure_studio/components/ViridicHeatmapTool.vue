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

const log = createLogger('ViridicHeatmapTool')
const { t } = useI18n()
const appStore = useAppStore()
const phyloJobs = ref<StudioPhyloSourceItem[]>([])
const selectedJobId = ref<string>('')
const mode = ref<'viridic_dual' | 'tree_triangle'>('viridic_dual')
const palette = ref<StudioPaletteType>('nature')
const clusterReorder = ref<boolean>(true)
const showValues = ref<boolean>(true)
const dpi = ref<number>(300)
const title = ref<string>('VIRIDIC Intergenomic Similarity & Alignment Matrix')
const itemCount = ref<number>(0)
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(() => Boolean(selectedJobId.value))

function getWorkflowBusSafe() {
  return getActivePinia() ? useWorkflowBusStore() : null
}

function consumeWorkflowViridic(): void {
  const bus = getWorkflowBusSafe()
  if (!bus) return
  try {
    const artifact = bus.consume('studio_viridic')
    if (!artifact) return

    const jobId =
      (typeof artifact.metadata?.phyloJobId === 'string' && artifact.metadata.phyloJobId) ||
      artifact.sourceTaskId ||
      ''
    let applied = false
    if (jobId) {
      selectedJobId.value = jobId
      applied = true
    }

    if (artifact.metadata?.mode === 'viridic_dual' || artifact.metadata?.mode === 'tree_triangle') {
      mode.value = artifact.metadata.mode
    }
    if (typeof artifact.metadata?.title === 'string' && artifact.metadata.title.trim()) {
      title.value = artifact.metadata.title.trim()
    }

    if (applied) {
      appStore.showNotification(`已载入工作流传递的 VIRIDIC 分析任务: ${artifact.label}`, 'info')
    }
  } catch (err) {
    log.warn('消费工作流总线 VIRIDIC 负载失败:', err)
  }
}

watch(
  () => getWorkflowBusSafe()?.pendingByTarget.studio_viridic,
  (pending) => {
    if (pending) {
      consumeWorkflowViridic()
    }
  },
  { immediate: true }
)

onActivated(() => {
  consumeWorkflowViridic()
})

const phyloSelectOptions = computed<SampleOption[]>(() =>
  phyloJobs.value.map((j) => ({
    id: j.job_id,
    name: j.title || j.job_id,
    type: 'PHYLO',
    countLabel: `${j.top_hits_count} hits`,
  }))
)

const ALL_ITEMS_VALUE = 0

const availableItemCount = computed<number>(() => {
  const job = phyloJobs.value.find((j) => j.job_id === selectedJobId.value)
  return job?.matrix_label_count ?? 0
})

const selectableItemCounts = computed<number[]>(() => {
  const total = availableItemCount.value
  if (total < 3) return []
  return Array.from({ length: total - 1 }, (_, idx) => idx + 2)
})

const allItemsLabel = computed<string>(() =>
  availableItemCount.value >= 2
    ? t('studio.viridic.items_all', { count: availableItemCount.value })
    : t('studio.viridic.items_all_fallback')
)

// 切换数据源后若目标条目数超出新数据源的矩阵规模，自动回退为“全部条目”
watch(selectedJobId, () => {
  if (itemCount.value !== ALL_ITEMS_VALUE && itemCount.value >= availableItemCount.value) {
    itemCount.value = ALL_ITEMS_VALUE
  }
})

async function loadSources(): Promise<void> {
  try {
    const res = await studioApi.getSources()
    phyloJobs.value = res.phylo_jobs.filter((j) => j.has_ani_matrix)
    if (phyloJobs.value.length > 0 && !selectedJobId.value) {
      selectedJobId.value = phyloJobs.value[0]!.job_id
    }
  } catch (e) {
    appStore.showNotification(t('studio.viridic.notify_load_fail', { error: String(e) }), 'warning')
  }
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    renderResult.value = await studioApi.renderViridic({
      mode: mode.value,
      phylo_job_id: forceDemo ? null : selectedJobId.value,
      use_demo: forceDemo,
      cluster_reorder: clusterReorder.value,
      show_values: showValues.value,
      max_items: itemCount.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.viridic.notify_success'), 'success')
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
        <h3>{{ t('studio.viridic.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.viridic.desc') }}
      </p>

      <div class="field">
        <label>{{ t('studio.viridic.source_label') }}</label>
        <SearchableSampleSelect
          v-model="selectedJobId"
          :options="phyloSelectOptions"
          placeholder="-- 请选择已完成的进化分析任务 --"
          :show-import-option="false"
          :show-category-tabs="false"
          search-placeholder="搜索进化任务名称 / ID..."
          empty-text="未找到匹配的进化分析任务"
          count-unit="个进化任务"
        />
        <div v-if="!phyloJobs.length" class="empty-mini">
          暂无包含 ANI 矩阵的真实分析任务。请先运行进化树与 ANI 分析，或点击右上角“{{ t('studio.common.load_demo') }}”体验排版效果。
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.viridic.items_label') }}</label>
        <select
          v-model.number="itemCount"
          class="neo-select"
          data-testid="viridic-item-count"
          :disabled="availableItemCount < 2"
        >
          <option :value="ALL_ITEMS_VALUE">{{ allItemsLabel }}</option>
          <option v-for="cnt in selectableItemCounts" :key="cnt" :value="cnt">
            {{ t('studio.viridic.items_option', { count: cnt }) }}
          </option>
        </select>
        <div v-if="availableItemCount >= 2" class="field-hint">
          {{ t('studio.viridic.items_hint', { count: availableItemCount }) }}
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.common.journal_layout') }}</label>
        <select v-model="mode" class="neo-select">
          <option value="viridic_dual">{{ t('studio.viridic.mode_dual') }}</option>
          <option value="tree_triangle">{{ t('studio.viridic.mode_triangle') }}</option>
        </select>
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.common.palette') }}</label>
          <select v-model="palette" class="neo-select">
            <option value="nature">{{ t('studio.common.palette_nature') }}</option>
            <option value="monochrome">{{ t('studio.common.palette_monochrome') }}</option>
            <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
            <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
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
        <input type="checkbox" v-model="clusterReorder" />
        <span>{{ t('studio.viridic.chk_reorder') }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showValues" />
        <span>{{ t('studio.viridic.chk_values') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.viridic.btn_rendering') : t('studio.viridic.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.viridic.empty_title')"
      :empty-desc="t('studio.viridic.empty_desc')"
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
.field-hint { font-size: 10px; color: #64748b; line-height: 1.45; }
.neo-select, .neo-input { width: 100%; border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px 8px; font-size: 12px; background: #fff; box-sizing: border-box; }
.chk { display: flex; align-items: center; gap: 6px; font-size: 11px; color: #334155; cursor: pointer; }
.btn-primary { margin-top: 4px; width: 100%; padding: 9px; border: none; border-radius: 8px; background: #0f766e; color: #fff; font-size: 12px; font-weight: 700; cursor: pointer; }
.btn-primary:hover:not(:disabled) { background: #115e59; }
.btn-primary:disabled { opacity: 0.6; cursor: not-allowed; }
</style>
