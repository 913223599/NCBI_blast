<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import SearchableSampleSelect, {
  type SampleOption,
} from '../../../components/common/SearchableSampleSelect.vue'
import { BioTabs, type BioTabItem } from '../../../components/ui'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { formatLength } from '../../../utils/genomeTrackKernel'
import { shouldSubmitOnEnter } from '../../../utils/ime'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type {
  StudioAnnotationSourceItem,
  StudioPaletteType,
  StudioRenderResponse,
} from '../types/studio'
import {
  DEMO_GO_DISTRIBUTION_CSV,
  DEMO_PHAGE_FUNCTIONS_CSV,
  parseHighlightTerms,
  summarizeGeneAbundanceCsv,
} from '../utils/geneAbundanceCsv'
import StudioPreviewStage from './StudioPreviewStage.vue'

const log = createLogger('GeneAbundanceTool')
const { t } = useI18n()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

type SourceMode = 'table' | 'annotation' | 'gbk'
const sourceMode = ref<SourceMode>('table')

const annoTasks = ref<StudioAnnotationSourceItem[]>([])
const selectedTaskIds = ref<string[]>([])
const annotationGranularity = ref<'category' | 'product'>('category')
const includeHypothetical = ref<boolean>(true)

const tableCsv = ref<string>('')
const gbkContent = ref<string>('')
const gbkFilename = ref<string>('')
const prefilledGbkPath = ref<string>('')

const highlightInput = ref<string>('')
const xScaleMode = ref<'free' | 'shared'>('free')
const sortMode = ref<'primary_desc' | 'total_desc' | 'input'>('primary_desc')
const hideZeroRows = ref<boolean>(true)
const showValues = ref<boolean>(true)
const showRowStrips = ref<boolean>(true)
const maxItemsPerGroup = ref<number>(30)
const xLabel = ref<string>('Number')
const palette = ref<StudioPaletteType>('nature')
const dpi = ref<number>(300)
const title = ref<string>('Gene Functional Category Abundance')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const sourceTabs = computed<BioTabItem[]>(() => [
  { value: 'table', label: t('studio.abundance.tab_table') },
  { value: 'annotation', label: t('studio.abundance.tab_annotation'), count: annoTasks.value.length },
  { value: 'gbk', label: t('studio.abundance.tab_gbk') },
])

const bioCategories = [
  { value: 'ALL', label: '全部' },
  { value: 'BACTERIA', label: '细菌' },
  { value: 'PHAGE', label: '噬菌体' },
]

function normalizeBioCategory(raw?: string): string {
  const up = (raw || '').toUpperCase()
  return up.includes('PHAGE') || up.includes('VIRUS') ? 'PHAGE' : 'BACTERIA'
}

const annotationCardItems = computed<SampleOption[]>(() =>
  annoTasks.value.map((task) => ({
    id: task.task_id,
    name: task.task_name,
    type: normalizeBioCategory(task.sample_type),
    timestamp: task.created_at,
    tags: [
      { label: task.sample_type || 'PHAGE', tone: 'blue' },
      { label: `${task.feature_count} CDS`, tone: 'green' },
    ],
    stats: [{ label: '总长', value: formatLength(task.genome_length) }],
  }))
)

const csvSummary = computed(() => summarizeGeneAbundanceCsv(tableCsv.value))

const hasValidInput = computed(() => {
  if (sourceMode.value === 'annotation') {
    return selectedTaskIds.value.length > 0
  }
  if (sourceMode.value === 'gbk') {
    return Boolean(gbkContent.value.trim() || prefilledGbkPath.value.trim())
  }
  return Boolean(csvSummary.value)
})

function onSelectSourceMode(val: string): void {
  if (val === 'table' || val === 'annotation' || val === 'gbk') {
    sourceMode.value = val
  }
}

function toggleTaskCard(card: SampleOption): void {
  const idx = selectedTaskIds.value.indexOf(card.id)
  if (idx >= 0) {
    selectedTaskIds.value.splice(idx, 1)
  } else if (selectedTaskIds.value.length < 8) {
    selectedTaskIds.value.push(card.id)
  }
}

function handleFillPreset(preset: 'go' | 'phage'): void {
  sourceMode.value = 'table'
  if (preset === 'go') {
    tableCsv.value = DEMO_GO_DISTRIBUTION_CSV
    highlightInput.value = 'antioxidant activity'
    title.value = 'GO and Gene distribution of LP124'
    xLabel.value = 'Number'
    xScaleMode.value = 'free'
    sortMode.value = 'primary_desc'
    showRowStrips.value = true
  } else {
    tableCsv.value = DEMO_PHAGE_FUNCTIONS_CSV
    highlightInput.value = 'Tail & Host Interaction, Lysis'
    title.value = 'Phage Functional Gene Category Abundance'
    xLabel.value = 'Gene Number'
    xScaleMode.value = 'shared'
    sortMode.value = 'input'
    showRowStrips.value = true
  }
}

