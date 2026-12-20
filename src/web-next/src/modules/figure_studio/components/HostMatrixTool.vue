<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from '../../../locales'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore } from '../../../stores/workflowBus'
import { getBridge } from '../../../bridge'
import { createLogger } from '../../../utils/logger'
import { studioApi } from '../api/studioApi'
import type { StudioPaletteType, StudioRenderResponse } from '../types/studio'
import { summarizeMatrixOrientation, transposeMatrixCsv } from '../utils/matrixCsv'
import StudioPreviewStage from './StudioPreviewStage.vue'

const log = createLogger('HostMatrixTool')
const { t } = useI18n()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

const mode = ref<'dual_tree_heatmap' | 'sparse_specificity'>('dual_tree_heatmap')
const matrixCsv = ref<string>('')
const colGroups = ref<string[]>([])
const stashedColGroups = ref<string[]>([])
const assayMetric = ref<'lysis_score' | 'eop'>('lysis_score')
const importingStrain = ref<boolean>(false)
const importSummary = ref<string>('')
const clusterRows = ref<boolean>(true)
const clusterCols = ref<boolean>(true)
const showValues = ref<boolean>(true)
const hideZeroValues = ref<boolean>(true)
const palette = ref<StudioPaletteType>('nature')
const dpi = ref<number>(300)
const title = ref<string>('Phage-Host Interaction & Receptor Specificity Matrix')
const loading = ref<boolean>(false)
const renderResult = ref<StudioRenderResponse | null>(null)

const hasValidInput = computed(() => Boolean(matrixCsv.value.trim()))
const matrixOrientation = computed(() => summarizeMatrixOrientation(matrixCsv.value))
const orientationHintText = computed(() => {
  const info = matrixOrientation.value
  if (!info) return ''
  if (info.orientation === 'phage_rows') {
    return t('studio.host.axis_phage_rows', { rows: info.rowCount, cols: info.colCount })
  }
  if (info.orientation === 'host_rows') {
    return t('studio.host.axis_host_rows', { rows: info.rowCount, cols: info.colCount })
  }
  return t('studio.host.axis_generic', { rows: info.rowCount, cols: info.colCount })
})
const clusterRowsLabel = computed(() => {
  const info = matrixOrientation.value
  if (!info || info.orientation === 'generic') return t('studio.host.chk_rows')
  const lbl = info.orientation === 'phage_rows' ? t('studio.host.axis_phage') : t('studio.host.axis_host')
  return t('studio.host.chk_rows_typed', { label: lbl })
})
const clusterColsLabel = computed(() => {
  const info = matrixOrientation.value
  if (!info || info.orientation === 'generic') return t('studio.host.chk_cols')
  const lbl = info.orientation === 'phage_rows' ? t('studio.host.axis_host') : t('studio.host.axis_phage')
  return t('studio.host.chk_cols_typed', { label: lbl })
})

function handleTransposeMatrix(): void {
  const res = transposeMatrixCsv(matrixCsv.value)
  if (!res) {
    appStore.showNotification('当前矩阵至少需包含表头和 1 行数据才可转置', 'info')
    return
  }
  matrixCsv.value = res.csv
  // 聚类勾选态随数据轴向同步互换，保证用户原本选中的对象不变
  const prevRows = clusterRows.value
  clusterRows.value = clusterCols.value
  clusterCols.value = prevRows
  // 暂存/恢复 colGroups，避免宿主物种分组错配到噬菌体列
  if (colGroups.value.length > 0) {
    stashedColGroups.value = colGroups.value
    colGroups.value = []
  } else if (stashedColGroups.value.length === res.colCount) {
    colGroups.value = stashedColGroups.value
    stashedColGroups.value = []
  }
  appStore.showNotification(
    t('studio.host.notify_transposed', { rows: res.rowCount, cols: res.colCount }),
    'info'
  )
}

function consumeWorkflowMatrix(): void {
  try {
    const artifact = workflowBus.consume('studio_host_matrix')
    if (!artifact) return
    if (typeof artifact.matrixCsv === 'string' && artifact.matrixCsv.trim()) {
      matrixCsv.value = artifact.matrixCsv.trim()
      const metaGroups = artifact.metadata?.colGroups
      colGroups.value = Array.isArray(metaGroups) ? metaGroups.map((item) => String(item)) : []
      stashedColGroups.value = []
      const panelDesc =
        typeof artifact.metadata?.panelDescription === 'string'
          ? artifact.metadata.panelDescription.trim()
          : ''
      const baseSummary = artifact.label || '已从工作流总线接收宿主谱矩阵'
      importSummary.value = panelDesc ? `${baseSummary} — ${panelDesc}` : baseSummary
      appStore.showNotification('已载入工作流传递的宿主谱矩阵', 'info')
    }
  } catch (err) {
    log.warn('读取工作流总线宿主矩阵失败:', err)
  }
}

watch(
  () => workflowBus.pendingByTarget.studio_host_matrix,
  (pending) => {
    if (pending) {
      consumeWorkflowMatrix()
    }
  }
)

onMounted(() => {
  consumeWorkflowMatrix()
})

function handleCsvUpload(ev: Event): void {
  const file = (ev.target as HTMLInputElement).files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    matrixCsv.value = String(reader.result || '')
    colGroups.value = []
    stashedColGroups.value = []
    importSummary.value = ''
    appStore.showNotification(t('studio.host.notify_loaded', { name: file.name }), 'info')
  }
  reader.readAsText(file, 'utf-8')
}

async function handleImportFromStrainDb(): Promise<void> {
  if (importingStrain.value) return
  importingStrain.value = true
  try {
    const bridge = getBridge()
    if (typeof bridge.getHostAssayMatrix !== 'function') {
      appStore.showNotification('样本库宿主谱矩阵接口尚未就绪', 'warning')
      return
    }
    const res = await bridge.getHostAssayMatrix({ metric: assayMetric.value })
    if (res && res.success === false) {
      appStore.showNotification(`导入实测宿主谱失败: ${res.error || '请求异常'}`, 'error')
      return
    }
    if (!res || !res.matrix_csv || !res.matrix_csv.trim()) {
      appStore.showNotification('样本库中暂无实测宿主裂解谱记录，请先在样本详情中录入', 'info')
      return
    }
    matrixCsv.value = res.matrix_csv.trim()
    colGroups.value = Array.isArray(res.col_groups) ? res.col_groups : []
    stashedColGroups.value = []
    importSummary.value = `已导入 ${res.row_labels?.length || 0} 株噬菌体 x ${res.col_labels?.length || 0} 株宿主（${res.assay_count || 0} 条实测）`
    appStore.showNotification(`已从样本库导入实测宿主谱（${res.assay_count || 0} 条测定）`, 'success')
  } catch (err) {
    log.error('从样本库导入宿主谱失败:', err)
    appStore.showNotification(`导入实测宿主谱失败: ${err instanceof Error ? err.message : String(err)}`, 'error')
  } finally {
    importingStrain.value = false
  }
}