function handleCsvUpload(ev: Event): void {
  const file = (ev.target as HTMLInputElement).files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    tableCsv.value = String(reader.result || '')
    appStore.showNotification(t('studio.abundance.notify_csv_loaded', { name: file.name }), 'info')
  }
  reader.readAsText(file, 'utf-8')
}

function handleGbkUpload(ev: Event): void {
  const file = (ev.target as HTMLInputElement).files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    gbkContent.value = String(reader.result || '')
    gbkFilename.value = file.name
    prefilledGbkPath.value = ''
    appStore.showNotification(t('studio.genome.notify_gbk_loaded', { name: file.name }), 'info')
  }
  reader.readAsText(file, 'utf-8')
}

function consumeWorkflowArtifact(): void {
  try {
    const artifact = workflowBus.consume('studio_gene_abundance')
    if (!artifact) return
    if (artifact.matrixCsv && artifact.matrixCsv.trim()) {
      sourceMode.value = 'table'
      tableCsv.value = artifact.matrixCsv.trim()
      appStore.showNotification(t('studio.abundance.notify_bus_loaded'), 'info')
      return
    }
    if (artifact.sourceTaskId) {
      sourceMode.value = 'annotation'
      if (!selectedTaskIds.value.includes(artifact.sourceTaskId)) {
        selectedTaskIds.value = [...selectedTaskIds.value, artifact.sourceTaskId]
      }
      appStore.showNotification(t('studio.abundance.notify_bus_loaded'), 'info')
      return
    }
    if (artifact.gbkPath) {
      sourceMode.value = 'gbk'
      prefilledGbkPath.value = artifact.gbkPath
      gbkFilename.value = artifact.label || artifact.gbkPath.split(/[\\/]/).pop() || 'Genome.gbk'
      appStore.showNotification(t('studio.abundance.notify_bus_loaded'), 'info')
    }
  } catch (err) {
    log.warn('读取工作流总线基因丰度产物失败:', err)
  }
}

async function loadSources(): Promise<void> {
  try {
    const data = await studioApi.getSources()
    annoTasks.value = data.annotation_tasks || []
  } catch (err) {
    log.warn('加载注释任务列表失败:', err)
  }
}

watch(
  () => workflowBus.pendingByTarget.studio_gene_abundance,
  (pending) => {
    if (pending) consumeWorkflowArtifact()
  }
)

onMounted(() => {
  void loadSources()
  consumeWorkflowArtifact()
})

onActivated(() => {
  void loadSources()
  consumeWorkflowArtifact()
})

function handleEnterSubmit(ev: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(ev)) return
  ev.preventDefault()
  if (hasValidInput.value && !loading.value) {
    void handleRender(false)
  }
}