async function handleRender(forceDemo = false): Promise<void> {
  if (loading.value) return
  if (!forceDemo && !hasValidInput.value) return
  loading.value = true
  try {
    renderResult.value = await studioApi.renderHostMatrix({
      mode: mode.value,
      use_demo: forceDemo,
      matrix_csv: forceDemo ? null : matrixCsv.value.trim() || null,
      col_groups: !forceDemo && colGroups.value.length > 0 ? colGroups.value : undefined,
      cluster_rows: clusterRows.value,
      cluster_cols: clusterCols.value,
      show_values: showValues.value,
      hide_zero_values: hideZeroValues.value,
      palette: palette.value,
      title: title.value,
      formats: ['pdf', 'svg', 'png'],
      dpi: dpi.value,
    })
    appStore.showNotification(t('studio.host.notify_success'), 'success')
  } catch (e) {
    appStore.showNotification(t('studio.common.render_failed', { error: String(e) }), 'error')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="tool-layout">
    <aside class="tool-sidebar">
      <div class="sec-head">
        <h3>{{ t('studio.host.title') }}</h3>
        <button type="button" class="btn-link" @click="handleRender(true)">{{ t('studio.common.load_demo') }}</button>
      </div>
      <p class="sec-desc">
        {{ t('studio.host.desc') }}
      </p>

      <div class="strain-import-box">
        <div class="strain-import-row">
          <select v-model="assayMetric" data-testid="strain-metric-select" class="neo-select metric-select">
            <option value="lysis_score">裂解评分 (0-5)</option>
            <option value="eop">成斑效率 (EOP)</option>
          </select>
          <button
            type="button"
            class="btn-import-strain"
            data-testid="import-strain-matrix-btn"
            :disabled="importingStrain"
            @click="handleImportFromStrainDb"
          >
            {{ importingStrain ? '正在拉取...' : '从样本库导入实测宿主谱' }}
          </button>
        </div>
        <div v-if="importSummary" class="strain-import-summary" data-testid="strain-import-summary">
          {{ importSummary }}
        </div>
        <div v-if="colGroups.length > 0" class="col-group-preview">
          宿主物种分组：{{ Array.from(new Set(colGroups.filter(Boolean))).join(' / ') || '未分组' }}
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.common.journal_layout') }}</label>
        <select v-model="mode" class="neo-select">
          <option value="dual_tree_heatmap">{{ t('studio.host.mode_dual') }}</option>
          <option value="sparse_specificity">{{ t('studio.host.mode_sparse') }}</option>
        </select>
      </div>

      <div class="field">
        <div class="csv-label-row">
          <label>{{ t('studio.host.csv_label') }}</label>
          <button
            type="button"
            class="btn-transpose"
            data-testid="transpose-matrix-btn"
            :disabled="!matrixOrientation"
            @click="handleTransposeMatrix"
          >
            {{ t('studio.host.btn_transpose') }}
          </button>
        </div>
        <div
          v-if="orientationHintText"
          class="orientation-hint"
          data-testid="matrix-orientation-hint"
        >
          {{ orientationHintText }}
        </div>
        <textarea
          v-model="matrixCsv"
          rows="7"
          class="neo-textarea"
          placeholder="Phage_or_Host,Col_1,Col_2&#10;Sample_A,3,0"
        ></textarea>
        <div v-if="!hasValidInput" class="empty-mini">
          请粘贴宿主谱交互矩阵 CSV 或上传数据文件；如需体验排版效果，可点击右上角“{{ t('studio.common.load_demo') }}”。
        </div>
      </div>

      <div class="field">
        <label>{{ t('studio.host.upload_label') }}</label>
        <input type="file" accept=".csv,.tsv,.txt" class="neo-file" @change="handleCsvUpload" />
      </div>

      <div class="form-row">
        <div class="field">
          <label>{{ t('studio.common.palette') }}</label>
          <select v-model="palette" class="neo-select">
            <option value="nature">{{ t('studio.common.palette_nature_bp') }}</option>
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
        <input type="checkbox" v-model="clusterRows" data-testid="cluster-rows-checkbox" />
        <span>{{ clusterRowsLabel }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="clusterCols" data-testid="cluster-cols-checkbox" />
        <span>{{ clusterColsLabel }}</span>
      </label>
      <label class="chk">
        <input type="checkbox" v-model="showValues" />
        <span>{{ t('studio.host.chk_values') }}</span>
      </label>
      <label v-if="showValues" class="chk chk-sub">
        <input type="checkbox" v-model="hideZeroValues" data-testid="hide-zero-values-checkbox" />
        <span>{{ t('studio.host.chk_hide_zeros') }}</span>
      </label>

      <button type="button" class="btn-primary" :disabled="loading || !hasValidInput" @click="handleRender(false)">
        {{ loading ? t('studio.host.btn_rendering') : t('studio.host.btn_submit') }}
      </button>
    </aside>

    <StudioPreviewStage
      :result="renderResult"
      :loading="loading"
      :empty-title="t('studio.host.empty_title')"
      :empty-desc="t('studio.host.empty_desc')"
    />
  </div>
</template>

<style scoped>
@import '../styles/studioToolCommon.css';
.strain-import-box { display: flex; flex-direction: column; gap: 6px; padding: 8px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; }
.csv-label-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.btn-transpose { padding: 2px 8px; border: 1px solid #cbd5e1; border-radius: 5px; background: #f8fafc; color: #334155; font-size: 11px; font-weight: 600; cursor: pointer; white-space: nowrap; }
.btn-transpose:hover:not(:disabled) { border-color: #0f766e; color: #0f766e; background: #f0fdfa; }
.btn-transpose:disabled { opacity: 0.45; cursor: not-allowed; }
.orientation-hint { font-size: 11px; color: #0f766e; background: #f0fdfa; border: 1px solid #99f6e4; border-radius: 5px; padding: 3px 7px; font-weight: 600; }
.strain-import-row { display: flex; gap: 6px; align-items: center; }
.metric-select { flex: 0 0 118px; }
.btn-import-strain { flex: 1; padding: 6px 8px; border: 1px solid #0f766e; border-radius: 6px; background: #f0fdfa; color: #0f766e; font-size: 11px; font-weight: 700; cursor: pointer; white-space: nowrap; }
.btn-import-strain:hover:not(:disabled) { background: #ccfbf1; }
.btn-import-strain:disabled { opacity: 0.6; cursor: not-allowed; }
.strain-import-summary { font-size: 11px; color: #0f766e; font-weight: 600; }
.col-group-preview { font-size: 10px; color: #475569; }
</style>