async function handleRender(
  forceDemo = false,
  demoPreset: 'go_distribution' | 'phage_functions' = 'go_distribution'
): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    const highlightTerms = parseHighlightTerms(highlightInput.value)
    const clampedMax = Math.max(3, Math.min(80, Math.round(Number(maxItemsPerGroup.value) || 30)))
    renderResult.value = await studioApi.renderGeneAbundance({
      source_mode: sourceMode.value,
      annotation_task_ids: sourceMode.value === 'annotation' && !forceDemo ? selectedTaskIds.value : [],
      annotation_granularity: annotationGranularity.value,
      gbk_path: sourceMode.value === 'gbk' && !forceDemo ? prefilledGbkPath.value || null : null,
      gbk_content: sourceMode.value === 'gbk' && !forceDemo ? gbkContent.value.trim() || null : null,
      table_csv: sourceMode.value === 'table' && !forceDemo ? tableCsv.value.trim() || null : null,
      highlight_terms: forceDemo ? [] : highlightTerms,
      use_demo: forceDemo,
      demo_preset: demoPreset,
      x_scale_mode: xScaleMode.value,
      sort_mode: sortMode.value,
      include_hypothetical: includeHypothetical.value,
      hide_zero_rows: hideZeroRows.value,
      show_values: showValues.value,
      show_row_strips: showRowStrips.value,
      max_items_per_group: clampedMax,
      x_label: xLabel.value.trim() || 'Number',
      palette: palette.value,
      title: forceDemo ? 'Gene Functional Category Abundance' : title.value.trim() || 'Gene Functional Category Abundance',
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.abundance.notify_success'), 'success')
  } catch (err) {
    appStore.showNotification(t('studio.common.render_failed', { error: String(err) }), 'error')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="tool-layout">
    <aside class="tool-sidebar abundance-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.abundance.title') }}</h3>
        <button
          type="button"
          class="btn-link"
          data-testid="load-demo-abundance-btn"
          @click="handleRender(true, 'go_distribution')"
        >
          {{ t('studio.common.load_demo') }}
        </button>
      </div>
      <p class="sec-desc">{{ t('studio.abundance.desc') }}</p>

      <BioTabs
        :model-value="sourceMode"
        :items="sourceTabs"
        variant="pill"
        size="sm"
        @update:model-value="onSelectSourceMode"
      />

      <!-- 模式 1: 自定义丰度表 -->
      <template v-if="sourceMode === 'table'">
        <div class="preset-row">
          <button
            type="button"
            class="preset-chip"
            data-testid="fill-go-preset-btn"
            @click="handleFillPreset('go')"
          >
            {{ t('studio.abundance.preset_go') }}
          </button>
          <button
            type="button"
            class="preset-chip"
            data-testid="fill-phage-preset-btn"
            @click="handleFillPreset('phage')"
          >
            {{ t('studio.abundance.preset_phage') }}
          </button>
        </div>

        <div class="field">
          <label for="abundance-csv-input">{{ t('studio.abundance.csv_label') }}</label>
          <div
            v-if="csvSummary"
            class="csv-summary-pill"
            data-testid="abundance-csv-summary"
          >
            {{
              csvSummary.hasGroupCol
                ? t('studio.abundance.csv_summary_grouped', {
                    groups: csvSummary.groupCount,
                    rows: csvSummary.rowCount,
                    cols: csvSummary.colNames.length,
                  })
                : t('studio.abundance.csv_summary_flat', {
                    rows: csvSummary.rowCount,
                    cols: csvSummary.colNames.length,
                  })
            }}
          </div>
          <textarea
            id="abundance-csv-input"
            v-model="tableCsv"
            rows="6"
            class="neo-textarea"
            :placeholder="t('studio.abundance.csv_placeholder')"
          ></textarea>
          <div v-if="!csvSummary" class="empty-mini">
            {{ t('studio.abundance.csv_hint') }}
          </div>
        </div>

        <div class="field">
          <label for="abundance-csv-file">{{ t('studio.abundance.upload_csv') }}</label>
          <input
            id="abundance-csv-file"
            type="file"
            accept=".csv,.tsv,.txt"
            class="neo-file"
            @change="handleCsvUpload"
          />
        </div>
      </template>

      <!-- 模式 2: 注释任务统计 -->
      <template v-else-if="sourceMode === 'annotation'">
        <div class="field">
          <label>{{ t('studio.abundance.select_anno', { count: selectedTaskIds.length }) }}</label>
          <SearchableSampleSelect
            v-if="annotationCardItems.length"
            display-mode="inline"
            :multiple="true"
            :options="annotationCardItems"
            :selected-ids="selectedTaskIds"
            :categories="bioCategories"
            :compact="true"
            :show-sort="true"
            :max-select="8"
            max-height="190px"
            :search-placeholder="t('studio.abundance.search_anno_placeholder')"
            @toggle="toggleTaskCard"
          />
          <div v-else class="empty-mini">
            {{ t('studio.synteny.empty_tasks') }}
          </div>
        </div>

        <div class="field">
          <label for="abundance-granularity">{{ t('studio.abundance.granularity_label') }}</label>
          <select id="abundance-granularity" v-model="annotationGranularity" class="neo-select">
            <option value="category">{{ t('studio.abundance.granularity_category') }}</option>
            <option value="product">{{ t('studio.abundance.granularity_product') }}</option>
          </select>
        </div>

        <label class="chk" for="abundance-include-hypo">
          <input id="abundance-include-hypo" v-model="includeHypothetical" type="checkbox" />
          <span>{{ t('studio.abundance.chk_hypothetical') }}</span>
        </label>
      </template>

      <!-- 模式 3: 本地 GBK 文件 -->
      <template v-else>
        <div class="field">
          <label for="abundance-gbk-file">{{ t('studio.genome.upload_label') }}</label>
          <input
            id="abundance-gbk-file"
            type="file"
            accept=".gbk,.gb,.genbank"
            class="neo-file"
            @change="handleGbkUpload"
          />
          <div v-if="gbkFilename" class="csv-summary-pill">{{ gbkFilename }}</div>
          <div v-else class="empty-mini">{{ t('studio.abundance.gbk_hint') }}</div>
        </div>

        <div class="field">
          <label for="abundance-gbk-granularity">{{ t('studio.abundance.granularity_label') }}</label>
          <select id="abundance-gbk-granularity" v-model="annotationGranularity" class="neo-select">
            <option value="category">{{ t('studio.abundance.granularity_category') }}</option>
            <option value="product">{{ t('studio.abundance.granularity_product') }}</option>
          </select>
        </div>

        <label class="chk" for="abundance-gbk-hypo">
          <input id="abundance-gbk-hypo" v-model="includeHypothetical" type="checkbox" />
          <span>{{ t('studio.abundance.chk_hypothetical') }}</span>
        </label>
      </template>

      <!-- 通用版式与高亮参数 -->
      <div class="field">
        <label for="abundance-highlight-input">{{ t('studio.abundance.highlight_label') }}</label>
        <input
          id="abundance-highlight-input"
          v-model="highlightInput"
          type="text"
          class="neo-input"
          :placeholder="t('studio.abundance.highlight_placeholder')"
          @keydown.enter="handleEnterSubmit"
        />
      </div>

      <div class="form-row">
        <div class="field">
          <label for="abundance-xscale">{{ t('studio.abundance.xscale_label') }}</label>
          <select id="abundance-xscale" v-model="xScaleMode" class="neo-select">
            <option value="free">{{ t('studio.abundance.xscale_free') }}</option>
            <option value="shared">{{ t('studio.abundance.xscale_shared') }}</option>
          </select>
        </div>
        <div class="field">
          <label for="abundance-sort">{{ t('studio.abundance.sort_label') }}</label>
          <select id="abundance-sort" v-model="sortMode" class="neo-select">
            <option value="primary_desc">{{ t('studio.abundance.sort_primary') }}</option>
            <option value="total_desc">{{ t('studio.abundance.sort_total') }}</option>
            <option value="input">{{ t('studio.abundance.sort_input') }}</option>
          </select>
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label for="abundance-palette">{{ t('studio.common.palette') }}</label>
          <select id="abundance-palette" v-model="palette" class="neo-select">
            <option value="nature">{{ t('studio.abundance.palette_classic') }}</option>
            <option value="lancet">{{ t('studio.common.palette_lancet') }}</option>
            <option value="okabe_ito">{{ t('studio.common.palette_okabe') }}</option>
            <option value="monochrome">{{ t('studio.common.palette_mono_gray') }}</option>
          </select>
        </div>
        <div class="field">
          <label for="abundance-dpi">{{ t('studio.common.dpi') }}</label>
          <select id="abundance-dpi" v-model.number="dpi" class="neo-select">
            <option :value="300">300 DPI</option>
            <option :value="600">600 DPI</option>
          </select>
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label for="abundance-xlabel">{{ t('studio.abundance.xlabel_label') }}</label>
          <input
            id="abundance-xlabel"
            v-model="xLabel"
            type="text"
            class="neo-input"
            @keydown.enter="handleEnterSubmit"
          />
        </div>
        <div class="field">
          <label for="abundance-max-items">{{ t('studio.abundance.max_items_label') }}</label>
          <input
            id="abundance-max-items"
            v-model.number="maxItemsPerGroup"
            type="number"
            min="3"
            max="80"
            class="neo-input"
          />
        </div>
      </div>

      <div class="field">
        <label for="abundance-title">{{ t('studio.common.figure_title') }}</label>
        <input
          id="abundance-title"
          v-model="title"
          type="text"
          class="neo-input"
          @keydown.enter="handleEnterSubmit"
        />
      </div>

      <label class="chk" for="abundance-show-values">
        <input id="abundance-show-values" v-model="showValues" type="checkbox" />
        <span>{{ t('studio.abundance.chk_values') }}</span>
      </label>
      <label class="chk" for="abundance-show-strips">
        <input id="abundance-show-strips" v-model="showRowStrips" type="checkbox" />
        <span>{{ t('studio.abundance.chk_row_strips') }}</span>
      </label>
      <label class="chk" for="abundance-hide-zero">
        <input id="abundance-hide-zero" v-model="hideZeroRows" type="checkbox" />
        <span>{{ t('studio.abundance.chk_hide_zeros') }}</span>
      </label>

      <button
        type="button"
        class="btn-primary"
        data-testid="render-gene-abundance-btn"
        :disabled="loading || !hasValidInput"
        @click="handleRender(false)"
      >
        {{ loading ? t('studio.abundance.btn_rendering') : t('studio.abundance.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.abundance.empty_title')"
      :empty-desc="t('studio.abundance.empty_desc')"
    />
  </div>
</template>

<style scoped>
@import '../styles/studioToolCommon.css';

.abundance-sidebar {
  accent-color: var(--tone-teal-fg);
}

.preset-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 6px;
}

.preset-chip {
  min-width: 0;
  padding: 5px 8px;
  border: 1px solid var(--tone-teal-border);
  border-radius: var(--radius-sm);
  background: var(--tone-teal-bg);
  color: var(--tone-teal-fg);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: background var(--bio-transition-fast), border-color var(--bio-transition-fast);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.preset-chip:hover {
  background: var(--tone-teal-border);
  border-color: var(--tone-teal-accent);
}

.csv-summary-pill {
  font-size: 11px;
  color: var(--tone-teal-fg);
  background: var(--tone-teal-bg);
  border: 1px solid var(--tone-teal-border);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  font-weight: 600;
}
</style>
